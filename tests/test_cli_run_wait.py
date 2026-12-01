"""Experiment waiting reads identities locally but trusts only cloud completion."""
import copy
import json
import sqlite3
import sys
import types

import pytest

from ai_exp_app import cli
from ai_exp_app.config import Config
from ai_exp_app.db import Store, read_document
from ai_exp_app.locking import FileLock
from ai_exp_app.transport.ssh import RemoteError


@pytest.fixture
def waiting(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'workspace'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'settings.json'))
    monkeypatch.delenv('AI_EXP_REMOTE_AGENT', raising=False)
    monkeypatch.setattr(cli, 'client_for', lambda *_: pytest.fail('run wait started the API service'))
    monkeypatch.setattr(cli, 'service_module', lambda: pytest.fail('run wait started a polling service'))
    config = Config.load()
    config.save_local_settings({'ssh_alias': 'workspace', 'remote_state_dir': '/cloud/state'})
    calls = []
    fake = types.ModuleType('ai_exp_app.transport.run_wait')

    def wait(settings, request, *, on_event=None, reconnect_timeout=180):
        calls.append((copy.deepcopy(settings), copy.deepcopy(request), reconnect_timeout))
        path = config.data_dir / 'run-waits' / request['run_id'] / 'receipt.json'
        assert json.loads(path.read_text())['run_id'] == request['run_id']
        run = {'run_id': request['run_id'], 'project_id': 'p', 'remote_path': '/cloud/runs/r',
               'created_at': 123, 'status': 'running'}
        on_event({'type': 'connecting', 'attempt': 1})
        on_event({'type': 'accepted', 'run': run, 'cursor': {'opaque': 'attempt-a', 'state_dir': '/cloud/state'}})
        run = {**run, 'status': 'completed', 'exit_code': 0, 'success': True}
        on_event({'type': 'complete', 'run': run, 'cursor': {'opaque': 'attempt-a', 'state_dir': '/cloud/state'}})
        return {**run, 'connection_attempts': 1}

    fake.wait_run = wait
    monkeypatch.setitem(sys.modules, 'ai_exp_app.transport.run_wait', fake)

    def invoke(*args):
        code = cli.main(list(args))
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else None, captured.err

    return config, invoke, calls, fake


def test_unknown_id_waits_once_without_creating_database_or_starting_service(waiting):
    config, invoke, calls, _ = waiting
    code, result, error = invoke('run', 'wait', 'r', '--json', '--reconnect-timeout', '12')
    assert code == 0 and result['success'] and result['wait_complete']
    assert result['receipt'] == str(config.data_dir / 'run-waits/r/receipt.json')
    assert 'Waiting for experiment r' in error
    assert len(calls) == 1 and calls[0][1] == {'version': 1, 'run_id': 'r', 'expected': {}}
    assert calls[0][0]['ssh_alias'] == 'workspace' and calls[0][2] == 12
    assert calls[0][0]['_task_state_dir'] == str(config.data_dir / 'tasks')
    assert not (config.data_dir / 'app.sqlite3').exists()


def test_cached_success_is_not_used_and_binding_uses_cached_identity(waiting):
    config, invoke, calls, _ = waiting
    store = Store(config.data_dir / 'app.sqlite3')
    store.put('runs', 'r', {'id': 'r', 'status': 'completed', 'ssh_alias': 'original-host',
                          'project_id': 'p', 'run_dir': '/cloud/runs/r', 'created_at': 123})
    code, result, _ = invoke('run', 'wait', 'r')
    assert code == 0 and result['success'] and len(calls) == 1
    assert calls[0][0]['ssh_alias'] == 'original-host'
    assert calls[0][1]['expected'] == {'project_id': 'p', 'remote_path': '/cloud/runs/r', 'created_at': 123}


def test_uncertain_submission_supplies_host_without_scanning_other_requests(waiting):
    config, invoke, calls, _ = waiting
    store = Store(config.data_dir / 'app.sqlite3')
    store.put('submissions', 'r', {'alias': 'submission-host', 'payload': {'run_id': 'r', 'project_id': 'p'}})
    with store.connection() as db:
        db.execute('INSERT INTO documents VALUES (?, ?, ?)', ('runs', 'unrelated', 'not JSON'))
        db.execute('INSERT INTO documents VALUES (?, ?, ?)', ('submissions', 'unrelated', 'not JSON'))
    assert invoke('run', 'wait', 'r')[0] == 0
    assert calls[0][0]['ssh_alias'] == 'submission-host'
    assert calls[0][1]['expected'] == {'project_id': 'p'}


def test_external_runs_and_url_and_invalid_id_never_connect(waiting):
    config, invoke, calls, _ = waiting
    store = Store(config.data_dir / 'app.sqlite3')
    store.put('runs', 'outside', {'id': 'outside', 'external': True, 'status': 'external_running'})
    assert invoke('run', 'wait', 'outside')[0] == 2
    assert invoke('--url', 'http://localhost:8765', 'run', 'wait', 'r')[0] == 2
    assert invoke('run', 'wait', '../bad')[0] == 2
    assert calls == []


