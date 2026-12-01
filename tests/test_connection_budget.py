import json
import subprocess
from types import SimpleNamespace

import pytest

from ai_exp_app import workspace_api
from ai_exp_app.db import Store
from ai_exp_app.transport import ssh


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(ssh.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(ssh.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


@pytest.mark.parametrize('operation', ['status', 'metric_series', 'read_log'])
def test_foreground_read_budget_includes_backoff(monkeypatch, clock, operation):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'remote_agent': '/tmp/agent.pyz', 'remote_python': 'python3'})
    ssh._gate_next_slot = 11
    calls = []

    def run(argv, **kwargs):
        calls.append(kwargs['timeout'])
        clock[0] += kwargs['timeout']
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    monkeypatch.setattr(ssh.subprocess, 'run', run)
    with pytest.raises(ssh.RemoteError, match='读取超时'):
        ssh.call_remote('gpu', {'version': 1, 'request_id': 'read', 'operation': operation})
    assert calls == [1]
    assert clock[0] == 12


def test_expired_read_budget_does_not_start_process(monkeypatch, clock):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'remote_agent': '/tmp/agent.pyz', 'remote_python': 'python3'})
    ssh._gate_next_slot = 11
    # The operating system may wake a waiting thread after its deadline.
    monkeypatch.setattr(ssh.time, 'sleep', lambda seconds: clock.__setitem__(0, 13))
    monkeypatch.setattr(ssh.subprocess, 'run', lambda *a, **kw: pytest.fail('expired request started SSH'))
    with pytest.raises(ssh.RemoteError) as error:
        ssh.call_remote('gpu', {'version': 1, 'request_id': 'read', 'operation': 'status'})
    assert error.value.code == 'SSH_TIMEOUT'


def workspace(tmp_path, monkeypatch, mode='ssh'):
    config = SimpleNamespace(local_settings={
        'ssh_alias': 'gpu', 'workspace_sync_port': '8765', 'connection_mode': mode})
    monkeypatch.setattr(workspace_api, 'build_agent_argv', lambda *args: ['fake-agent'])
    return workspace_api.WorkspaceSync(Store(tmp_path / 'db'), config)


def test_workspace_sync_respects_existing_connection_backoff(tmp_path, monkeypatch, clock):
    sync = workspace(tmp_path, monkeypatch)
    ssh._gate_next_slot = 50
    monkeypatch.setattr(workspace_api.subprocess, 'run', lambda *a, **kw: pytest.fail('backoff ignored'))
    with pytest.raises(RuntimeError, match='退避'):
        sync.forward({'changes': []})


@pytest.mark.parametrize('timeout', [False, True])
def test_workspace_failure_slows_other_ssh_requests(tmp_path, monkeypatch, clock, timeout):
    sync = workspace(tmp_path, monkeypatch)

    def run(argv, **kwargs):
        if timeout:
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        return subprocess.CompletedProcess(argv, 255, '', 'connection closed')

    monkeypatch.setattr(workspace_api.subprocess, 'run', run)
    with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
        sync.forward({'changes': []})
    assert not ssh._gate_enter(0)


def test_workspace_success_resets_shared_backoff(tmp_path, monkeypatch, clock):
    sync = workspace(tmp_path, monkeypatch)
    ssh._gate_report(False)
    monkeypatch.setattr(workspace_api.subprocess, 'run', lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, json.dumps({'records': []}), ''))
    assert sync.forward({'changes': []}) == {'records': []}
    assert clock[0] == 3
    assert ssh._gate_enter(0)


def test_local_workspace_sync_ignores_and_preserves_ssh_backoff(tmp_path, monkeypatch, clock):
    sync = workspace(tmp_path, monkeypatch, mode='local')
    ssh._gate_report(False)
    monkeypatch.setattr(workspace_api.subprocess, 'run', lambda argv, **kw:
                        subprocess.CompletedProcess(argv, 0, '{"records": []}', ''))
    assert sync.forward({'changes': []}) == {'records': []}
    assert clock[0] == 0
    assert not ssh._gate_enter(0)
