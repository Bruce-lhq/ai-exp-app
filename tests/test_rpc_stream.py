import os
import subprocess
import sys

import pytest

from ai_exp_app.remote_install import build_agent
from ai_exp_app.transport import ssh


def request(identity, path):
    return {'version': 1, 'request_id': identity, 'operation': 'read_log',
            'payload': {'path': str(path)}}


@pytest.mark.skipif(os.name == 'nt', reason='Remote agent uses POSIX process support')
def test_rpc_stream_uses_one_real_agent_process(tmp_path, monkeypatch):
    agent = build_agent(tmp_path / 'agent.pyz')
    settings = {'connection_mode': 'local', 'ssh_alias': 'gpu', 'remote_agent': str(agent),
                'remote_python': sys.executable, 'remote_state_dir': str(tmp_path / 'state')}
    monkeypatch.setattr(ssh, 'local_settings', lambda: settings)
    monkeypatch.delenv('AI_EXP_REMOTE_AGENT', raising=False)
    runs = []
    for i in range(3):
        path = tmp_path / f'run-{i}'
        path.mkdir()
        (path / 'train.log').write_text(f'实验 {i}', encoding='utf-8')
        runs.append(path)

    launched = []
    real_popen = subprocess.Popen

    def launch(argv, **kwargs):
        process = real_popen(argv, **kwargs)
        launched.append((argv, process))
        return process

    monkeypatch.setattr(subprocess, 'Popen', launch)
    with ssh.rpc_stream('gpu'):
        assert not launched
        for i, path in enumerate(runs):
            assert ssh.call_remote('gpu', request(str(i), path))['content'] == f'实验 {i}'
        assert len(launched) == 1
        assert launched[0][0][-1] == 'rpc-stream'
    assert launched[0][1].poll() == 0
    assert not (tmp_path / 'state').exists()


def test_rpc_stream_disconnect_does_not_reopen_or_fallback(tmp_path, monkeypatch):
    settings = {'connection_mode': 'ssh', 'ssh_alias': 'gpu', 'remote_agent': 'agent.pyz'}
    monkeypatch.setattr(ssh, 'local_settings', lambda: settings)
    monkeypatch.setattr(ssh, '_gate_enter', lambda _: True)
    monkeypatch.setattr(ssh, '_gate_report', lambda _: None)
    launches = []

    def argv(*args):
        launches.append(args)
        return [sys.executable, '-c', 'import sys; sys.stdin.readline(); raise SystemExit(255)']

    monkeypatch.setattr(ssh, 'build_agent_argv', argv)
    with ssh.rpc_stream('gpu'):
        with pytest.raises(ssh.RemoteError, match='原请求 ID'):
            ssh.call_remote('gpu', request('first', tmp_path), timeout_s=2)
        with pytest.raises(ssh.RemoteError, match='原请求 ID'):
            ssh.call_remote('gpu', request('second', tmp_path), timeout_s=2)
    assert len(launches) == 1
