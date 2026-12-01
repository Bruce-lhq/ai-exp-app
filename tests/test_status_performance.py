import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import contextmanager

import pytest

from ai_exp_remote import files, rpc
from ai_exp_remote.state import Store


def test_monitor_summary_limits_history_and_progress_without_losing_managed_dedup(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    runs = [
        {'id': 'active', 'status': 'running', 'remote_path': '/runs/active'},
        {'id': 'queued', 'status': 'queued', 'remote_path': '/runs/queued'},
        {'id': 'completed', 'status': 'completed', 'remote_path': '/runs/completed'},
        *[{'id': 'failed-' + str(i), 'status': 'failed', 'remote_path': '/runs/failed-' + str(i),
           'ended_at': i, 'error': 'failure-' + str(i)} for i in range(15)],
    ]
    with Store(root).transaction() as state:
        state['runs'] = {run['id']: run for run in runs}
        state['queue'] = ['queued']
        state['paused'] = True
        state['events'] = [{'seq': 1, 'kind': 'failed', 'run_id': 'failed-14'}]
    monkeypatch.setattr(rpc, 'external_runs', lambda *args: [
        {'id': 'duplicate', 'status': 'external_running', 'remote_path': '/runs/completed'},
        {'id': 'external', 'status': 'external_running', 'remote_path': '/runs/external'},
        {'id': 'external-paused', 'status': 'paused', 'remote_path': '/runs/external-paused'},
    ])
    progress = []

    def run_progress(run, *args, **kwargs):
        progress.append(run['id'])
        return {'progress': '1/2'}

    monkeypatch.setattr(files, 'run_progress', run_progress)
    result = rpc.handle({'version': 1, 'request_id': 'summary', 'operation': 'status',
                         'payload': {'include_gpus': False, 'monitor_summary': True}}, root, False)
    assert {run['id'] for run in result['runs']} == {'active', 'queued', *('failed-' + str(i) for i in range(5, 15))}
    assert [run['id'] for run in result['external_runs']] == ['external', 'external-paused']
    assert progress == ['active', 'external']
    assert result['queue'] == ['queued'] and result['paused']
    assert result['events'] == [{'seq': 1, 'kind': 'failed', 'run_id': 'failed-14'}]
    assert next(run for run in result['runs'] if run['id'] == 'failed-14')['error'] == 'failure-14'
    progress.clear()
    full = rpc.handle({'version': 1, 'request_id': 'full', 'operation': 'status',
                       'payload': {'include_gpus': False}}, root, False)
    assert len(full['runs']) == len(runs)
    assert set(progress) == {run['id'] for run in runs} | {'external', 'external-paused'}


def test_status_without_adoptions_reads_large_state_once(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    with Store(root).transaction():
        pass
    original = Store.transaction
    reads = []

    @contextmanager
    def transaction(store, write=None):
        reads.append(write)
        with original(store, write=write) as state:
            yield state

    monkeypatch.setattr(Store, 'transaction', transaction)
    monkeypatch.setattr(rpc, 'external_runs', lambda *args: [])
    rpc.handle({'version': 1, 'request_id': 'single-read', 'operation': 'status',
                'payload': {'include_gpus': False}}, root, False)
    assert reads == [False]


def test_monitor_summary_preserves_adoption_observation_transaction(tmp_path, monkeypatch):
    from ai_exp_remote import adoption
    root = tmp_path / 'state'
    with Store(root).transaction() as state:
        state['adoptions'] = {'adopted': {'id': 'adopted', 'status': 'running',
                                        'remote_path': '/runs/adopted', 'launcher': {'pid': 7}}}
    original = Store.transaction
    reads = []

    @contextmanager
    def transaction(store, write=None):
        reads.append(write)
        with original(store, write=write) as state:
            yield state

    monkeypatch.setattr(Store, 'transaction', transaction)
    monkeypatch.setattr(rpc, 'external_runs', lambda *args: [])
    monkeypatch.setattr(adoption, 'processes', lambda: {})
    monkeypatch.setattr(adoption, 'same', lambda *args: True)
    monkeypatch.setattr(adoption, 'observe', lambda record, table: record.update(status='paused'))
    monkeypatch.setattr(files, 'run_progress', lambda *args, **kwargs: pytest.fail('paused summary read progress'))
    result = rpc.handle({'version': 1, 'request_id': 'adopted-read', 'operation': 'status',
                         'payload': {'include_gpus': False, 'monitor_summary': True}}, root, False)
    assert reads == [False, None]
    assert result['external_runs'][0]['id'] == 'adopted'
    assert result['external_runs'][0]['status'] == 'paused'
    assert result['external_runs'][0]['adopted'] is True
    with original(Store(root), write=False) as state:
        assert state['adoptions']['adopted']['status'] == 'paused'


def experiment(path):
    path.mkdir()
    (path / 'args.json').write_text(json.dumps({'max_tokens': 2_000_000_000}))
    (path / 'metrics.jsonl').write_text('\n'.join(json.dumps({
        'event': 'train', 'tokens_seen': i * 100_000_000, 'elapsed_s': i * 1000,
    }) for i in range(1, 5)) + '\n')
    return {'id': 'run', 'run_id': 'run', 'status': 'running', 'remote_path': str(path)}


def test_status_omits_static_payload_without_changing_durable_run(tmp_path, monkeypatch):
    run = experiment(tmp_path / 'run')
    run.update(parameters={'training': {'lr': .001}, 'runtime': {'gpu_count': 2}},
               project={'path': '/project'}, project_id='project',
               schema={'fields': [{'help': 'large schema ' * 1000}]},
               resolved_parameters={'lr': .001},
               snapshot={'id': 'snapshot', 'path': '/snapshots/run', 'commit': None,
                         'manifest': {f'file{i}.py': 'a' * 64 for i in range(500)}},
               attempts=[{'source_index': 12}], resume_path='/pinned.pt',
               edit={'owner': 'mac', 'token': 'editor-token', 'revision': 0})
    root = tmp_path / 'state'
    with Store(root).transaction() as state:
        state['runs']['run'] = run
        state['queue'] = ['run']
    monkeypatch.setattr(rpc, 'external_runs', lambda *args: [])
    result = rpc.handle({'version': 1, 'request_id': 'read', 'operation': 'status',
                         'payload': {'include_gpus': False}}, root, False)
    summary = result['runs'][0]
    assert 'schema' not in summary and 'resolved_parameters' not in summary
    assert summary['snapshot'] == {'id': 'snapshot', 'path': '/snapshots/run', 'commit': None}
    for key in ('parameters', 'project', 'project_id', 'attempts', 'resume_path', 'edit'):
        assert summary[key] == run[key]
    assert summary['progress'] == '0.40B/2B'
    assert result['queue'] == ['run']
    assert len(json.dumps(summary)) < len(json.dumps(run)) / 20
    with Store(root).transaction() as state:
        assert state['runs']['run'] == run


def test_progress_cache_reuses_unchanged_files_without_reading_metrics(tmp_path, monkeypatch):
    run = experiment(tmp_path / 'run')
    cache = tmp_path / 'cache'
    expected = files.run_progress(run, cache)
    original_open = Path.open

    def no_metrics_read(path, *args, **kwargs):
        assert path.name != 'metrics.jsonl', 'unchanged metrics must not be reparsed'
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', no_metrics_read)
    assert files.run_progress(run, cache) == expected


def test_progress_cache_invalidates_for_append_args_and_status(tmp_path):
    run = experiment(tmp_path / 'run')
    cache = tmp_path / 'cache'
    assert files.run_progress(run, cache)['progress'] == '0.40B/2B'
    with (Path(run['remote_path']) / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'train', 'tokens_seen': 500_000_000,
                                 'elapsed_s': 5000}) + '\n')
    assert files.run_progress(run, cache)['progress'] == '0.50B/2B'
    (Path(run['remote_path']) / 'args.json').write_text(json.dumps({'max_tokens': 1_000_000_000}))
    assert files.run_progress(run, cache)['progress'] == '0.50B/1B'
    assert files.run_progress(run, cache)['progress_timing']['target_tokens'] == 1_000_000_000
    assert 'remaining' not in files.run_progress({**run, 'status': 'completed'}, cache)


