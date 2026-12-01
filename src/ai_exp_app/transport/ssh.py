"""JSON-over-stdin SSH transport; user values never enter shell commands."""
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import gzip
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import threading
import time
import zlib

from ai_exp_app.config import local_settings

DEFAULT_AGENT = '.local/share/ai-exp-app/agent.pyz'
_batch_rpc = ContextVar('batch_rpc', default=None)

class RemoteError(RuntimeError):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


# 登录退避闸门：网关在持续 ~40 次登录/分钟时会把新登录锁到握手阶段拒绝约 2 分钟，
# 不退避的客户端会在每次解锁后立即再次触发（实测 2026-10-31，
# .local/conn-test-20261031/report.md）。失败后全局放慢重试节奏（3s 倍增至 30s 上限），
# 成功即复位；所有轮询源共享同一槽位队列，风暴无法并发成型。
_gate_lock = threading.Lock()
_gate_next_slot = 0.0
_gate_delay = 0.0
_GATE_DELAY_START = 3.0
_GATE_DELAY_CAP = 30.0


def _gate_enter(budget_s):
    """预留一个全局连接尝试槽位；等待超过 budget_s 则返回 False（本次不尝试）。"""
    global _gate_next_slot
    deadline = time.monotonic() + max(budget_s, 0)
    while True:
        with _gate_lock:
            now = time.monotonic()
            if now >= _gate_next_slot:
                _gate_next_slot = now + _gate_delay
                return True
            wait = _gate_next_slot - now
        if now + wait >= deadline:
            return False
        time.sleep(wait)


def _gate_report(ok):
    global _gate_next_slot, _gate_delay
    with _gate_lock:
        if ok:
            _gate_next_slot = 0.0
            _gate_delay = 0.0
        else:
            _gate_delay = min(max(_gate_delay * 2, _GATE_DELAY_START), _GATE_DELAY_CAP)
            # 失败不仅抬高延迟，还要把下一个槽位推出去，否则紧随其后的
            # 尝试（attempt=2 或并发轮询源）会在旧槽位上立即通过。
            _gate_next_slot = max(_gate_next_slot, time.monotonic() + _gate_delay)


def _gate_reset():
    global _gate_next_slot, _gate_delay
    with _gate_lock:
        _gate_next_slot = 0.0
        _gate_delay = 0.0


def _validate_ssh_alias(alias):
    if not alias or alias.startswith('-') or any(c.isspace() for c in alias):
        raise ValueError('invalid SSH alias')


def _ssh_executable():
    wrapper = Path.home() / '.local/bin/ssh'
    return str(wrapper) if wrapper.is_file() and sys.platform != 'win32' else 'ssh'


def ssh_prefix(settings, connect_timeout=12):
    """Build the OpenSSH invocation prefix for a machine's local settings."""
    alias = settings['ssh_alias']
    _validate_ssh_alias(alias)
    cfg = str(settings.get('ssh_config_file') or '').strip()
    if cfg and ('\n' in cfg or not Path(cfg).is_absolute()):
        raise ValueError('ssh_config_file 必须为本机绝对路径且不能包含换行')
    argv = [_ssh_executable(), alias]
    if cfg:
        argv.extend(['-F', cfg])
    argv.extend(['-o', f'ConnectTimeout={int(connect_timeout)}'])
    return argv


def build_ssh_argv(ssh_path, alias, agent_path, python='python3', config_file=None):
    _validate_ssh_alias(alias)
    # Keep the user's ~/.ssh/config connection reuse.  In particular, the
    # gpu alias uses ControlMaster auto + ControlPersist, so a terminal login
    # is reused by the workbench instead of opening a fresh password session.
    # Keepalive stays in ~/.ssh/config (gpu: 15s x3 = 45s deadline).  Overriding
    # it to 5s x2 here killed the master on ~10s stalls, and every dead master
    # starts a reconnect race that trips the gateway login rate limit
    # (measured 2026-10-31, see .local/conn-test-20261031/report.md).
    cfg = str(config_file or '').strip()
    if cfg and ('\n' in cfg or not Path(cfg).is_absolute()):
        raise ValueError('ssh_config_file 必须为本机绝对路径且不能包含换行')
    argv = [ssh_path, alias]
    if cfg:
        argv.extend(['-F', cfg])
    argv.extend(['-o', 'ConnectTimeout=12',
                 shlex.quote(python) + ' ' + shlex.quote(agent_path) + ' rpc'])
    return argv


