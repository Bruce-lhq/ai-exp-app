"""One blocking SSH session per task wait; retries reconnect, never poll status."""
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time

from ai_exp_app.locking import FileLock
from .ssh import build_agent_argv, RemoteError
from .task_results import Results, atomic_json, digest

MAX_FRAME = 46 * 1024 * 1024  # Large manifests; individual data blocks remain limited to 1 MiB.
HANDSHAKE_TIMEOUT = 45


class ConnectionLost(Exception):
    def __init__(self, message, connect_seconds=0):
        super().__init__(message)
        self.connect_seconds = connect_seconds


def _cooldown_file(settings):
    directory = settings.get('_task_state_dir')
    if not directory:
        return None
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    return root / ('connection-' + digest(settings['ssh_alias'])[:16] + '.json')


def _connection_gate(settings, budget, failed=False):
    """Share retry cooling across task CLI processes without a resident service."""
    path = _cooldown_file(settings)
    if path is None or settings.get('connection_mode') == 'local':
        return
    deadline = time.monotonic() + max(0, budget)
    while True:
        delay = 0.05
        try:
            with FileLock(path.with_suffix('.lock')):
                state = json.loads(path.read_text()) if path.exists() else {}
                now = time.time()
                if failed:
                    delay = min(max(float(state.get('delay', 0)) * 2, 3), 30)
                    atomic_json(path, {'delay': delay, 'next': max(now + delay, state.get('next', 0))})
                    return
                delay = max(0, min(float(state.get('next', 0)) - now, 30))
                if delay == 0:
                    atomic_json(path, {'delay': state.get('delay', 0), 'next': now + 2})
                    return
        except BlockingIOError:
            pass
        if time.monotonic() + delay > deadline:
            raise ConnectionLost('Connection cooldown exceeds the reconnect budget')
        time.sleep(delay)


