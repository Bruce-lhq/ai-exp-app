"""Actual packaged agent and CLI, with isolated cloud state and no GPU/network."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from ai_exp_app.config import Config
from ai_exp_app.remote_install import build_agent
from ai_exp_remote.state import Store, emit


@pytest.fixture
def workspace(tmp_path):
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    data = tmp_path / 'local'
    config = Config(data, data / 'cache', config_file=tmp_path / 'config.json')
    config.save_local_settings({'connection_mode': 'local', 'ssh_alias': 'test',
        'remote_agent': str(build_agent(cloud / 'agent.pyz')), 'remote_python': sys.executable,
        'remote_root': str(cloud), 'remote_state_dir': str(cloud / 'state')})
    env = {key: value for key, value in os.environ.items() if not key.startswith('AI_EXP_')}
    env.update(AI_EXP_DATA_DIR=str(data), AI_EXP_CONFIG_FILE=str(config.config_file), AI_EXP_CACHE_ROOT=str(data / 'cache'))
    store = Store(cloud / 'state')
    run = {'run_id': 'experiment', 'project_id': 'p', 'display_name': 'Isolated experiment',
           'created_at': 1, 'remote_path': str(cloud / 'output'), 'status': 'queued', 'attempts': []}
    with store.transaction() as state:
        state['runs']['experiment'] = run
        emit(state, 'accepted', run)
    command = [sys.executable, '-m', 'ai_exp_app.cli', 'run', 'wait', 'experiment', '--json']
    return store, command, env, data


def set_terminal(store, status, code):
    with store.transaction() as state:
        run = state['runs']['experiment']
        run.update(status=status, attempt_id='a', exit={'exit_code': code}, ended_at=time.time())
        run['attempts'] = [{'attempt_id': 'a', 'status': status, 'exit': run['exit'], 'ended_at': run['ended_at']}]
        emit(state, status, run)


@pytest.mark.parametrize('status,code,cli_code', [('completed', 0, 0), ('failed', 7, 6), ('paused', -15, 6), ('stopped', -15, 6)])
def test_packaged_terminal_result_without_local_service(workspace, status, code, cli_code):
    store, command, env, data = workspace
    set_terminal(store, status, code)
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == cli_code, (result.stdout, result.stderr)
    output = json.loads(result.stdout)
    assert output['status'] == status and output['exit_code'] == code
    assert output['wait_complete'] and output['connection_attempts'] == 1
    assert not (data / 'app.sqlite3').exists() and not (data / 'service.json').exists()


def receipt_until(data, event, process):
    receipt = data / 'run-waits/experiment/receipt.json'
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if receipt.exists() and json.loads(receipt.read_text()).get('last_event') == event:
            return json.loads(receipt.read_text())
        assert process.poll() is None, process.communicate()
        time.sleep(.01)
    pytest.fail('Timed out waiting for local receipt event: ' + event)


def test_packaged_queue_to_completion_and_interrupt_does_not_cancel(workspace):
    import fcntl
    store, command, env, data = workspace
    with (store.root / 'daemon.lock').open('a') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            first = receipt_until(data, 'accepted', process)
            assert first['run']['status'] == 'queued'
            process.send_signal(signal.SIGINT)
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 130, (stdout, stderr)
            assert json.loads(stdout)['last_event'] == 'interrupted'
            with store.transaction(write=False) as state:
                assert state['runs']['experiment']['status'] == 'queued'
            process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            receipt_until(data, 'accepted', process)
            with store.transaction() as state:
                run = state['runs']['experiment']
                run.update(status='running', attempt_id='a', attempts=[{'attempt_id': 'a', 'started_at': time.time()}])
                emit(state, 'started', run)
            bound = receipt_until(data, 'bound', process)
            assert bound['cursor']['attempt_id'] == 'a'
            set_terminal(store, 'completed', 0)
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 0, (stdout, stderr)
            result = json.loads(stdout)
            assert result['success'] and result['connection_attempts'] == 1
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