def build_agent_argv(alias, settings, python_args=None):
    """Reuse the deployed agent and scheduler, locally or over SSH."""
    agent = os.environ.get('AI_EXP_REMOTE_AGENT', settings['remote_agent'])
    python = settings['remote_python']
    if settings.get('connection_mode', 'ssh') not in {'ssh', 'local'}:
        raise ValueError('连接方式必须为 ssh 或 local')
    if settings.get('connection_mode', 'ssh') == 'local':
        if alias != settings['ssh_alias']:
            raise ValueError('本机代理模式只能访问配置中的主机别名')
        if any(not Path(settings.get(key, '')).is_absolute()
               for key in ('remote_agent', 'remote_python', 'remote_state_dir')):
            raise ValueError('本机代理、Python 和既有状态目录必须为绝对路径')
        return [python, *(python_args if python_args is not None else [agent, 'rpc'])]
    argv = build_ssh_argv(_ssh_executable(), alias, agent, python=python,
                          config_file=settings.get('ssh_config_file'))
    if python_args is not None:
        argv[-1] = shlex.join([python, *python_args])
    return argv


@contextmanager
def rpc_stream(alias):
    """Route only this synchronous batch's RPCs through one SSH session."""
    from .rpc_stream import RPCStream

    if _batch_rpc.get() is not None:
        raise ValueError('Nested batch RPC streams are not supported')
    stream = RPCStream(alias)
    token = _batch_rpc.set(stream)
    try:
        yield
    finally:
        _batch_rpc.reset(token)
        stream.close()


def call_remote(alias, request, timeout_s=20):
    stream = _batch_rpc.get()
    if stream is not None:
        return stream.call(alias, request, timeout_s)
    settings = local_settings()
    argv = build_agent_argv(alias, settings)
    local = settings.get('connection_mode', 'ssh') == 'local'
    wire_request = request if local else {**request, 'accept_encoding': 'gzip'}
    foreground_read = request.get('operation') in {'status', 'metric_series', 'read_log'}
    if foreground_read:
        # Finish before the browser's 20s deadline so callers can return cached
        # curves. Polling already retries reads; do not leave an 80s SSH backlog.
        timeout_s = min(timeout_s, 12)
    deadline = time.monotonic() + timeout_s if foreground_read else None
    attempts = 1 if foreground_read else 2
    environment = {'env': dict(os.environ, AI_EXP_REMOTE_ROOT=settings['remote_state_dir'])} if local else {}
    last_error = None
    for attempt in range(attempts):
        remaining = max(0, deadline - time.monotonic()) if deadline is not None else timeout_s
        if not local and not _gate_enter(remaining):
            raise RemoteError('SSH_TIMEOUT', '连接退避中：等待重试槽位将超出本次时间预算，请稍后重试')
        # Backoff and the process share the foreground read's deadline.
        remaining = deadline - time.monotonic() if deadline is not None else timeout_s
        if remaining <= 0:
            raise RemoteError('LOCAL_TIMEOUT' if local else 'SSH_TIMEOUT', '远端读取超时，已有缓存仍保留，请重试')
        try:
            response = subprocess.run(argv, input=json.dumps(wire_request, allow_nan=False, ensure_ascii=False),
                                      text=True, encoding='utf-8', capture_output=True, timeout=remaining, **environment)
        except subprocess.TimeoutExpired as exc:
            if not local:
                _gate_report(False)
            message = ('远端读取超时，已有缓存仍保留，请重试' if foreground_read else
                       '连接超时；提交结果可能未知，请使用原请求 ID 查询')
            last_error = RemoteError('LOCAL_TIMEOUT' if local else 'SSH_TIMEOUT', message)
            if attempt + 1 < attempts:
                time.sleep(0.6)
                continue
            raise last_error from exc
        if not local:
            _gate_report(response.returncode == 0)
        if response.returncode == 0:
            break
        stderr = response.stderr[-3000:]
        if not local and 'mux_client_request_session: session request failed: Session open refused by peer' in stderr:
            raise RemoteError('SSH_SESSION_REFUSED',
                              'SSH 复用主连接拒绝打开新会话；请检查本地等待是否占满通道，'
                              '不要并行重试。恢复后用原请求 ID 核对提交结果。', stderr)
        last_error = RemoteError('LOCAL_AGENT' if local else 'SSH_CONNECTION',
                                 '本机代理执行失败' if local else '远端连接失败', stderr)
        if attempt + 1 < attempts:
            time.sleep(0.6)
            continue
        raise last_error
    return decode_response(response.stdout, request)


def decode_response(raw, request):
    try:
        data = json.loads(raw)
        if data['version'] != 1 or data['request_id'] != request['request_id']:
            raise ValueError('mismatched response')
        if data.get('result_encoding') == 'gzip+base64':
            data['result'] = json.loads(gzip.decompress(base64.b64decode(data['result'], validate=True)))
        elif data.get('result_encoding'):
            raise ValueError('unsupported response encoding')
    except (ValueError, KeyError, TypeError, OSError, EOFError, zlib.error) as exc:
        raise RemoteError('PROTOCOL_ERROR', '远端返回无效协议') from exc
    if not data['ok']:
        error = data['error']
        raise RemoteError(error['code'], error['message'], error.get('details'))
    return data['result']
