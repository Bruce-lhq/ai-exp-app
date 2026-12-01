import json

import pytest

from ai_exp_app import cli
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.locking import FileLock


@pytest.fixture
def batch(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'local'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'settings.json'))
    monkeypatch.setattr(cli, 'client_for', lambda *_: pytest.fail('Started polling service'))
    config = Config.load()
    calls = []
    def wait(settings, request, **kwargs):
        calls.append(request['run_id'])
        return {'run_id': request['run_id'], 'status': 'completed', 'success': True, 'exit_code': 0}
    monkeypatch.setattr('ai_exp_app.transport.run_wait.wait_run', wait)
    def invoke(*ids):
        code = cli.main(['run', 'wait', *ids, '--json'])
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else None, captured.err
    return config, calls, invoke


def test_invalid_multi_input_rejected_before_any_cloud_binding(batch):
    config, calls, invoke = batch
    assert invoke('good', '../bad')[0] == 2
    assert invoke(*(str(i) for i in range(101)))[0] == 2
    store = Store(config.data_dir / 'app.sqlite3')
    store.put('runs', 'external', {'id': 'external', 'external': True})
    assert invoke('good', 'external')[0] == 2
    assert calls == [] and not (config.data_dir / 'run-waits').exists()


def test_local_lock_conflict_is_unknown_without_blocking_other_run(batch):
    config, calls, invoke = batch
    folder = config.data_dir / 'run-waits' / 'busy'
    folder.mkdir(parents=True)
    with FileLock(folder / 'wait.lock'):
        code, result, _ = invoke('busy', 'free')
    assert code == 3 and not result['complete'] and calls == ['free']
    busy, free = result['runs']
    assert busy['status'] == 'unknown' and busy['wait_exit_code'] == 3
    assert 'already waiting' in busy['failure_reason']
    assert free['wait_exit_code'] == 0 and free['wait_complete']
    assert not (folder / 'receipt.json').exists()


def test_duplicate_only_ids_keep_single_response_and_one_binding(batch):
    _, calls, invoke = batch
    code, result, _ = invoke('one', 'one', 'one')
    assert code == 0 and result['run_id'] == 'one' and 'runs' not in result
    assert calls == ['one']


def test_groups_only_waits_with_the_same_frozen_source(batch, monkeypatch):
    config, _, invoke = batch
    store = Store(config.data_dir / 'app.sqlite3')
    for identity, alias in [('one', 'gpu-a'), ('two', 'gpu-b'), ('three', 'gpu-a')]:
        store.put('runs', identity, {'id': identity, 'ssh_alias': alias})
    groups = {}

    def wait(settings, requests, *, on_event, **_):
        ids = [request['run_id'] for request in requests]
        groups[settings['ssh_alias']] = ids
        for identity in ids:
            on_event(identity, {'type': 'complete', 'run': {
                'run_id': identity, 'status': 'completed', 'success': True, 'exit_code': 0}})

    monkeypatch.setattr('ai_exp_app.transport.run_wait.wait_runs', wait)
    code, result, _ = invoke('one', 'two', 'three')
    assert code == 0 and result['complete']
    assert groups == {'gpu-a': ['one', 'three'], 'gpu-b': ['two']}
    assert [row['run_id'] for row in result['runs']] == ['one', 'two', 'three']