def test_progress_cache_is_reused_by_a_fresh_rpc_process(tmp_path):
    run = experiment(tmp_path / 'run')
    cache = tmp_path / 'cache'
    expected = files.run_progress(run, cache)
    script = '''import json,sys
from ai_exp_remote import files
def unexpected(*args): raise AssertionError("unchanged metrics reparsed in a fresh process")
files._read_run_progress = unexpected
print(json.dumps(files.run_progress(json.loads(sys.argv[1]), sys.argv[2])))
'''
    remote_root = str(Path(files.__file__).resolve().parents[1])
    response = subprocess.run([sys.executable, '-c', script, json.dumps(run), str(cache)],
                              env={**os.environ, 'PYTHONPATH': remote_root},
                              text=True, capture_output=True, timeout=10, check=True)
    assert json.loads(response.stdout) == expected


def test_progress_cache_invalidates_same_size_replacement(tmp_path):
    run = experiment(tmp_path / 'run')
    cache = tmp_path / 'cache'
    files.run_progress(run, cache)
    metrics = Path(run['remote_path']) / 'metrics.jsonl'
    replacement = metrics.with_suffix('.replacement')
    replacement.write_text(metrics.read_text().replace('400000000', '600000000'))
    replacement.replace(metrics)
    assert files.run_progress(run, cache)['progress'] == '0.60B/2B'


def test_progress_cache_is_optional_and_write_failure_does_not_break_status(tmp_path, monkeypatch):
    run = experiment(tmp_path / 'run')
    expected = files.run_progress(run)

    def read_only(*args, **kwargs):
        raise OSError('cache is read-only')

    monkeypatch.setattr(files, 'atomic_json', read_only)
    assert files.run_progress(run, tmp_path / 'cache') == expected