def _send(stream, value):
    stream.write((json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n').encode())
    stream.flush()


def _pump(stream, messages, stopped):
    try:
        while not stopped.is_set():
            line = stream.readline(MAX_FRAME + 1)
            item = line if line else None
            while not stopped.is_set():
                try:
                    messages.put(item, timeout=0.2)
                    break
                except queue.Full:
                    continue
            if not line or len(line) > MAX_FRAME:
                return
    except (OSError, ValueError) as exc:
        if not stopped.is_set():
            messages.put(exc)


def _write_request(stream, request, messages, stopped):
    try:
        _send(stream, request)
    except (OSError, ValueError) as exc:
        while not stopped.is_set():
            try:
                messages.put(exc, timeout=0.2)
                break
            except queue.Full:
                continue


def _close(process, stopped, abort):
    stopped.set()
    if abort and process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    try:
        if process.stdin:
            process.stdin.close()
    except OSError:
        pass
    if process.stdout:
        process.stdout.close()


def _session(settings, request, results, emit, state):
    # The CLI freezes this deployment in the receipt before submitting.
    # Later shell environment changes must not redirect wait/cancel elsewhere.
    agent = settings['remote_agent']
    argv = build_agent_argv(settings['ssh_alias'], settings, [agent, 'task'])
    env = dict(os.environ)
    if settings.get('connection_mode') == 'local':
        env['AI_EXP_REMOTE_ROOT'] = settings['remote_state_dir']
    messages, stopped = queue.Queue(maxsize=4), threading.Event()
    connected_at, handshake_seconds = None, 0
    started = time.monotonic()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=errors, env=env)
        reader = threading.Thread(target=_pump, args=(process.stdout, messages, stopped), daemon=True)
        writer = threading.Thread(target=_write_request,
                                  args=(process.stdin, request, messages, stopped), daemon=True)
        reader.start()
        writer.start()
        completed = False
        try:
            stage = 'start'
            while True:
                try:
                    raw = messages.get(timeout=HANDSHAKE_TIMEOUT if connected_at is None else None)
                except queue.Empty as exc:
                    errors.seek(0)
                    detail = errors.read()[-3000:].decode('utf-8', errors='replace').strip()
                    message = 'Timed out establishing the task result channel'
                    raise ConnectionLost(message + (': ' + detail if detail else ''),
                                         time.monotonic() - started) from exc
                if raw is None or isinstance(raw, Exception):
                    errors.seek(0)
                    detail = errors.read()[-3000:].decode('utf-8', errors='replace').strip()
                    if detail == 'Unknown command':
                        raise RemoteError('TASK_UNSUPPORTED', 'The deployed cloud agent does not support tasks; install the updated agent')
                    raise ConnectionLost(detail or 'Task result channel disconnected',
                                         handshake_seconds or time.monotonic() - started)
                if len(raw) > MAX_FRAME:
                    raise ValueError('Task protocol frame is too large')
                if not raw.endswith(b'\n'):
                    raise ConnectionLost('Task result channel disconnected mid-frame',
                                         handshake_seconds or time.monotonic() - started)
                try:
                    frame = json.loads(raw)
                except (ValueError, UnicodeError) as exc:
                    raise ValueError('Invalid task protocol response') from exc
                if not isinstance(frame, dict):
                    raise ValueError('Invalid task protocol response')
                kind = frame.get('type')
                if kind == 'error':
                    raise RemoteError(frame.get('code', 'TASK_ERROR'), frame.get('message', 'Task failed'))
                task = frame.get('task')
                if task is not None:
                    if not isinstance(task, dict) or task.get('task_id') != request['task_id']:
                        raise ValueError('Task response identity mismatch')
                    if state.get('digest') and task.get('digest') != state['digest']:
                        raise ValueError('Task response input checksum mismatch')
                    state['task'] = task
                if kind == 'accepted' and stage == 'start':
                    if task is None:
                        raise ValueError('Missing accepted task identity')
                    connected_at = time.monotonic()
                    handshake_seconds = connected_at - started
                    state['accepted'] = True
                    emit(frame)
                    if request.get('background'):
                        completed = True
                        return task
                    stage = 'accepted'
                elif kind == 'manifest' and stage == 'accepted':
                    if results is None or task is None:
                        raise ValueError('Unexpected task result manifest')
                    results.manifest(frame)
                    emit(frame)
                    stage = 'data'
                elif kind == 'data' and stage == 'data':
                    results.data(frame)
                elif kind == 'end' and stage == 'data':
                    results.verify(frame.get('manifest_digest'))
                    emit({'type': 'verified', 'task': state['task'],
                          'files': list(results.files.values()),
                          'manifest_digest': frame['manifest_digest']})
                    _send(process.stdin, {'type': 'ack', 'manifest_digest': frame['manifest_digest']})
                    stage = 'acknowledged'
                elif kind == 'complete' and stage in {'start', 'accepted', 'acknowledged'}:
                    if task is None:
                        raise ValueError('Missing completed task identity')
                    checksum = frame.get('manifest_digest') or (task or {}).get('manifest_digest')
                    if results is None or not results.already_verified(checksum, frame.get('files')):
                        raise ValueError('Remote results were cleaned; no matching verified local result exists')
                    if stage != 'acknowledged':
                        emit({'type': 'verified', 'task': task, 'files': list(results.files.values()),
                              'manifest_digest': checksum})
                    emit(frame)
                    completed = True
                    return task
                elif kind == 'cancelled' and request['action'] == 'cancel' and stage == 'start':
                    if task is None:
                        raise ValueError('Missing cancelled task identity')
                    emit(frame)
                    completed = True
                    return task
                else:
                    raise ValueError('Unexpected task protocol event: ' + str(kind))
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ConnectionLost('Task result channel disconnected',
                                 handshake_seconds or time.monotonic() - started) from exc
        finally:
            _close(process, stopped, not completed)
            reader.join(timeout=1)
            writer.join(timeout=1)


def execute_task(settings, request, output_dir, *, on_event=None, reconnect_timeout=180):
    """Block until delivery, or return after durable acceptance in background mode.

    A bounded retry budget covers reconnect costs, not healthy remote execution.
    Local output and callback errors are terminal and never acknowledge cleanup.
    """
    if reconnect_timeout < 0:
        raise ValueError('Reconnect timeout must not be negative')
    if request.get('action') not in {'run', 'wait', 'cancel'} or not request.get('task_id'):
        raise ValueError('Invalid task request')
    if output_dir is None and not request.get('background') and request['action'] != 'cancel':
        raise ValueError('Foreground tasks require a local output directory')
    results = Results(output_dir, request['task_id']) if output_dir is not None and not request.get('background') else None
    try:
        return _execute(settings, request, results, on_event, reconnect_timeout)
    finally:
        if results is not None:
            results.close()


def _execute(settings, request, results, on_event, reconnect_timeout):
    state = {'accepted': False, 'task': {},
             'digest': digest(request['spec']) if request.get('spec') is not None else request.get('expected_digest')}
    attempts, retry_cost = 0, 0.0

    def emit(frame):
        if on_event:
            on_event({**frame, 'connection_attempts': attempts})

    while True:
        gate_started = time.monotonic()
        try:
            _connection_gate(settings, max(0, reconnect_timeout - retry_cost))
            if attempts:
                retry_cost += time.monotonic() - gate_started
            attempts += 1
            emit({'type': 'connecting', 'task_id': request['task_id'], 'attempt': attempts})
            wire = dict(request)
            if state.get('digest'):
                wire['expected_digest'] = state['digest']
            if state['accepted'] and wire['action'] == 'run':
                wire.pop('spec', None)
                wire['action'] = 'wait'
            wire['resume'] = results.resume() if results is not None else {}
            task = _session(settings, wire, results, emit, state)
            return {**task, 'connection_attempts': attempts,
                    **({'output': str(results.root)} if results is not None else {})}
        except ConnectionLost as exc:
            retry_cost += exc.connect_seconds + 1
            emit({'type': 'disconnected', 'task_id': request['task_id'], 'error': str(exc)})
            if retry_cost >= reconnect_timeout:
                raise RemoteError('TASK_CONNECTION', 'Task connection interrupted; retain task ID '
                                  + request['task_id'] + ' and reconnect with task wait: ' + str(exc)) from exc
            try:
                _connection_gate(settings, max(0, reconnect_timeout - retry_cost), failed=True)
            except ConnectionLost as cooling:
                raise RemoteError('TASK_CONNECTION', 'Reconnect budget exhausted; resume task ' + request['task_id']) from cooling
            delay = min(3 * 2 ** min(attempts - 1, 4), 30, reconnect_timeout - retry_cost)
            time.sleep(delay)
            retry_cost += delay
            if retry_cost >= reconnect_timeout:
                raise RemoteError('TASK_CONNECTION', 'Reconnect budget exhausted; resume task ' + request['task_id']) from exc
