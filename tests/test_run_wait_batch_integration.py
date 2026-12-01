"""Real CLI and packaged cloud streams prove batch binding, isolation and interruption."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from ai_exp_app.config import Config
from ai_exp_app.locking import FileLock
from ai_exp_app.remote_install import build_agent
from ai_exp_remote.state import Store, emit


@pytest.fixture
def batch_workspace(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    data = tmp_path / 'local'
    config = Config(data, data / 'cache', config_file=tmp_path / 'config.json')
    config.save_local_settings({'connection_mode': 'local', 'ssh_alias': 'test',
        'remote_agent': str(build_agent(cloud / 'agent.pyz')), 'remote_python': sys.executable,
        'remote_root': str(cloud), 'remote_state_dir': str(cloud / 'state')})
    env = {key: value for key, value in os.environ.items() if not key.startswith('AI_EXP_')}
    env.update(AI_EXP_DATA_DIR=str(data), AI_EXP_CONFIG_FILE=str(config.config_file),
               AI_EXP_CACHE_ROOT=str(data / 'cache'))
    store = Store(cloud / 'state')
    with store.transaction() as state:
        for identity in ('slow', 'fast', 'third'):
            run = {'run_id': identity, 'project_id': 'p', 'display_name': identity,
                   'created_at': 1, 'remote_path': str(cloud / identity),
                   'status': 'queued', 'attempts': []}
            state['runs'][identity] = run
            emit(state, 'accepted', run)
    prefix = [sys.executable, '-m', 'ai_exp_app.cli', 'run', 'wait']
    return store, prefix, env, data


def change_run(store, identity, status, code=0):
    with store.transaction() as state:
        run = state['runs'][identity]
        attempt_id = identity + '-attempt'
        run.update(status=status, attempt_id=attempt_id)
        attempt = {'attempt_id': attempt_id, 'status': status}
        if status in {'completed', 'failed', 'stopped', 'paused'}:
            run.update(exit={'exit_code': code}, ended_at=time.time())
            attempt.update(exit=run['exit'], ended_at=run['ended_at'])
        else:
            attempt['started_at'] = time.time()
        run['attempts'] = [attempt]
        emit(state, 'started' if status == 'running' else status, run)


@contextmanager
def running_cli(command, env):
    process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def local_receipt(data, identity):
    path = data / 'run-waits' / identity / 'receipt.json'
    return json.loads(path.read_text()) if path.exists() else None


def await_receipts(data, expected, process):
    """Observe test-owned local files only; no business status query or cloud polling."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        records = {identity: local_receipt(data, identity) for identity in expected}
        if all(record and expected[identity](record) for identity, record in records.items()):
            return records
        assert process.poll() is None, process.communicate()
        time.sleep(.01)
    pytest.fail('Timed out awaiting local batch receipts: ' + repr(records))


def output(process, expected):
    stdout, stderr = process.communicate(timeout=15)
    assert process.returncode == expected, (stdout, stderr)
    value = json.loads(stdout)
    assert value['exit_code'] == expected
    assert Path(value['receipt']).is_file()
    return value


