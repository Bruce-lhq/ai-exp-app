"""Wait for managed experiments on the cloud, without local status polling."""
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from .config import settings
from .state import AgentError, Store

ACTIVE = {'queued', 'starting', 'running', 'stopping'}
TERMINAL = {'completed', 'failed', 'stopped', 'paused'}
HEARTBEAT_SECONDS = 15
IDENTITY_FIELDS = ('run_id', 'created_at', 'project_id', 'remote_path')


def identity(run):
    return {key: run.get(key) for key in IDENTITY_FIELDS}


def observed_run(state, run_id):
    run = state['runs'].get(run_id)
    if not run:
        raise AgentError('RUN_NOT_FOUND', 'Managed experiment does not exist: ' + run_id)
    if run.get('external') or run_id.startswith('external-'):
        raise AgentError('RUN_WAIT_EXTERNAL', 'External experiments have no verified platform exit result')
    if run.get('run_id', run.get('id')) != run_id:
        raise AgentError('RUN_WAIT_IDENTITY', 'Experiment identity does not match its record')
    return {**run, 'run_id': run_id}, state['seq'], state['events']


def read_run(store, run_id):
    with store.transaction(write=False) as state:
        return observed_run(state, run_id)


def scheduler_alive(root):
    """Probe the existing scheduler lock; never start or schedule anything here."""
    import fcntl
    try:
        with (root / 'daemon.lock').open('r') as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(stream, fcntl.LOCK_UN)
    except FileNotFoundError:
        pass
    return False


def attempts(run):
    return {item['attempt_id']: item for item in run.get('attempts', []) if item.get('attempt_id')}


def new_cursor(root, run, sequence, events):
    stamp = run.get('created_at')
    if type(stamp) not in (int, float) or not math.isfinite(stamp):
        raise AgentError('RUN_WAIT_IDENTITY', 'Experiment has no stable creation timestamp')
    history = attempts(run)
    accepted = next((event.get('seq') for event in reversed(events)
                     if event.get('run_id') == run['run_id'] and event.get('kind') == 'accepted'), None)
    selected = None if run['status'] == 'queued' else run.get('attempt_id')
    previous = history.get(selected)
    started = any(event.get('kind') == 'started' and event.get('attempt_id') == selected
                  and event.get('run_id') == run['run_id'] and event.get('seq', 0) > accepted
                  for event in events) if accepted is not None else None
    resumed = any(event.get('kind') in TERMINAL and event.get('attempt_id') == selected
                  and event.get('run_id') == run['run_id'] and event.get('seq', 0) < accepted
                  for event in events) if accepted is not None else False
    if run['status'] in TERMINAL and previous and previous.get('status') in TERMINAL and (
            previous['status'] != run['status'] or run['status'] == 'stopped' and resumed and started is False):
        selected = None  # A resumed queue was cancelled before a new attempt started.
    known = list(history)
    if run.get('attempt_id') and run['attempt_id'] not in known:
        known.append(run['attempt_id'])
    return {'version': 1, 'state_dir': str(root), **identity(run), 'attempt_id': selected,
            'baseline_attempts': known, 'accepted_seq': accepted, 'observed_seq': sequence}


def validate_cursor(cursor, root, run):
    if (not isinstance(cursor, dict) or cursor.get('version') != 1
            or cursor.get('state_dir') != str(root)
            or any(cursor.get(key) != run.get(key) for key in IDENTITY_FIELDS)
            or type(cursor.get('observed_seq')) is not int or cursor['observed_seq'] < 0
            or not isinstance(cursor.get('baseline_attempts'), list)
            or any(not isinstance(value, str) for value in cursor['baseline_attempts'])
            or cursor.get('attempt_id') is not None and not isinstance(cursor['attempt_id'], str)):
        raise AgentError('RUN_WAIT_IDENTITY', 'Experiment source or identity changed; refusing to follow a replacement')


