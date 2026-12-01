import contextlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid

class AgentError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.details = code, details


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.state-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def emit(state, kind, run=None, payload=None):
    state['seq'] += 1
    event = dict(seq=state['seq'], event_id=str(uuid.uuid4()), kind=kind,
                 run_id=run.get('run_id') if run else None,
                 attempt_id=run.get('attempt_id') if run else None,
                 at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), payload=payload or {})
    state['events'].append(event)
    return event


def _trim_state(state):
    """幂等缓存与事件流只增不减，会把文档拖肥；超出上限的部分直接丢弃。"""
    requests = state.get('requests')
    if isinstance(requests, dict) and len(requests) > 200:
        for key in list(requests)[:-200]:
            requests.pop(key)
    events = state.get('events')
    if isinstance(events, list) and len(events) > 500:
        state['events'] = events[-500:]


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def transaction(self, write=None):
        """write=False 标记只读事务：跳过全量比对与写回。

        state.json 曾达 41MB（368 个 run），每次事务的无条件双 dumps 加全量写
        让锁持有时间拉长到十几秒，三方轮询源排队后 status 全线超时
        （实测 2026-10-31，.local/conn-test-20261031/report.md）。
        write=None 保持旧语义（比对后决定写回），write=True 跳过比对直接写。
        """
        import fcntl  # The remote state store runs on Linux; pure helpers remain importable elsewhere.
        with (self.root / 'state.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.root / 'state.json'
            if path.exists():
                try:
                    state = json.loads(path.read_text())
                    assert all(k in state for k in ('runs','queue','requests','events','revision','seq','paused'))
                except (ValueError, AssertionError) as exc:
                    raise AgentError('STATE_CORRUPT', '远端状态损坏，已停止调度') from exc
            elif (self.root / 'initialized').exists():
                raise AgentError('STATE_MISSING', '远端状态丢失，已停止调度')
            else:
                state = dict(runs={}, queue=[], requests={}, events=[], revision=0, seq=0, paused=False)
            before = None if write is False else json.dumps(state, sort_keys=True)
            _trim_state(state)
            yield state
            if write is False:
                return
            _trim_state(state)
            if write is True or not path.exists() or json.dumps(state, sort_keys=True) != before:
                state['revision'] += 1
                atomic_json(path, state)
                (self.root / 'initialized').touch()
