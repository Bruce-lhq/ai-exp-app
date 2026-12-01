"""Connection error diagnostics, using stubs/local children only; no network."""
import subprocess
import sys

import pytest

from ai_exp_app.transport import ssh, tasks


def test_submit_mux_refusal_is_specific_and_does_not_retry(monkeypatch):
    monkeypatch.setattr(ssh, 'local_settings', lambda: {'connection_mode': 'ssh'})
    monkeypatch.setattr(ssh, 'build_agent_argv', lambda *args: ['stub-ssh'])
    monkeypatch.setattr(ssh, '_gate_enter', lambda _: True)
    reports = []
    monkeypatch.setattr(ssh, '_gate_report', reports.append)
    stderr = 'mux_client_request_session: session request failed: Session open refused by peer\n'
    monkeypatch.setattr(ssh.subprocess, 'run', lambda *args, **kwargs:
                        subprocess.CompletedProcess(args[0], 255, '', stderr))
    with pytest.raises(ssh.RemoteError) as error:
        ssh.call_remote('gpu', {'operation': 'submit', 'request_id': 'fixed-id'})
    assert error.value.code == 'SSH_SESSION_REFUSED'
    assert error.value.details == stderr and '原请求 ID' in error.value.message
    assert reports == [False]


def test_cooldown_after_generic_timeout_does_not_claim_gateway_rejection(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(ssh.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(ssh, 'local_settings', lambda: {
        'connection_mode': 'ssh', 'remote_agent': '/agent.pyz', 'remote_python': 'python3'})
    monkeypatch.setattr(ssh, 'build_agent_argv', lambda *args: ['stub-agent'])
    attempts = []

    def timeout(argv, **kwargs):
        attempts.append(argv)
        now[0] += kwargs['timeout']
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    monkeypatch.setattr(ssh.subprocess, 'run', timeout)
    request = {'version': 1, 'request_id': 'read', 'operation': 'status'}
    with pytest.raises(ssh.RemoteError, match='读取超时'):
        ssh.call_remote('gpu', request, timeout_s=1)
    delay, slot = ssh._gate_delay, ssh._gate_next_slot
    with pytest.raises(ssh.RemoteError) as error:
        ssh.call_remote('gpu', request, timeout_s=1)
    assert error.value.code == 'SSH_TIMEOUT'
    assert '退避' in error.value.message and '时间预算' in error.value.message
    assert '网关' not in error.value.message and '拒绝' not in error.value.message
    assert len(attempts) == 1  # No connection attempt while cooling down.
    assert (ssh._gate_delay, ssh._gate_next_slot) == (delay, slot)
    assert delay == 3


@pytest.mark.parametrize('stderr', [b'', '代理启动停滞，尚未收到结果帧'.encode(),
                                    b'old diagnostic: '+b'x'*4000+b'\xff tail diagnostic'])
def test_task_handshake_timeout_keeps_captured_stderr(monkeypatch, tmp_path, stderr):
    script = tmp_path / 'stalled_agent.py'
    script.write_text('import sys,time\n'
                      f'sys.stderr.buffer.write({stderr!r})\n'
                      'sys.stderr.buffer.flush()\n'
                      'sys.stdin.readline()\n'
                      'time.sleep(5)\n')
    commands = []

    def local_command(*args):
        commands.append(args)
        return [sys.executable, str(script)]

    monkeypatch.setattr(tasks, 'build_agent_argv', local_command)
    monkeypatch.setattr(tasks, 'HANDSHAKE_TIMEOUT', .2)
    settings = {'ssh_alias': 'stub', 'connection_mode': 'local', 'remote_agent': str(script),
                'remote_python': sys.executable, 'remote_state_dir': str(tmp_path / 'state')}
    events = []
    request = {'version': 1, 'action': 'wait', 'task_id': 'existing-task'}
    with pytest.raises(ssh.RemoteError) as error:
        tasks.execute_task(settings, request, tmp_path / 'out', reconnect_timeout=0,
                           on_event=events.append)
    assert error.value.code == 'TASK_CONNECTION'
    assert 'Timed out establishing the task result channel' in error.value.message
    assert 'existing-task' in error.value.message
    expected = stderr[-3000:].decode('utf-8', errors='replace').strip()
    if expected:
        assert error.value.message.endswith(': '+expected)
        assert events[-1]['error'].endswith(': '+expected)
    else:
        assert error.value.message.endswith('Timed out establishing the task result channel')
    if len(stderr) > 3000:
        assert 'old diagnostic:' not in error.value.message
    assert len(commands) == 1
    assert [event['type'] for event in events] == ['connecting', 'disconnected']
    assert not any(event['type'] == 'accepted' for event in events)