def summarize(run, selected=None, *, no_attempt=False):
    value = selected if selected is not None else run
    status = value.get('status')
    if status not in ACTIVE | TERMINAL:
        raise AgentError('RUN_WAIT_STATE', 'Unknown experiment status: ' + str(status))
    launch_failed = status == 'failed' and str(value.get('error', '')).startswith('launch_failed:')
    ended = value.get('exit') if status in TERMINAL and not no_attempt and not launch_failed else None
    code = ended.get('exit_code') if isinstance(ended, dict) else None
    if type(code) is not int:
        code = None
    if status == 'completed' and code != 0:
        raise AgentError('RUN_WAIT_UNVERIFIED', 'Completed experiment has no verified successful exit result')
    error = (ended or {}).get('error') if isinstance(ended, dict) else None
    if status == 'failed':
        error = error or value.get('error') or ('Process exit evidence is missing' if code is None else None)
    return {**{key: run.get(key) for key in ('run_id', 'project_id', 'display_name', 'remote_path', 'created_at')},
            'status': status, 'attempt_id': None if no_attempt else value.get('attempt_id'),
            'exit_code': code, 'success': status == 'completed' and code == 0,
            'error': error, 'ended_at': value.get('ended_at') if status in TERMINAL else None}


def observe(run, events, cursor):
    """Bind a queued wait once, then return only that attempt's outcome."""
    known = attempts(run)
    bound = False
    chosen = cursor['attempt_id']
    if chosen is None:
        fresh = [key for key in known if key not in cursor['baseline_attempts']]
        current = run.get('attempt_id')
        if current and current not in cursor['baseline_attempts'] and current not in fresh:
            fresh.append(current)
        subsequent = [event for event in events if event.get('run_id') == run['run_id']
                      and event.get('seq', 0) > cursor['observed_seq']]
        replacement = next((event for event in subsequent if event.get('kind') == 'accepted'), None)
        started = next((event for event in subsequent if event.get('kind') == 'started'
                        and fresh and event.get('attempt_id') == fresh[0]), None)
        if replacement and (not started or started['seq'] > replacement['seq']):
            raise AgentError('RUN_WAIT_CHANGED', 'Queued experiment was submitted again before its original attempt started')
        if fresh:
            chosen = cursor['attempt_id'] = fresh[0]
            bound = True
        elif run['status'] in TERMINAL:
            return summarize(run, no_attempt=True), bound
        elif run['status'] != 'queued':
            raise AgentError('RUN_WAIT_STATE', 'Active experiment has no new attempt identity')
        else:
            return summarize(run, no_attempt=True), bound
    previous = known.get(chosen)
    if previous and previous.get('status') in TERMINAL:
        return summarize(run, previous), bound
    if run.get('attempt_id') == chosen and run['status'] != 'queued':
        return summarize(run), bound
    raise AgentError('RUN_WAIT_CHANGED', 'Bound experiment attempt has no retained outcome; refusing to follow a later attempt')


