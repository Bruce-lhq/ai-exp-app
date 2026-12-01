"""One sequential request/reply stream inside a workbench batch."""
import json
import os
import queue
import subprocess
import tempfile
import threading
import time

from . import ssh
from .tasks import MAX_FRAME, _close, _pump


class RPCStream:
    def __init__(self, alias):
        self.alias = alias
        self.process = None
        self.failure = None
        self.local = False
        self.messages = queue.Queue(maxsize=2)
        self.stopped = threading.Event()

    def _open(self, timeout_s):
        settings = ssh.local_settings()
        self.local = settings.get('connection_mode', 'ssh') == 'local'
        if not self.local and not ssh._gate_enter(timeout_s):
            raise ssh.RemoteError('SSH_TIMEOUT', '连接退避中：未打开批量提交会话，请保留原请求 ID')
        agent = os.environ.get('AI_EXP_REMOTE_AGENT', settings['remote_agent'])
        argv = ssh.build_agent_argv(self.alias, settings, [agent, 'rpc-stream'])
        env = {**os.environ, 'AI_EXP_REMOTE_ROOT': settings['remote_state_dir']} if self.local else None
        self.errors = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=self.errors, env=env)
        except BaseException:
            self.errors.close()
            raise
        self.reader = threading.Thread(target=_pump, args=(self.process.stdout, self.messages, self.stopped),
                                       daemon=True)
        self.reader.start()

    def _send(self, frame):
        try:
            self.process.stdin.write(frame)
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            try:
                self.messages.put_nowait(exc)
            except queue.Full:
                pass

    def _disconnected(self):
        end = self.errors.seek(0, os.SEEK_END)
        self.errors.seek(max(0, end - 3000))
        detail = self.errors.read().decode('utf-8', errors='replace').strip()
        if detail == 'Unknown command':
            return ssh.RemoteError('RPC_STREAM_UNSUPPORTED', '部署的远端代理不支持批量 RPC 会话；请更新代理')
        if 'mux_client_request_session: session request failed: Session open refused by peer' in detail:
            return ssh.RemoteError('SSH_SESSION_REFUSED', 'SSH 复用主连接拒绝打开新会话；请保留原请求 ID', detail)
        return ssh.RemoteError('RPC_STREAM_CONNECTION', '批量提交会话断开；请用原请求 ID 核对提交结果', detail)

    def call(self, alias, request, timeout_s):
        if alias != self.alias:
            raise ValueError('A batch RPC stream cannot change remote host')
        if self.failure is not None:
            raise self.failure
        first = self.process is None
        if request.get('operation') in {'status', 'metric_series', 'read_log'}:
            timeout_s = min(timeout_s, 12)
        deadline = time.monotonic() + timeout_s
        try:
            if first:
                self._open(timeout_s)
            wire = request if self.local else {**request, 'accept_encoding': 'gzip'}
            frame = (json.dumps(wire, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
            if len(frame) > MAX_FRAME:
                raise ValueError('RPC stream request exceeds frame limit')
            if deadline <= time.monotonic():
                raise ssh.RemoteError('RPC_STREAM_TIMEOUT', '批量提交会话超时；请用原请求 ID 核对提交结果')
            self.writer = threading.Thread(target=self._send, args=(frame,), daemon=True)
            self.writer.start()
            try:
                raw = self.messages.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise ssh.RemoteError('RPC_STREAM_TIMEOUT', '批量提交会话超时；请用原请求 ID 核对提交结果') from exc
            if raw is None or isinstance(raw, Exception):
                raise self._disconnected()
            if len(raw) > MAX_FRAME or not raw.endswith(b'\n'):
                raise ssh.RemoteError('PROTOCOL_ERROR', '远端返回无效协议')
        except (OSError, ssh.RemoteError) as exc:
            self.failure = exc
            if not self.local and self.process is not None:
                ssh._gate_report(False)
            raise
        except BaseException as exc:
            # An interruption may leave the writer blocked on an undrained pipe.
            self.failure = exc
            raise
        try:
            return ssh.decode_response(raw, request)
        except ssh.RemoteError as exc:
            if exc.code == 'PROTOCOL_ERROR':
                self.failure = exc
                if not first and not self.local:
                    ssh._gate_report(False)
            raise
        finally:
            if first and not self.local:
                ssh._gate_report(self.failure is None)

    def close(self):
        if self.process is None:
            return
        try:
            if self.failure is None:
                try:
                    self.process.stdin.close()
                except OSError:
                    pass
            _close(self.process, self.stopped, abort=self.failure is not None)
            self.reader.join(timeout=1)
            if hasattr(self, 'writer'):
                self.writer.join(timeout=1)
        finally:
            self.errors.close()
