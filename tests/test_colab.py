import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai_exp_app import cli, colab, machines, remote_install
from ai_exp_app.app import create_app
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.transport.ssh import build_agent_argv, build_ssh_argv, ssh_prefix


def _make_fake_colab(tmp_path: Path, *, sessions_out: str = '', new_rc: int = 0, stop_rc: int = 0, sleep_on: str = '') -> tuple[Path, Path]:
    log_file = tmp_path / 'colab_calls.jsonl'
    script = tmp_path / 'fake colab.py'
    script.write_text(
        f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

log_file = Path({str(log_file)!r})
args = sys.argv[1:]
with log_file.open('a', encoding='utf-8') as f:
    f.write(json.dumps(args) + '\\n')

cmd = args[0] if args else ''
if {sleep_on!r} and cmd == {sleep_on!r}:
    time.sleep(5)
if cmd == 'sessions':
    print({sessions_out!r}, end='')
    sys.exit(0)
if cmd == 'usage':
    print('Compute units: 98.5\\nRate: 1.9/hr')
    sys.exit(0)
if cmd == 'new':
    if {new_rc} != 0:
        print('Allocation refused', file=sys.stderr)
        sys.exit({new_rc})
    print('[colab] Session READY.')
    sys.exit(0)
if cmd == 'stop':
    if {stop_rc} != 0:
        print('stop failed', file=sys.stderr)
        sys.exit({stop_rc})
    print('[colab] Session terminated.')
    sys.exit(0)
sys.exit(0)
""",
        encoding='utf-8',
    )
    script.chmod(0o755)
    return script, log_file


def _setup_home_keys(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / 'home'
    ssh_dir = home / '.ssh'
    ssh_dir.mkdir(parents=True, exist_ok=True)
    (ssh_dir / 'id_ed25519').write_text('PRIVATE', encoding='utf-8')
    (ssh_dir / 'id_ed25519.pub').write_text('ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest test@local\n', encoding='utf-8')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    return home


def _isolated_config(tmp_path: Path, monkeypatch) -> Config:
    data_dir = tmp_path / 'workspace'
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(data_dir))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(data_dir / 'config.local.json'))
    monkeypatch.setenv('AI_EXP_CACHE_ROOT', str(data_dir / 'cache'))
    return Config.load(data_dir)


def test_parse_sessions():
    raw = """
[smoke-t4] m-s-abc123 | Hardware: T4 | Shape: STANDARD | Variant: GPU
[?] m-s-usw4a3-2l6xzze1aj214 | Hardware: CPU | Shape: Standard | Variant: DEFAULT
[?] m-s-orphan | Hardware: NONE | Shape: HIGH_RAM | Variant: DEFAULT
[colab] No active sessions found on server.
"""
    parsed = colab.parse_sessions(raw)
    assert parsed == [
        {'name': 'smoke-t4', 'endpoint': 'm-s-abc123', 'hardware': 'T4', 'shape': 'STANDARD', 'variant': 'GPU'},
        {'name': None, 'endpoint': 'm-s-usw4a3-2l6xzze1aj214', 'hardware': 'CPU', 'shape': 'Standard', 'variant': 'DEFAULT'},
        {'name': None, 'endpoint': 'm-s-orphan', 'hardware': 'NONE', 'shape': 'HIGH_RAM', 'variant': 'DEFAULT'},
    ]
    assert colab.parse_sessions('[colab] No active sessions found on server.') == []


def test_ssh_prefix_and_build_agent_argv_preserve_default_and_support_config(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    base_settings = {
        'connection_mode': 'ssh',
        'ssh_alias': 'gpu',
        'ssh_config_file': '',
        'remote_agent': '.local/share/ai-exp-app/agent.pyz',
        'remote_python': 'python3',
    }
    assert ssh_prefix(base_settings, 12) == ['ssh', 'gpu', '-o', 'ConnectTimeout=12']
    assert build_ssh_argv('ssh', 'gpu', '/tmp/agent.pyz') == [
        'ssh', 'gpu', '-o', 'ConnectTimeout=12', 'python3 /tmp/agent.pyz rpc',
    ]

    cfg_path = str(tmp_path / 'colab_ssh_config')
    colab_settings = {**base_settings, 'ssh_alias': 'colab-smoke', 'ssh_config_file': cfg_path}
    assert ssh_prefix(colab_settings, 8) == ['ssh', 'colab-smoke', '-F', cfg_path, '-o', 'ConnectTimeout=8']
    assert build_agent_argv('colab-smoke', colab_settings) == [
        'ssh', 'colab-smoke', '-F', cfg_path, '-o', 'ConnectTimeout=12',
        "python3 .local/share/ai-exp-app/agent.pyz rpc",
    ]


def test_config_rejects_relative_ssh_config_file(tmp_path):
    cfg = Config.load(tmp_path / 'ws')
    with pytest.raises(ValueError, match='ssh_config_file'):
        cfg.save_local_settings({'ssh_config_file': 'relative/ssh_config'})
    saved = cfg.save_local_settings({'ssh_config_file': str(tmp_path / 'ssh_config')})
    assert saved['ssh_config_file'] == str(tmp_path / 'ssh_config')


def test_save_machine_preserves_colab_meta(tmp_path):
    cfg = Config.load(tmp_path / 'ws')
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    meta = {
        'session': 'smoke',
        'accelerator': 'T4',
        'high_mem': False,
        'created_at': 1234.5,
        'origin': 'created',
    }
    created = machines.save_machine(cfg, 'colab-smoke', {
        'create_only': True,
        'label': 'Colab · T4',
        'colab': meta,
        'local_settings': {
            'ssh_alias': 'colab-smoke',
            'ssh_config_file': str(tmp_path / 'ssh_config'),
            'remote_runs_root': '/content/ai-exp/runs',
        },
    })
    assert created['colab'] == meta

    updated = machines.save_machine(cfg, 'colab-smoke', {
        'local_settings': {'remote_python': '/usr/bin/python3'},
    })
    assert updated['colab'] == meta
    assert updated['local_settings']['remote_python'] == '/usr/bin/python3'


def test_write_ssh_config_content_and_permissions(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    cfg = _isolated_config(tmp_path, monkeypatch)
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    fake_bin, _ = _make_fake_colab(tmp_path)
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    machines.save_machine(cfg, 'colab-smoke-1', {
        'colab': {'session': 'smoke-1', 'accelerator': 'T4', 'high_mem': False, 'created_at': 1.0, 'origin': 'created'},
        'local_settings': {'ssh_alias': 'colab-smoke-1', 'remote_runs_root': '/content/ai-exp/runs'},
    })
    out = colab.write_ssh_config(cfg)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    text = out.read_text(encoding='utf-8')
    assert 'Host colab-smoke-1' in text
    assert 'HostName colab-runtime' in text
    assert 'User root' in text
    assert f"'{fake_bin}' ssh --proxy-mode -s smoke-1 -i" in text
    assert 'ControlMaster auto' in text
    assert 'ControlPath /tmp/aiexp-colab-%C' in text


def test_up_happy_path_and_duplicate_rejection(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    cfg = _isolated_config(tmp_path, monkeypatch)
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    fake_bin, log_file = _make_fake_colab(tmp_path, sessions_out='[colab] No active sessions found on server.\n')
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    installed = []
    monkeypatch.setattr(remote_install, 'install_agent', lambda c: installed.append(c.local_settings['ssh_alias']) or {'installed': 'ok'})

    def fake_run(argv, **kwargs):
        if argv and Path(argv[0]).name == 'ssh':
            return subprocess.CompletedProcess(argv, 0, stdout='/usr/bin/python3.10\nGPU 0: Tesla T4 (UUID: GPU-123)\n', stderr='')
        return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

    real_run = subprocess.run
    monkeypatch.setattr(colab.subprocess, 'run', lambda argv, **kw: fake_run(argv, **kw) if Path(argv[0]).name == 'ssh' else real_run(argv, **kw))

    res = colab.up(cfg, 'smoke-t4', gpu='T4')
    assert res['machine'] == 'colab-smoke-t4'
    assert res['python'] == '/usr/bin/python3.10'
    assert res['gpus'] == ['GPU 0: Tesla T4 (UUID: GPU-123)']
    assert installed == ['colab-smoke-t4']

    target_cfg = machines.target(cfg, 'colab-smoke-t4')
    assert target_cfg.local_settings['remote_python'] == '/usr/bin/python3.10'
    assert target_cfg.local_settings['ssh_config_file'] == str(colab.ssh_config_path(cfg))

    calls = [json.loads(line) for line in log_file.read_text(encoding='utf-8').splitlines()]
    assert ['new', '-s', 'smoke-t4', '--gpu', 'T4'] in calls

    with pytest.raises(ValueError, match='已存在'):
        colab.up(cfg, 'smoke-t4', gpu='T4')


def test_up_rollback_on_probe_failure_created_vs_attached(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    cfg = _isolated_config(tmp_path, monkeypatch)
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    fake_bin, log_file = _make_fake_colab(
        tmp_path,
        sessions_out='[existing-1] m-s-ex | Hardware: L4 | Shape: STANDARD | Variant: GPU\n',
    )
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    real_run = subprocess.run

    def fail_ssh(argv, **kw):
        if Path(argv[0]).name == 'ssh':
            return subprocess.CompletedProcess(argv, 255, stdout='', stderr='Connection closed')
        return real_run(argv, **kw)

    monkeypatch.setattr(colab.subprocess, 'run', fail_ssh)

    with pytest.raises(RuntimeError, match='已回滚'):
        colab.up(cfg, 'fresh-1', gpu='T4')
    calls = [json.loads(line) for line in log_file.read_text(encoding='utf-8').splitlines()]
    assert ['stop', '-s', 'fresh-1'] in calls
    assert 'colab-fresh-1' not in machines.profiles(cfg)

    log_file.write_text('', encoding='utf-8')
    with pytest.raises(RuntimeError, match='已回滚'):
        colab.up(cfg, 'existing-1', attach=True)
    attach_calls = [json.loads(line) for line in log_file.read_text(encoding='utf-8').splitlines()]
    assert ['stop', '-s', 'existing-1'] not in attach_calls
    assert 'colab-existing-1' not in machines.profiles(cfg)


def test_down_blocks_active_runs_unless_forced(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    cfg = _isolated_config(tmp_path, monkeypatch)
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    fake_bin, log_file = _make_fake_colab(tmp_path)
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    machines.save_machine(cfg, 'colab-job', {
        'colab': {'session': 'job', 'accelerator': 'T4', 'high_mem': False, 'created_at': 1.0, 'origin': 'created'},
        'local_settings': {
            'ssh_alias': 'colab-job',
            'ssh_config_file': str(colab.ssh_config_path(cfg)),
            'remote_runs_root': '/content/ai-exp/runs',
        },
    })
    colab.write_ssh_config(cfg)

    m_cfg = machines.target(cfg, 'colab-job')
    store = Store(m_cfg.data_dir / 'app.sqlite3')
    store.put('runs', 'run-1', {'id': 'run-1', 'status': 'running', 'created_at': 100.0})
    store.put('system', 'scheduler_heartbeat', {'connected': True, 'checked_at': 10**12, 'states': {'run-1': 'running'}})

    with pytest.raises(PermissionError, match='--force'):
        colab.down(cfg, 'job')

    ssh_calls = []
    real_run = subprocess.run

    def record_ssh(argv, **kw):
        if Path(argv[0]).name == 'ssh':
            ssh_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')
        return real_run(argv, **kw)

    monkeypatch.setattr(colab.subprocess, 'run', record_ssh)
    res = colab.down(cfg, 'job', force=True)
    assert res == {'session': 'job', 'machine': 'colab-job', 'stopped': True, 'removed_machine': True}
    calls = [json.loads(line) for line in log_file.read_text(encoding='utf-8').splitlines()]
    assert ['stop', '-s', 'job'] in calls
    assert any('-O' in argv and 'exit' in argv for argv in ssh_calls)
    assert 'colab-job' not in machines.profiles(cfg)


def test_timeout_maps_to_login_hint(tmp_path, monkeypatch):
    cfg = _isolated_config(tmp_path, monkeypatch)
    fake_bin, _ = _make_fake_colab(tmp_path)
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    def timeout_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=[str(fake_bin), 'sessions'], timeout=45)

    monkeypatch.setattr(colab.subprocess, 'run', timeout_run)
    res = colab.status(cfg)
    assert 'colab sessions' in res['error']
    assert '完成浏览器登录' in res['error']


def test_cli_colab_parsing_and_api_routes(tmp_path, monkeypatch):
    _setup_home_keys(tmp_path, monkeypatch)
    cfg = _isolated_config(tmp_path, monkeypatch)
    cfg.save_local_settings({'ssh_alias': 'primary', 'remote_runs_root': '/data/runs'})
    fake_bin, _ = _make_fake_colab(tmp_path, sessions_out='[s1] m-s-1 | Hardware: T4 | Shape: STANDARD | Variant: GPU\n')
    monkeypatch.setenv('AI_EXP_COLAB_BIN', str(fake_bin))

    p = cli.parser()
    up_args = p.parse_args(['colab', 'up', 's1', '--gpu', 't4', '--high-mem'])
    assert up_args.group == 'colab' and up_args.action == 'up' and up_args.gpu == 'T4' and up_args.high_mem is True
    attach_args = p.parse_args(['colab', 'attach', 's1', '--runs-root', '/content/drive/MyDrive/runs'])
    assert attach_args.action == 'attach' and attach_args.runs_root == '/content/drive/MyDrive/runs'
    down_args = p.parse_args(['colab', 'down', 's1', '--force', '--yes'])
    assert down_args.action == 'down' and down_args.force is True and down_args.yes is True

    app = create_app(cfg.data_dir)
    with TestClient(app) as client:
        client.get('/')
        r = client.get('/api/colab')
        assert r.status_code == 200
        assert r.json()['sessions'][0]['name'] == 's1'