def request_run_id(request):
    run_id = request.get('run_id') if isinstance(request, dict) else None
    if not isinstance(run_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise AgentError('RUN_ID', 'Invalid experiment ID')
    return run_id


class Observation:
    def __init__(self, root, request):
        if not isinstance(request, dict) or request.get('version') != 1:
            raise AgentError('PROTOCOL_VERSION', 'Unsupported run wait request')
        self.run_id = request_run_id(request)
        if self.run_id.startswith('external-'):
            raise AgentError('RUN_WAIT_EXTERNAL', 'External experiments have no verified platform exit result')
        self.expected = request.get('expected', {})
        if not isinstance(self.expected, dict) or set(self.expected) - {'project_id', 'remote_path', 'created_at', 'state_dir'}:
            raise AgentError('RUN_WAIT_IDENTITY', 'Invalid expected experiment identity')
        if self.expected.get('state_dir') is not None and self.expected['state_dir'] != str(root):
            raise AgentError('RUN_WAIT_IDENTITY', 'Cloud experiment state directory does not match the saved source')
        self.cursor, self.result = request.get('cursor'), None

    def frame(self, kind):
        return {'type': kind, 'run': self.result, 'cursor': dict(self.cursor)}

    def update(self, root, run, sequence, events, emit):
        if any(run.get(key) != value for key, value in self.expected.items() if value is not None and key != 'state_dir'):
            raise AgentError('RUN_WAIT_IDENTITY', 'Experiment does not match the expected project, path or creation time')
        if self.cursor is None:
            self.cursor = new_cursor(root, run, sequence, events)
        cursor = self.cursor
        validate_cursor(cursor, root, run)
        if sequence < cursor['observed_seq']:
            raise AgentError('RUN_WAIT_IDENTITY', 'Cloud experiment state moved backwards while waiting')
        if cursor['attempt_id'] is None and sequence > cursor['observed_seq'] and (
                not events or events[0].get('seq', 0) > cursor['observed_seq'] + 1):
            raise AgentError('RUN_WAIT_CHANGED', 'Queued attempt identity cannot be verified because its events were pruned')
        announced = self.result is not None
        self.result, bound = observe(run, events, cursor)
        if not announced:
            emit(self.frame('accepted'))
        elif bound:
            emit(self.frame('bound'))
        if self.result['status'] in TERMINAL:
            emit(self.frame('complete'))
            return True
        return False


def error_frame(exc):
    return {'type': 'error', 'code': getattr(exc, 'code', 'RUN_WAIT_ERROR'), 'message': str(exc)}


def watch(root, observations, emit, *, multiplex=False):
    if not observations:
        return
    state_file = root / 'state.json'
    if not state_file.is_file():
        raise AgentError('RUN_NOT_FOUND', 'Cloud experiment state does not exist')
    store = Store(root)
    fingerprint, unavailable_since = None, None
    last_heartbeat = time.monotonic()
    pending = {item.run_id: item for item in observations}
    while pending:
        try:
            stamp = state_file.stat()
        except FileNotFoundError as exc:
            raise AgentError('RUN_WAIT_IDENTITY', 'Cloud experiment state disappeared while waiting') from exc
        current = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size)
        if current != fingerprint:
            fingerprint = current
            # Read once per state change and release the scheduler lock before writing a frame.
            if multiplex:
                with store.transaction(write=False) as state:
                    snapshot = state
            for run_id, item in list(pending.items()):
                try:
                    run = observed_run(snapshot, run_id) if multiplex else read_run(store, run_id)
                    if item.update(root, *run, lambda frame: emit(run_id, frame)):
                        del pending[run_id]
                except AgentError as exc:
                    if not multiplex:
                        raise
                    emit(run_id, error_frame(exc))
                    del pending[run_id]
            if not pending:
                return
        now = time.monotonic()
        if scheduler_alive(root):
            unavailable_since = None
        elif unavailable_since is None:
            unavailable_since = now
        elif now - unavailable_since >= 3:
            raise AgentError('RUN_WAIT_UNAVAILABLE', 'Cloud scheduler is not running; experiment outcome is not yet known')
        if now - last_heartbeat >= HEARTBEAT_SECONDS:
            for run_id, item in pending.items():
                emit(run_id, item.frame('heartbeat'))
            last_heartbeat = now
        time.sleep(1)


def wait_run(root, request, emit):
    root = Path(root).expanduser().resolve()
    item = Observation(root, request)
    watch(root, [item], lambda _, frame: emit(frame))
    return item.result


def wait_many(root, request, emit):
    rows = request.get('runs')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise AgentError('RUN_WAIT_REQUEST', 'The batch must contain 1–100 experiment requests')
    ids = [request_run_id(row) for row in rows]
    if len(ids) != len(set(ids)):
        raise AgentError('RUN_WAIT_REQUEST', 'Duplicated experiment ID in the batch')
    root = Path(root).expanduser().resolve()

    def routed(run_id, frame):
        emit({**frame, 'run_id': run_id})

    observations = []
    for run_id, row in zip(ids, rows):
        try:
            observations.append(Observation(root, row))
        except AgentError as exc:
            routed(run_id, error_frame(exc))
    watch(root, observations, routed, multiplex=True)


def main():
    def emit(value):
        sys.stdout.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n')
        sys.stdout.flush()

    try:
        raw = sys.stdin.readline(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024 or not raw.endswith('\n'):
            raise AgentError('RUN_WAIT_REQUEST', 'Run wait request is missing or too large')
        request = json.loads(raw)
        root = os.environ.get('AI_EXP_REMOTE_ROOT') or settings()['remote_state_dir']
        if isinstance(request, dict) and request.get('version') == 2:
            wait_many(root, request, emit)
        else:
            wait_run(root, request, emit)
    except (BrokenPipeError, ConnectionResetError):
        return
    except Exception as exc:
        emit(error_frame(exc))
