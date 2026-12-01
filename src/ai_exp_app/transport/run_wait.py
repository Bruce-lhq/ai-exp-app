"""Wait on a cloud stream; reconnects retain each experiment's attempt cursor."""
from contextlib import contextmanager
import json
import os
import queue
import subprocess
import tempfile
import threading
import time

from .ssh import build_agent_argv, RemoteError
from .tasks import ConnectionLost, MAX_FRAME, _close, _connection_gate, _pump, _write_request

HANDSHAKE_TIMEOUT = 45


def _cursor(previous, value, run_id):
    if not isinstance(value, dict) or value.get('run_id') != run_id:
        raise ValueError('Run wait cursor identity mismatch')
    for key in ('created_at', 'state_dir', 'project_id', 'remote_path', 'attempt_id'):
        if previous and previous.get(key) is not None and value.get(key) != previous[key]:
            raise ValueError('Run wait changed its bound identity: ' + key)
    return value


def _check_stop(stop_event):
    if stop_event is not None and stop_event.is_set():
        raise KeyboardInterrupt


def _check_budget(budget):
    if budget is not None and budget.remaining() <= 0:
        raise ConnectionLost('Shared reconnect budget exhausted')


@contextmanager
def _stream(settings, request, *, budget=None, stop_event=None):
    argv = build_agent_argv(settings['ssh_alias'], settings, [settings['remote_agent'], 'run-wait'])
    env = dict(os.environ)
    if settings.get('connection_mode') == 'local':
        env['AI_EXP_REMOTE_ROOT'] = settings['remote_state_dir']
    messages, stopped = queue.Queue(maxsize=4), threading.Event()
    with tempfile.TemporaryFile() as errors:
        _check_stop(stop_event)
        _check_budget(budget)
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=env)
        reader = threading.Thread(target=_pump, args=(process.stdout, messages, stopped), daemon=True)
        writer = threading.Thread(target=_write_request, args=(process.stdin, request, messages, stopped), daemon=True)
        reader.start()
        writer.start()
        finished = False
        try:
            yield messages, errors
            finished = True
        finally:
            # Closing a local stream never issues an experiment stop request.
            _close(process, stopped, not finished)
            reader.join(timeout=1)
            writer.join(timeout=1)


def _decode_frame(raw):
    if len(raw) > MAX_FRAME or not raw.endswith(b'\n'):
        raise ValueError('Invalid experiment wait protocol frame')
    frame = json.loads(raw)
    if not isinstance(frame, dict):
        raise ValueError('Invalid experiment wait response')
    return frame


def _check_result(run):
    success = run.get('success')
    if (type(success) is not bool or run.get('status') not in {'completed', 'failed', 'stopped', 'paused'}
            or success != (run['status'] == 'completed')
            or success and (type(run.get('exit_code')) is not int or run['exit_code'] != 0)):
        raise ValueError('Experiment wait returned an unverified outcome')


def _lost_stream(errors, connect_seconds=0):
    errors.seek(0)
    detail = errors.read()[-3000:].decode('utf-8', errors='replace').strip()
    if detail == 'Unknown command':
        raise RemoteError('RUN_WAIT_UNSUPPORTED', 'Install the updated cloud agent to use run wait')
    raise ConnectionLost(detail or 'Experiment wait channel disconnected', connect_seconds)


def _session(settings, request, state, emit, *, budget=None, token=None, stop_event=None):
    connected_at, handshake_seconds = None, 0
    started = time.monotonic()
    with _stream(settings, request, budget=budget, stop_event=stop_event) as (messages, errors):
        while True:
            _check_stop(stop_event)
            if connected_at is None:
                _check_budget(budget)
            timeout = max(0, HANDSHAKE_TIMEOUT - (time.monotonic() - started)) if connected_at is None else None
            if budget is not None and connected_at is None:
                timeout = min(timeout, budget.remaining())
            if stop_event is not None or budget is not None:
                timeout = min(timeout, .2) if timeout is not None else .2
            try:
                raw = messages.get(timeout=timeout)
            except queue.Empty as exc:
                if connected_at is not None or time.monotonic() - started < HANDSHAKE_TIMEOUT:
                    continue
                raise ConnectionLost('Timed out establishing the experiment wait channel',
                                     time.monotonic() - started) from exc
            if raw is None or isinstance(raw, Exception):
                if budget is not None:
                    budget.enter(token)
                _lost_stream(errors, handshake_seconds or time.monotonic() - started)
            frame = _decode_frame(raw)
            kind = frame.get('type')
            if kind == 'error':
                raise RemoteError(frame.get('code', 'RUN_WAIT_ERROR'), frame.get('message', 'Experiment wait failed'))
            if kind == 'heartbeat' and connected_at is not None:
                continue
            if kind not in {'accepted', 'bound', 'complete'} or (connected_at is None) != (kind == 'accepted'):
                raise ValueError('Unexpected experiment wait event: ' + str(kind))
            run = frame.get('run')
            if not isinstance(run, dict) or run.get('run_id') != request['run_id']:
                raise ValueError('Experiment response identity mismatch')
            state['cursor'] = _cursor(state.get('cursor'), frame.get('cursor'), request['run_id'])
            if kind == 'accepted':
                connected_at = time.monotonic()
                handshake_seconds = connected_at - started
                if budget is not None:
                    budget.leave(token)
            if kind == 'complete':
                _check_result(run)
            emit(frame)
            if kind == 'complete':
                return run


