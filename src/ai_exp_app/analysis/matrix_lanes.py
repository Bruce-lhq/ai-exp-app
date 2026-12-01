"""Track sequential trials in a managed run from project-declared start markers."""
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import monotonic
from urllib.parse import quote

from ..client import APIError, Client
from ..platform_runtime import service_status

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='matrix-log')
_lock = Lock()
_reads = {}


def positions(rows, log):
    """Use the last complete, identifiable line separately in each lane."""
    by_marker = {r['marker']: r for r in rows}
    latest = {}
    for line in log.splitlines(keepends=True):
        if not line.endswith(('\r', '\n')):
            continue
        line = line.strip()
        matches = [marker for marker in by_marker if line == marker or line.startswith(marker + ' ')]
        if matches:
            row = by_marker[max(matches, key=len)]
            latest[row['lane']] = row['position']
    slots = {}
    for marker, row in by_marker.items():
        current = latest.get(row['lane'])
        if current is not None:
            slots[marker] = ('current' if row['position'] == current else
                             'waiting' if row['position'] > current else 'past')
    return slots


def _read(profile, identity):
    try:
        service = service_status(profile)
        if service:
            client = Client(service['url'], timeout=8)
            log = client.get('/api/runs/' + quote(identity, safe='') + '/log?tail=true&limit=65536')
            content = log['text']
            if log.get('offset', 0) > 0:
                content = content.partition('\n')[2]
            return content
    except (APIError, OSError, RuntimeError, ValueError, KeyError):
        pass
    return ''


def live_slots(profile, run_id, run, rows):
    settings = profile.local_settings
    workspace = (profile.data_dir, *(settings[k] for k in ('ssh_alias','remote_root','remote_state_dir','connection_mode')))
    key = (workspace, run_id, run.get('attempt_id'))
    with _lock:
        now = monotonic()
        for old, (started, read) in list(_reads.items()):
            if read.done() and now - started > 60:
                del _reads[old]
        if key in _reads:
            started, read = _reads[key]
            if read.done() and now - started >= 15:
                del _reads[key]
        if key not in _reads:
            if len(_reads) >= 32 or any(k[0]==workspace and not f.done() for k,(_,f) in _reads.items()):
                return {}
            _reads[key] = (now, _pool.submit(_read, profile, run_id))
        _, read = _reads[key]
    # The Matrix always returns local data while a source's log is in flight.
    return positions(rows, read.result()) if read.done() else {}
