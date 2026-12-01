from pathlib import Path
import json
from types import SimpleNamespace

import pytest

from ai_exp_app.db import Store as LocalStore
from ai_exp_app.runs.service import RunService
from ai_exp_remote import files, rpc
from ai_exp_remote.state import Store


def experiment(tmp_path):
    path = tmp_path / 'run'
    path.mkdir()
    (path / 'args.json').write_text(json.dumps({'max_tokens': 5_000_000_000}))
    (path / 'metrics.jsonl').write_text('\n'.join(json.dumps(e) for e in [
        dict(event='train', tokens_seen=10_000_000, elapsed_s=300),
        dict(event='validation', tokens_seen=50_000_000, elapsed_s=900, tokens=9_000_000),
        dict(event='train', tokens_seen=2_000_000_000, elapsed_s=21600),
    ]) + '\n')
    return dict(id='run', run_id='run', status='running', remote_path=str(path))


@pytest.mark.parametrize('external', [False, True])
def test_status_sends_only_timing_not_legacy_eta(tmp_path, monkeypatch, external):
    run = {**experiment(tmp_path), 'remaining': '1m'}
    root = tmp_path / 'state'
    if external:
        run.update(external=True, status='external_running')
    else:
        with Store(root).transaction() as state:
            state['runs']['run'] = run
    monkeypatch.setattr(rpc, 'external_runs', lambda *args: [run.copy()] if external else [])
    response = rpc.handle(dict(version=1, operation='status', request_id='eta',
                               payload={'include_gpus': False}), root, False)
    entry = response['external_runs' if external else 'runs'][0]
    assert 'remaining' not in entry
    assert entry['progress_timing']['first_eval'] == {'tokens': 50_000_000, 'elapsed_s': 900}
    assert entry['progress_timing']['latest'] == {'tokens': 2_000_000_000, 'elapsed_s': 21600}


def test_legacy_progress_cache_is_invalidated(tmp_path):
    run = experiment(tmp_path)
    cache = tmp_path / 'cache'
    expected = files.run_progress(run, cache)
    saved = next(cache.glob('*.json'))
    legacy = json.loads(saved.read_text())
    legacy['signature'][0] = 1
    legacy['result'] = {'remaining': '1m'}
    saved.write_text(json.dumps(legacy))
    assert files.run_progress(run, cache) == expected


def test_external_poll_does_not_run_dashboard_eta(tmp_path, monkeypatch):
    from ai_exp_remote import adoption
    monkeypatch.setattr(adoption, 'processes', lambda: {1: {'argv': ['python', 'train.py', '--run-dir', '/runs/experiment'], 'state': 'S'}})
    calls = []
    monkeypatch.setattr(rpc.shutil, 'which', lambda name: '/bin/' + name)

    def command(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout='1\t0\t/runs/experiment\n', stderr='')

    monkeypatch.setattr(rpc.subprocess, 'run', command)
    result = rpc.handle(dict(version=1, operation='status', request_id='poll',
                             payload={'include_gpus': False}), tmp_path / 'state', False)
    assert result['external_runs'][0]['remote_path'] == '/runs/experiment'
    assert calls == [['gpu-groups', 'list', '--all']]


@pytest.mark.parametrize('external', [False, True])
def test_refresh_does_not_reuse_previous_attempt_timing(tmp_path, monkeypatch, external):
    store = LocalStore(tmp_path / 'db')
    store.put('projects', 'p', dict(id='p', ssh_alias='gpu'))
    run = dict(id='run', status='running', project_id='p', external=external)
    store.put('runs', 'run', {**run, 'progress_timing': {'old_attempt': True}})
    result = {'runs': [] if external else [run], 'external_runs': [run] if external else []}
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *args: result)
    RunService(store).refresh()
    assert 'progress_timing' not in store.get('runs', 'run')


def test_phase_bar_tracks_live_attempt_log_without_new_metrics(tmp_path):
    run = experiment(tmp_path)
    run.update(attempt_dir=str(tmp_path),attempt_id='current')
    root=Path(run['remote_path'])
    (root/'args.json').write_text('{}')
    (root/'metrics.jsonl').write_text('{"step":1,"task":"first"}\n')
    (root/'tqdm-progress.json').write_text(json.dumps(dict(attempt_id='current',stages=['first','second'],bars={'2':{'448':'去噪'}})))
    log=tmp_path/'launch.log'
    log.write_text('47%|██  | 211/448 [1:18:01<1:23:40, 21.18s/it]rank: 64')
    cache=tmp_path/'cache'
    cache.mkdir()
    result=files.run_progress(run,cache)
    assert result['progress']=='任务 2/2 · second · 去噪 211/448'
    assert result['progress_timing']['bar']['seconds']==5020
    log.write_text('0%|  | 0/10 [00:00<?, ?it/s]')
    assert files.run_progress(run,cache)['progress_timing']['bar']['seconds'] is None
    assert not files.run_progress({**run,'attempt_id':'other'},cache)