def _group_session(settings, active, emit, *, budget, token, stop_event):
    # Capture exactly the IDs sent in this handshake. Already completed IDs
    # are excluded on reconnect, even if their siblings are still running.
    sent = set(active)
    pending = sent.copy()
    deadline = time.monotonic() + HANDSHAKE_TIMEOUT
    with _stream(settings, {'version': 2, 'runs': list(active.values())},
                 budget=budget, stop_event=stop_event) as (messages, errors):
        while active:
            _check_stop(stop_event)
            timeout = .2
            if pending:
                remaining = min(deadline - time.monotonic(), budget.remaining())
                if remaining <= 0:
                    reason = 'Timed out establishing the experiment wait channel'
                    if budget.limit_seconds == float("inf") or not (set(active) - pending):
                        # Reopen stalled unlimited bindings, retaining the cursors of accepted siblings.
                        raise ConnectionLost(reason)
                    # A missing bind cannot cancel siblings already being watched.
                    for identity in tuple(pending):
                        emit(identity, {'type': 'error', 'code': 'RUN_WAIT_CONNECTION', 'message': reason})
                        active.pop(identity)
                    pending.clear()
                    budget.leave(token)
                else:
                    timeout = min(timeout, remaining)
            try:
                raw = messages.get(timeout=timeout)
            except queue.Empty:
                continue
            if raw is None or isinstance(raw, Exception):
                budget.enter(token)
                _lost_stream(errors)
            frame = _decode_frame(raw)
            kind, identity = frame.get('type'), frame.get('run_id')
            if kind == 'error' and identity is None:
                if frame.get('code') == 'PROTOCOL_VERSION':
                    raise RemoteError('RUN_WAIT_BATCH_UNSUPPORTED', 'Install the updated cloud agent to use shared run wait')
                raise RemoteError(frame.get('code', 'RUN_WAIT_ERROR'), frame.get('message', 'Experiment wait failed'))
            if not isinstance(identity, str) or identity not in sent:
                raise ValueError('Shared experiment response identity mismatch')
            if identity not in active:  # A late frame for a timed-out binding.
                continue
            if kind == 'heartbeat' and identity not in pending:
                continue
            try:
                if kind != 'error':
                    if kind not in {'accepted', 'bound', 'complete'} or (identity in pending) != (kind == 'accepted'):
                        raise ValueError('Unexpected experiment wait event: ' + str(kind))
                    run = frame.get('run')
                    if not isinstance(run, dict) or run.get('run_id') != identity:
                        raise ValueError('Experiment response identity mismatch')
                    cursor = _cursor(active[identity].get('cursor'), frame.get('cursor'), identity)
                    if kind == 'complete':
                        _check_result(run)
                    active[identity]['cursor'] = cursor
            except ValueError as exc:
                frame, kind = {'type': 'error', 'code': 'RUN_WAIT_PROTOCOL', 'message': str(exc)}, 'error'
            pending.discard(identity)
            if not pending:
                budget.leave(token)
            if emit(identity, frame) is False or kind in {'complete', 'error'}:
                del active[identity]


def wait_runs(settings, requests, *, on_event, reconnect_budget, stop_event):
    """One blocking channel per source, retaining independent per-run cursors."""
    if len(requests) == 1:
        request = requests[0]
        identity = request['run_id']
        terminal = {}

        def emit_single(frame):
            if frame['type'] == 'complete':
                terminal.update(frame)
            else:
                on_event(identity, frame)

        result = wait_run(settings, request, on_event=emit_single,
                          reconnect_budget=reconnect_budget, stop_event=stop_event)
        on_event(identity, {**terminal, 'type': 'complete', 'run': result})
        return
    budget, token = reconnect_budget, object()
    active = {request['run_id']: dict(request) for request in requests}
    attempts = {identity: 0 for identity in active}

    def emit(identity, frame):
        return on_event(identity, {**frame, 'connection_attempts': attempts[identity]})

    budget.enter(token)
    try:
        while active:
            try:
                _shared_gate(settings, budget, stop_event)
                for identity in tuple(active):
                    attempts[identity] += 1
                    if emit(identity, {'type': 'connecting', 'attempt': attempts[identity]}) is False:
                        del active[identity]
                if active:
                    _group_session(settings, active, emit, budget=budget, token=token, stop_event=stop_event)
            except ConnectionLost as exc:
                budget.enter(token)
                for identity in tuple(active):
                    if emit(identity, {'type': 'disconnected', 'error': str(exc)}) is False:
                        del active[identity]
                if not active:
                    return
                try:
                    _shared_gate(settings, budget, stop_event, failed=True)
                    attempt = max(attempts[i] for i in active)
                    delay = min(3 * 2 ** min(max(0, attempt - 1), 4), 30)
                    _shared_delay(delay, budget, stop_event)
                except ConnectionLost as cooling:
                    raise RemoteError('RUN_WAIT_CONNECTION', 'Shared reconnect budget exhausted: ' + str(exc)) from cooling
    finally:
        budget.leave(token)