@pytest.mark.parametrize('status,exit_code', [('failed', 2), ('stopped', 0), ('paused', 0)])
def test_unsuccessful_terminal_result_returns_six(waiting, status, exit_code):
    _, invoke, _, module = waiting

    def wait(settings, request, **kwargs):
        return {'run_id': request['run_id'], 'status': status, 'exit_code': exit_code, 'success': False}

    module.wait_run = wait
    code, result, _ = invoke('run', 'wait', 'r')
    assert code == 6 and result['status'] == status and result['wait_complete']


def test_connection_failure_retains_binding_and_freezes_source_across_retries(waiting):
    config, invoke, calls, module = waiting
    original = module.wait_run

    def interrupted(settings, request, *, on_event=None, **kwargs):
        on_event({'type': 'accepted', 'run': {'run_id': 'r', 'created_at': 123, 'status': 'running'},
                  'cursor': {'opaque': 'attempt-a'}})
        on_event({'type': 'disconnected', 'error': 'link down'})
        raise RemoteError('RUN_WAIT_CONNECTION', 'link down')

    module.wait_run = interrupted
    assert invoke('run', 'wait', 'r')[0] == 3
    receipt = json.loads((config.data_dir / 'run-waits/r/receipt.json').read_text())
    assert receipt['cursor'] == {'opaque': 'attempt-a'} and not receipt['complete']
    config.save_local_settings({'ssh_alias': 'new-host', 'remote_state_dir': '/different/state'})
    module.wait_run = original
    assert invoke('run', 'wait', 'r')[0] == 0
    assert calls[0][0]['ssh_alias'] == 'workspace' and calls[0][0]['remote_state_dir'] == '/cloud/state'
    assert calls[0][1]['cursor'] == {'opaque': 'attempt-a'}
    assert calls[0][1]['expected'] == {'created_at': 123}


def test_completed_wait_rebinds_current_attempt_but_keeps_original_run_identity(waiting):
    config, invoke, calls, _ = waiting
    assert invoke('run', 'wait', 'r')[0] == 0
    config.save_local_settings({'ssh_alias': 'new-host'})
    assert invoke('run', 'wait', 'r')[0] == 0
    assert len(calls) == 2 and 'cursor' not in calls[1][1]
    assert calls[1][0]['ssh_alias'] == 'workspace'
    assert calls[1][1]['expected'] == {'project_id': 'p', 'remote_path': '/cloud/runs/r',
                                     'created_at': 123, 'state_dir': '/cloud/state'}


def test_interrupt_returns_130_and_preserves_cursor_without_stopping_experiment(waiting):
    config, invoke, calls, module = waiting

    def interrupt(settings, request, *, on_event=None, **kwargs):
        on_event({'type': 'bound', 'run': {'run_id': 'r', 'status': 'running'},
                  'cursor': {'opaque': 'attempt-a'}})
        raise KeyboardInterrupt

    module.wait_run = interrupt
    code, result, error = invoke('run', 'wait', 'r')
    assert code == 130 and not result['wait_complete'] and result['last_event'] == 'interrupted'
    assert 'experiment continues' in error
    receipt = json.loads((config.data_dir / 'run-waits/r/receipt.json').read_text())
    assert receipt['cursor'] == {'opaque': 'attempt-a'}


def test_mismatched_response_is_not_success(waiting):
    _, invoke, _, module = waiting

    def wrong(settings, request, **kwargs):
        return {'run_id': 'somebody-else', 'success': True, 'status': 'completed'}

    module.wait_run = wrong
    assert invoke('run', 'wait', 'r')[0] == 3


def test_concurrent_wait_for_same_run_is_rejected_before_connect(waiting):
    config, invoke, calls, _ = waiting
    directory = config.data_dir / 'run-waits/r'
    directory.mkdir(parents=True)
    with FileLock(directory / 'wait.lock'):
        assert invoke('run', 'wait', 'r')[0] == 3
    assert calls == []


def test_read_document_sees_committed_wal_and_does_not_initialize_missing_database(tmp_path):
    database = tmp_path / 'workspace.sqlite'
    assert read_document(database, 'runs', 'r') is None
    assert not database.exists()
    Store(database)
    with sqlite3.connect(database) as writer:
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('INSERT INTO documents VALUES (?, ?, ?)', ('runs', 'r', '{"status":"running"}'))
        writer.commit()
        assert database.with_name(database.name + '-wal').stat().st_size > 0
        assert read_document(database, 'runs', 'r') == {'status': 'running'}


@pytest.mark.parametrize('option', [(), ('--reconnect-timeout', 'unlimited'), ('--reconnect-timeout', 'inf')])
def test_run_wait_has_unlimited_reconnect_budget(waiting, option):
    _, invoke, calls, _ = waiting
    code, result, _ = invoke('run', 'wait', 'r', *option, '--json')
    assert code == 0 and result['wait_complete']
    assert calls[0][2] == float('inf')
