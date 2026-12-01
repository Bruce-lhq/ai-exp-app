"""Read bounded legacy result summaries from registered run directories."""
import hashlib
import json
import os
from pathlib import Path
import stat

from .state import AgentError, Store

LIMIT = 256 * 1024
ALLOWED = {'results.json', 'trials.json', *(f'gpu-{i}.json' for i in range(16))}


def snapshot(directory, name, known, digest=None):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return {'status': 'missing'}
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT:
            raise ValueError('Expected a regular result file up to 256 KiB')
        stamp = f'{info.st_ino}:{info.st_mtime_ns}:{info.st_size}'
        if stamp == known:
            return {'status': 'unchanged', 'stamp': stamp}
        value = stream.read(LIMIT + 1)
        end = os.fstat(fd)
        if len(value) != info.st_size or (end.st_size, end.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
            raise ValueError('Result file changed during read')
        if digest is not None and hashlib.sha256(value).hexdigest() != digest:
            raise ValueError('Frozen trial plan differs from its snapshot manifest')
        return {'status': 'ok', 'stamp': stamp, 'data': json.loads(value.decode('utf8'))}


def read_batch(payload, state_root):
    files = payload.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= 16:
        raise AgentError('MATRIX_FILES', 'Expected 1–16 registered result files')
    for item in files:
        if not isinstance(item, dict) or item.get('name') not in ALLOWED or not isinstance(item.get('run_id'), str):
            raise AgentError('MATRIX_FILES', 'Invalid run ID or result filename')
    # Bind the entire request to one scheduler revision. Release the scheduler lock before disk reads.
    with Store(state_root).transaction(write=False) as state:
        targets = []
        for item in files:
            run = state['runs'].get(item['run_id']) or {}
            path = run.get('remote_path')
            if (not path or not Path(path).is_absolute() or path != item.get('path') or
                    run.get('project_id') != item.get('project_id') or run.get('attempt_id') != item.get('attempt_id')):
                targets.append(None)
            elif item['name']=='trials.json':
                frozen = run.get('snapshot') or {}
                digest = (frozen.get('manifest') or {}).get('trials.json')
                targets.append((frozen['path'],digest) if digest and frozen.get('path') and
                               Path(frozen['path']).is_absolute() else None)
            else:
                targets.append((path,None))
    items = []
    for item, target in zip(files, targets):
        try:
            if target is None:
                raise ValueError('Run directory, project or attempt disagrees with scheduler registration')
            path,digest = target
            directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                result = snapshot(directory, item['name'], item.get('known'), digest)
            finally:
                os.close(directory)
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            result = {'status':'error', 'error':str(exc)[:240]}
        items.append({'run_id':item['run_id'], 'name':item['name'], **result})
    return {'items':items}