def _shared_gate(settings, budget, stop_event, *, failed=False):
    # The task gate's zero-budget probe never sleeps or reserves a future slot.
    # Keep its cross-process cooldown, but make the local wait cancellable.
    while True:
        _check_stop(stop_event)
        _check_budget(budget)
        try:
            _connection_gate(settings, 0, failed=failed)
            return
        except ConnectionLost:
            _shared_delay(.2, budget, stop_event)


def _shared_delay(seconds, budget, stop_event):
    deadline = time.monotonic() + seconds
    while True:
        _check_stop(stop_event)
        _check_budget(budget)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        delay = min(.2, remaining, budget.remaining())
        if stop_event is not None:
            stop_event.wait(delay)
        else:
            time.sleep(delay)


def _wait_shared(settings, request, on_event, budget, stop_event):
    state = {'cursor': request.get('cursor')}
    token, attempts = object(), 0

    def emit(frame):
        if on_event:
            on_event({**frame, 'connection_attempts': attempts})

    def exhausted(detail):
        return RemoteError('RUN_WAIT_CONNECTION', 'Shared reconnect budget exhausted; use run wait '
                           + request['run_id'] + ' to continue waiting: ' + detail)

    budget.enter(token)
    try:
        while True:
            try:
                _shared_gate(settings, budget, stop_event)
                attempts += 1
                emit({'type': 'connecting', 'attempt': attempts})
                wire = dict(request)
                if state.get('cursor'):
                    wire['cursor'] = state['cursor']
                result = _session(settings, wire, state, emit, budget=budget, token=token, stop_event=stop_event)
                return {**result, 'connection_attempts': attempts}
            except ConnectionLost as exc:
                budget.enter(token)
                emit({'type': 'disconnected', 'error': str(exc)})
                if budget.remaining() <= 0:
                    raise exhausted(str(exc)) from exc
                try:
                    _shared_gate(settings, budget, stop_event, failed=True)
                    _shared_delay(min(3 * 2 ** min(attempts - 1, 4), 30), budget, stop_event)
                except ConnectionLost as cooling:
                    raise exhausted(str(cooling)) from cooling
    finally:
        budget.leave(token)


def wait_run(settings, request, *, on_event=None, reconnect_timeout=180, reconnect_budget=None, stop_event=None):
    """Only disconnections consume the retry budget; healthy training has no time limit."""
    if not request.get('run_id') or reconnect_timeout < 0:
        raise ValueError('Invalid experiment wait request')
    if reconnect_budget is not None:
        return _wait_shared(settings, request, on_event, reconnect_budget, stop_event)
    state = {'cursor': request.get('cursor')}
    attempts, retry_cost = 0, 0.0

    def emit(frame):
        if on_event:
            on_event({**frame, 'connection_attempts': attempts})

    def exhausted(detail):
        return RemoteError('RUN_WAIT_CONNECTION', 'Reconnect budget exhausted; use run wait '
                           + request['run_id'] + ' to continue waiting: ' + detail)

    while True:
        gate_started = time.monotonic()
        try:
            _connection_gate(settings, max(0, reconnect_timeout - retry_cost))
            if attempts:
                retry_cost += time.monotonic() - gate_started
            attempts += 1
            emit({'type': 'connecting', 'attempt': attempts})
            wire = dict(request)
            if state.get('cursor'):
                wire['cursor'] = state['cursor']
            result = _session(settings, wire, state, emit, stop_event=stop_event)
            return {**result, 'connection_attempts': attempts}
        except ConnectionLost as exc:
            retry_cost += exc.connect_seconds + 1
            emit({'type': 'disconnected', 'error': str(exc)})
            if retry_cost >= reconnect_timeout:
                raise exhausted(str(exc)) from exc
            try:
                _connection_gate(settings, max(0, reconnect_timeout - retry_cost), failed=True)
            except ConnectionLost as cooling:
                raise exhausted(str(cooling)) from cooling
            delay = min(3 * 2 ** min(attempts - 1, 4), 30, reconnect_timeout - retry_cost)
            time.sleep(delay)
            retry_cost += delay
            if retry_cost >= reconnect_timeout:
                raise exhausted(str(exc)) from exc