def await_aggregate(data, predicate, process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        paths = list((data / 'run-waits/batches').glob('*/receipt.json'))
        if paths:
            value = json.loads(paths[0].read_text())
            if predicate(value): return value
        assert process.poll() is None, process.communicate()
        time.sleep(.01)
    pytest.fail('Timed out awaiting durable partial batch receipt')


def test_packaged_all_success_batch_keeps_order_and_deduplicates(batch_workspace):
    store, prefix, env, data = batch_workspace
    for identity in ('fast', 'slow'):
        change_run(store, identity, 'completed')
    with running_cli([*prefix, 'fast', 'slow', 'fast', '--json'], env) as process:
        result = output(process, 0)
    assert result['complete']
    assert result['counts'] == {'total': 2, 'succeeded': 2, 'failed': 0, 'unknown': 0, 'interrupted': 0, 'pending': 0}
    assert [run['run_id'] for run in result['runs']] == ['fast', 'slow']
    assert all(run['success'] and run['wait_complete'] and run['exit_code'] == 0 for run in result['runs'])
    assert all(run['connection_attempts'] == 1 for run in result['runs'])
    assert result['reconnect_budget']['limit_seconds'] is None
    assert result['reconnect_budget']['remaining_seconds'] is None
    assert not (data / 'app.sqlite3').exists() and not (data / 'service.json').exists()


@pytest.mark.skipif(os.name == 'nt', reason='Cloud scheduler lock uses POSIX flock')
def test_all_streams_bind_before_first_finishes_and_failure_does_not_cancel_others(batch_workspace):
    import fcntl
    store, prefix, env, data = batch_workspace
    with (store.root / 'daemon.lock').open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        with running_cli([*prefix, 'slow', 'fast', 'third', '--json'], env) as process:
            accepted = await_receipts(data, {identity: lambda r: r.get('last_event') == 'accepted'
                                             for identity in ('slow', 'fast', 'third')}, process)
            assert all(r['run']['status'] == 'queued' for r in accepted.values())
            change_run(store, 'fast', 'failed', 9)
            await_receipts(data, {'fast': lambda r: r.get('complete') is True}, process)
            partial = await_aggregate(data, lambda r: r['counts']['failed'] == 1, process)
            assert partial['counts']['pending'] == 2 and not partial['complete']
            assert partial['exit_code'] is None
            fast = next(run for run in partial['runs'] if run['run_id'] == 'fast')
            assert 'failed' in fast['failure_reason'] and '9' in fast['failure_reason']
            assert process.poll() is None
            assert local_receipt(data, 'slow')['complete'] is False
            change_run(store, 'third', 'completed')
            change_run(store, 'slow', 'completed')
            result = output(process, 6)
    assert result['complete']
    assert result['counts'] == {'total': 3, 'succeeded': 2, 'failed': 1, 'unknown': 0, 'interrupted': 0, 'pending': 0}
    assert [(run['run_id'], run['status'], run['exit_code']) for run in result['runs']] == [
        ('slow', 'completed', 0), ('fast', 'failed', 9), ('third', 'completed', 0)]
    for run in result['runs']:
        receipt = json.loads(Path(run['receipt']).read_text())
        assert receipt['cursor']['attempt_id'] == run['run_id'] + '-attempt'
        assert run['connection_attempts'] == 1


@pytest.mark.skipif(os.name == 'nt', reason='Cloud scheduler lock uses POSIX flock')
def test_unknown_run_does_not_prevent_healthy_wait_and_overrides_failure_exit(batch_workspace):
    import fcntl
    store, prefix, env, data = batch_workspace
    change_run(store, 'fast', 'failed', 7)
    with (store.root / 'daemon.lock').open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        with running_cli([*prefix, 'missing', 'fast', 'slow', '--json'], env) as process:
            await_receipts(data, {'missing': lambda r: r.get('last_event') == 'error',
                                 'fast': lambda r: r.get('complete') is True,
                                 'slow': lambda r: r.get('last_event') == 'accepted'}, process)
            assert process.poll() is None
            change_run(store, 'slow', 'completed')
            result = output(process, 3)
    rows = {run['run_id']: run for run in result['runs']}
    assert result['counts'] == {'total': 3, 'succeeded': 1, 'failed': 1, 'unknown': 1, 'interrupted': 0, 'pending': 0}
    assert not rows['missing']['wait_complete'] and rows['missing'].get('error')
    assert rows['fast']['status'] == 'failed' and rows['fast']['exit_code'] == 7
    assert rows['slow']['success'] is True


@pytest.mark.skipif(os.name == 'nt', reason='SIGINT and cloud scheduler lock use POSIX semantics')
def test_interrupt_keeps_completed_result_and_bound_attempt_without_cancelling_cloud(batch_workspace):
    import fcntl
    store, prefix, env, data = batch_workspace
    change_run(store, 'fast', 'completed')
    change_run(store, 'slow', 'running')
    command = [*prefix, 'fast', 'slow', '--json']
    with (store.root / 'daemon.lock').open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        with running_cli(command, env) as process:
            await_receipts(data, {'fast': lambda r: r.get('complete') is True,
                                 'slow': lambda r: r.get('cursor', {}).get('attempt_id') == 'slow-attempt'}, process)
            process.send_signal(signal.SIGINT)
            result = output(process, 130)
    rows = {run['run_id']: run for run in result['runs']}
    assert rows['fast']['success'] and rows['fast']['wait_complete']
    assert not rows['slow']['wait_complete']
    assert result['counts']['interrupted'] == 1
    receipt = local_receipt(data, 'slow')
    assert receipt['last_event'] == 'interrupted' and receipt['cursor']['attempt_id'] == 'slow-attempt'
    with FileLock(data / 'run-waits/slow/wait.lock'):
        pass
    with store.transaction(write=False) as state:
        assert state['runs']['slow']['status'] == 'running'
        assert 'stop_requested' not in state['runs']['slow']
    change_run(store, 'slow', 'completed')
    with running_cli(command, env) as process:
        resumed = output(process, 0)
    assert all(run['wait_complete'] and run['success'] for run in resumed['runs'])
    assert local_receipt(data, 'slow')['cursor']['attempt_id'] == 'slow-attempt'
