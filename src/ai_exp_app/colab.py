"""Experimental Google Colab runtime lifecycle, SSH config, and API router."""
from pathlib import Path
import os
import re
import shlex
import shutil
import subprocess
import time

from fastapi import APIRouter, Body, HTTPException
from fastapi.concurrency import run_in_threadpool

from . import fleet, machines, remote_install
from .transport.ssh import ssh_prefix

SESSION_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
SUPPORTED_GPUS = ('T4', 'L4', 'G4', 'H100', 'A100')
_SESSION_LINE_RE = re.compile(
    r'^\s*\[([^\]]+)\]\s+(\S+)\s+\|\s+Hardware:\s+([^|]+?)\s+\|\s+Shape:\s+([^|]+?)\s+\|\s+Variant:\s+(\S+?)(?:\s+\|\s+Status:\s+.+)?\s*$'
)
_LOGIN_HINT = '请先在终端运行 `colab sessions` 完成浏览器登录'


def colab_binary() -> str:
    """Resolve the absolute path to the official `colab` CLI."""
    env_bin = os.environ.get('AI_EXP_COLAB_BIN', '').strip()
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if candidate.is_file():
            return str(candidate)
        raise ValueError('未找到 Colab CLI：uv tool install google-colab-cli')
    found = shutil.which('colab')
    if found:
        return found
    local_bin = Path.home() / '.local' / 'bin' / 'colab'
    if local_bin.is_file():
        return str(local_bin)
    raise ValueError('未找到 Colab CLI：uv tool install google-colab-cli')


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    binary = colab_binary()
    try:
        return subprocess.run(
            [binary, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors='replace',
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'Colab CLI 超时（{timeout}s）：{_LOGIN_HINT}') from exc


def parse_sessions(text: str) -> list[dict]:
    """Parse `colab sessions` line output into structured dicts."""
    items = []
    for line in (text or '').splitlines():
        match = _SESSION_LINE_RE.match(line)
        if not match:
            continue
        raw_name, endpoint, hardware, shape, variant = match.groups()
        items.append({
            'name': None if raw_name.strip() == '?' else raw_name.strip(),
            'endpoint': endpoint.strip(),
            'hardware': hardware.strip(),
            'shape': shape.strip(),
            'variant': variant.strip(),
        })
    return items


def validate_session_name(session: str) -> str:
    value = (session or '').strip()
    if not SESSION_RE.fullmatch(value):
        raise ValueError('Colab 会话名须为 1–40 位小写字母、数字或短横线，且以字母或数字开头')
    return value


def normalize_gpu(gpu: str | None) -> str | None:
    if gpu is None:
        return None
    cleaned = str(gpu).strip().upper()
    if not cleaned or cleaned in {'CPU', 'NONE'}:
        return None
    if cleaned not in SUPPORTED_GPUS:
        raise ValueError(f'不支持的 Colab GPU：{gpu}；可选：{", ".join(SUPPORTED_GPUS)}')
    return cleaned


def colab_dir(config) -> Path:
    return machines.fleet_root(config) / 'colab'


def ssh_config_path(config) -> Path:
    return colab_dir(config) / 'ssh_config'


def _select_ssh_identity() -> tuple[Path, Path]:
    ssh_dir = Path.home() / '.ssh'
    for stem in ('id_ed25519', 'id_ecdsa'):
        priv = ssh_dir / stem
        pub = ssh_dir / f'{stem}.pub'
        if priv.is_file() and pub.is_file():
            return priv, pub
    raise ValueError('未找到 Ed25519 或 ECDSA SSH 密钥（~/.ssh/id_ed25519 或 id_ecdsa）；Colab 不接受 RSA 密钥，请先运行 `ssh-keygen -t ed25519`')


def write_ssh_config(config) -> Path:
    """Regenerate the workbench-managed Colab SSH config atomically with mode 0600."""
    target = ssh_config_path(config)
    _, raw = machines._read_raw_machines(config)
    entries = []
    for machine_name, row in sorted(raw.items()):
        if not isinstance(row, dict):
            continue
        meta = row.get('colab')
        if not isinstance(meta, dict) or not isinstance(meta.get('session'), str) or not meta['session'].strip():
            continue
        entries.append((machine_name, meta['session'].strip()))

    lines = ['# Managed by AI Experiment (experimental Google Colab integration). Do not edit manually.']
    if entries:
        binary = colab_binary()
        priv_key, pub_key = _select_ssh_identity()
        for machine_name, sess in entries:
            proxy_cmd = ' '.join(
                shlex.quote(part) for part in (binary, 'ssh', '--proxy-mode', '-s', sess, '-i', str(pub_key))
            )
            lines.extend([
                '',
                f'Host {machine_name}',
                '  HostName colab-runtime',
                '  User root',
                f'  ProxyCommand {proxy_cmd}',
                f'  IdentityFile {priv_key}',
                '  IdentitiesOnly yes',
                '  BatchMode yes',
                '  StrictHostKeyChecking no',
                '  UserKnownHostsFile /dev/null',
                '  LogLevel ERROR',
                '  ControlMaster auto',
                '  ControlPath /tmp/aiexp-colab-%C',
                '  ControlPersist 600',
                '  ServerAliveInterval 15',
                '  ServerAliveCountMax 4',
            ])
    content = '\n'.join(lines) + '\n'
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(content, encoding='utf-8')
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(target)
    return target


def _registered_colab_machines(config, alive_sessions: set[str] | None = None) -> list[dict]:
    _, raw = machines._read_raw_machines(config)
    items = []
    for machine_name, row in raw.items():
        if not isinstance(row, dict):
            continue
        meta = row.get('colab')
        if not isinstance(meta, dict):
            continue
        sess = str(meta.get('session') or '')
        items.append({
            'machine': machine_name,
            'session': sess,
            'accelerator': str(meta.get('accelerator') or 'CPU'),
            'high_mem': bool(meta.get('high_mem', False)),
            'origin': str(meta.get('origin') or 'created'),
            'created_at': meta.get('created_at'),
            'alive': bool(alive_sessions is not None and sess in alive_sessions),
        })
    return items


def status(config) -> dict:
    """Inspect active Colab sessions, account usage, and registered Colab machines."""
    try:
        binary = colab_binary()
    except ValueError as exc:
        return {
            'binary': None,
            'sessions': [],
            'usage': '',
            'machines': _registered_colab_machines(config),
            'error': str(exc),
        }

    sessions: list[dict] = []
    error: str | None = None
    try:
        res = _run(['sessions'], timeout=45)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()[-500:] or f'colab sessions 返回退出码 {res.returncode}'
            error = f'{detail}（如未授权，{_LOGIN_HINT}）'
        else:
            sessions = parse_sessions(res.stdout)
    except (RuntimeError, ValueError, OSError) as exc:
        error = str(exc)

    usage = ''
    if error is None:
        try:
            usage_res = _run(['usage'], timeout=30)
            if usage_res.returncode == 0:
                usage = usage_res.stdout.strip()
        except (RuntimeError, ValueError, OSError):
            pass

    alive_names = {s['name'] for s in sessions if s.get('name')} if error is None else None
    result = {
        'binary': binary,
        'sessions': sessions,
        'usage': usage,
        'machines': _registered_colab_machines(config, alive_names),
    }
    if error:
        result['error'] = error
    return result


def up(
    config,
    session: str,
    *,
    gpu: str | None = None,
    high_mem: bool = False,
    runs_root: str | None = None,
    attach: bool = False,
    keep_on_failure: bool = False,
) -> dict:
    """Create (or attach to) a Colab runtime and register it as a workbench machine."""
    sess = validate_session_name(session)
    normalized_gpu = normalize_gpu(gpu)
    runs_dir = (runs_root or '/content/ai-exp/runs').strip()
    if not runs_dir.startswith('/') or runs_dir == '/' or '\n' in runs_dir:
        raise ValueError('runs_root 必须为远端绝对目录，且不能为 /')
    runs_dir = runs_dir.rstrip('/')
    machine_name = f'colab-{sess}'

    _, raw = machines._read_raw_machines(config)
    if machine_name in raw:
        raise ValueError(f'机器 {machine_name} 已存在')

    colab_binary()
    _select_ssh_identity()

    sess_res = _run(['sessions'], timeout=45)
    if sess_res.returncode != 0:
        detail = (sess_res.stderr or sess_res.stdout).strip()[-500:] or f'colab sessions 失败（exit {sess_res.returncode}）'
        raise RuntimeError(f'{detail}（{_LOGIN_HINT}）')
    server_sessions = {s['name']: s for s in parse_sessions(sess_res.stdout) if s.get('name')}

    if attach:
        matched = server_sessions.get(sess)
        if not matched:
            raise ValueError(f'Colab 上未找到名为 {sess} 的活跃会话')
        accelerator = matched['hardware'] or 'CPU'
        normalized_shape = matched['shape'].upper().replace('-', '_').replace(' ', '_')
        effective_high_mem = normalized_shape in {'HIGH_RAM', 'HIGHMEM', 'HIGH_MEM'}
        origin = 'attached'
    else:
        if sess in server_sessions:
            raise ValueError(f'Colab 上已存在会话 {sess}；如需接入已有运行时请使用 attach')
        cmd = ['new', '-s', sess]
        if normalized_gpu:
            cmd.extend(['--gpu', normalized_gpu])
        if high_mem:
            cmd.append('--high-mem')
        create_res = _run(cmd, timeout=300)
        if create_res.returncode != 0:
            detail = (create_res.stderr or create_res.stdout).strip()[-500:] or '创建 Colab 会话失败'
            raise RuntimeError(detail)
        accelerator = normalized_gpu or 'CPU'
        effective_high_mem = bool(high_mem)
        origin = 'created'

    cfg_path = str(ssh_config_path(config))
    tasks_dir = '/content/ai-exp/tasks'
    machine_registered = False
    try:
        machines.save_machine(config, machine_name, {
            'create_only': True,
            'label': f'Colab · {accelerator}',
            'note': '临时运行时：释放后远端文件全部丢失',
            'colab': {
                'session': sess,
                'accelerator': accelerator,
                'high_mem': effective_high_mem,
                'created_at': time.time(),
                'origin': origin,
            },
            'local_settings': {
                'connection_mode': 'ssh',
                'ssh_alias': machine_name,
                'ssh_config_file': cfg_path,
                'remote_runs_root': runs_dir,
                'remote_tasks_root': tasks_dir,
                'remote_projects_root': '/content',
                'remote_import_root': runs_dir + '/',
                'remote_python': 'python3',
            },
        })
        machine_registered = True
        write_ssh_config(config)

        machine_cfg = machines.target(config, machine_name)
        probe_cmd = (
            'command -v python3 && (nvidia-smi -L || true) && mkdir -p '
            + shlex.quote(runs_dir) + ' ' + shlex.quote(tasks_dir)
        )
        try:
            probe_res = subprocess.run(
                ssh_prefix(machine_cfg.local_settings, 20) + [probe_cmd],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors='replace',
                timeout=90,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('Colab SSH 探测超时（90s）') from exc
        if probe_res.returncode != 0:
            detail = (probe_res.stderr or probe_res.stdout).strip()[-500:] or f'SSH 探测失败（exit {probe_res.returncode}）'
            raise RuntimeError(detail)

        lines = [line.strip() for line in probe_res.stdout.splitlines() if line.strip()]
        if not lines or not lines[0].startswith('/'):
            raise RuntimeError('Colab SSH 探测未返回有效的 python3 绝对路径')
        python_path = lines[0]
        gpus = [line for line in lines[1:] if line.startswith('GPU ')]

        machine_cfg.save_local_settings({'remote_python': python_path})
        remote_install.install_agent(machines.target(config, machine_name))
        return {
            'machine': machine_name,
            'session': sess,
            'accelerator': accelerator,
            'high_mem': effective_high_mem,
            'python': python_path,
            'gpus': gpus,
            'ssh_config': cfg_path,
            'origin': origin,
        }
    except Exception as exc:
        if keep_on_failure:
            raise RuntimeError(f'{exc}（按 --keep-on-failure 保留运行时与机器配置）') from exc
        rollback_notes = []
        if not attach:
            try:
                stop_res = _run(['stop', '-s', sess], timeout=120)
                if stop_res.returncode == 0:
                    rollback_notes.append('已停止 Colab 运行时')
                else:
                    rollback_notes.append('停止 Colab 运行时失败')
            except Exception:
                rollback_notes.append('停止 Colab 运行时失败')
        if machine_registered:
            try:
                machines.remove_machine(config, machine_name)
                rollback_notes.append('已注销机器配置')
            except Exception:
                rollback_notes.append('注销机器配置失败')
        try:
            write_ssh_config(config)
        except Exception:
            pass
        note = '，'.join(rollback_notes) or '已尝试清理'
        raise RuntimeError(f'{exc}（已回滚：{note}）') from exc


def down(config, session: str, *, keep_machine: bool = False, force: bool = False) -> dict:
    """Stop a Colab runtime and optionally unregister its workbench machine."""
    sess = validate_session_name(session)
    machine_name = f'colab-{sess}'
    machine_cfg = machines.target(config, machine_name)
    _, raw = machines._read_raw_machines(config)
    meta = raw.get(machine_name) or {}

    summary = fleet.local_summary(machine_cfg, meta, machine_name=machine_name)
    active_runs = summary.get('active_runs') or []
    queued_count = int(summary.get('queued_count') or 0)
    if (active_runs or queued_count) and not force:
        raise PermissionError(
            f'仍有 {len(active_runs)} 个运行中 / {queued_count} 个排队实验，释放将丢失远端文件；确认丢弃请加 --force'
        )

    stop_res = _run(['stop', '-s', sess], timeout=120)
    if stop_res.returncode != 0:
        detail = (stop_res.stderr or stop_res.stdout).strip()[-500:] or '停止 Colab 会话失败'
        raise RuntimeError(detail)

    try:
        subprocess.run(
            ssh_prefix(machine_cfg.local_settings, 5) + ['-O', 'exit'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception:
        pass

    if not keep_machine:
        machines.remove_machine(config, machine_name)
    write_ssh_config(config)
    return {
        'session': sess,
        'machine': machine_name,
        'stopped': True,
        'removed_machine': not keep_machine,
    }


def router(config) -> APIRouter:
    routes = APIRouter()

    @routes.get('/api/colab')
    async def read_colab_status():
        return await run_in_threadpool(status, config)

    @routes.post('/api/colab/sessions')
    async def create_or_attach_session(body: dict):
        if not isinstance(body, dict):
            raise HTTPException(400, '请求体必须为 JSON 对象')
        session = body.get('session')
        if not isinstance(session, str) or not session.strip():
            raise HTTPException(400, '缺少 session 参数')
        try:
            return await run_in_threadpool(
                up,
                config,
                session,
                gpu=body.get('gpu'),
                high_mem=bool(body.get('high_mem', False)),
                runs_root=body.get('runs_root'),
                attach=bool(body.get('attach', False)),
                keep_on_failure=bool(body.get('keep_on_failure', False)),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc

    @routes.post('/api/colab/sessions/{session}/stop')
    async def stop_session(session: str, body: dict = Body(default={})):
        body = body if isinstance(body, dict) else {}
        try:
            return await run_in_threadpool(
                down,
                config,
                session,
                keep_machine=bool(body.get('keep_machine', False)),
                force=bool(body.get('force', False)),
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from exc

    return routes
