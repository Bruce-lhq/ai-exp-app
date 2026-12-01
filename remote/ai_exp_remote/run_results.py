"""Bounded, read-only snapshots of project-owned result files."""
import hashlib
import json
import math
import os
from pathlib import Path
import stat

from .state import AgentError

MAX_JSON_BYTES = 8 * 1024 * 1024
TAIL_BYTES = 256 * 1024
TAIL_LINES = 50


def _float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('Non-finite JSON number; use --raw to inspect the source')
    return result


def _constant(value):
    raise ValueError('Invalid JSON constant ' + value + '; use --raw to inspect the source')


def _parse(text):
    return json.loads(text, parse_float=_float, parse_constant=_constant)


def _snapshot(path, tail=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {'status': 'missing', 'reason': 'file_missing'}
    except OSError as exc:
        return {'status': 'error', 'error': str(exc)}
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            return {'status': 'error', 'error': 'Result must be a regular file, not a link or device'}
        if not tail and before.st_size > MAX_JSON_BYTES:
            return {'status': 'error', 'size_bytes': before.st_size,
                    'error': 'Result exceeds the 8 MiB JSON limit; use a managed task to extract selected data'}
        offset = max(0, before.st_size - TAIL_BYTES) if tail else 0
        stream.seek(offset)
        data = stream.read(before.st_size - offset)
        if offset:
            boundary = data.find(b'\n')
            offset += boundary + 1 if boundary >= 0 else len(data)
            data = data[boundary + 1:] if boundary >= 0 else b''
        if tail:
            lines = data.splitlines(keepends=True)
            selected = b''.join(lines[-TAIL_LINES:])
            offset += len(data) - len(selected)
            data = selected
        after = os.fstat(stream.fileno())
        changed = (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
    try:
        text = data.decode('utf-8')
        encoding_errors = False
    except UnicodeDecodeError:
        text = data.decode('utf-8', errors='replace')
        encoding_errors = True
    return {'status': 'ok', 'size_bytes': before.st_size, 'returned_bytes': len(data),
            'offset_bytes': offset, 'truncated': offset > 0,
            'sha256': hashlib.sha256(data).hexdigest(), 'sha256_scope': 'returned_bytes',
            'changed_during_read': changed, 'encoding_errors': encoding_errors, 'text': text}


def _learning_progress(root):
    def document(name):
        entry = _snapshot(root / name)
        if entry['status'] != 'ok' or entry['encoding_errors'] or entry['changed_during_read']:
            return {}
        try:
            value = _parse(entry['text'])
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    progress = document('progress.json')
    if isinstance(progress.get('order'), list) and isinstance(progress.get('eval'), dict):
        return {'order': progress['order'], 'eval': progress['eval']}
    identity = document('identity.json')
    order = identity.get('order', identity.get('tasks'))
    if isinstance(order, list) and order and all(isinstance(t, str) for t in order):
        return {'order': order, 'matrix': document('learning-matrix.json')}
    return None


def read_results(payload):
    path = payload.get('path')
    if not isinstance(path, str) or not path.startswith('/') or '\0' in path:
        raise AgentError('RESULT_PATH', 'Result directory must be an absolute path without NUL')
    root = Path(path)
    task = payload.get('task')
    raw = payload.get('raw', False)
    if task is not None and (not isinstance(task, str) or not task):
        raise AgentError('RESULT_TASK', 'Task must be a nonempty exact name')
    if task is not None and raw:
        raise AgentError('RESULT_OPTIONS', '--task cannot be combined with --raw')
    files = {}
    for name in (('results.json',) if task is not None else ('results.json', 'metrics.jsonl', 'run.json')):
        entry = _snapshot(root / name, tail=name.endswith('.jsonl'))
        entry['path'] = str(root / name)
        files[name] = entry
        if entry['status'] != 'ok' or raw:
            continue
        text = entry.pop('text')
        if entry['encoding_errors']:
            entry.update(status='error', error='Invalid UTF-8; --raw displays replacement characters')
            continue
        try:
            if name.endswith('.jsonl'):
                values, errors = [], []
                for index, line in enumerate(text.splitlines()):
                    if not line.strip(): continue
                    try: values.append(_parse(line))
                    except ValueError: errors.append(index + 1)
                entry.update(data=values, invalid_lines=errors)
            else:
                entry['data'] = _parse(text)
        except ValueError as exc:
            entry.update(status='error', error='Invalid JSON: ' + str(exc))
    if task is not None:
        entry = files['results.json']
        data = entry.get('data')
        tasks = data.get('tasks') if isinstance(data, dict) else None
        entry.update(requested_task=task, available_tasks=list(tasks) if isinstance(tasks, dict) else [])
        if entry['status'] == 'ok':
            if not isinstance(tasks, dict) or task not in tasks:
                entry.pop('data', None)
                entry.update(status='missing', reason='task_missing')
            else:
                entry['data'] = {'tasks': {task: tasks[task]}}
                entry['selection'] = 'tasks.' + task
    response = {'path': str(root), 'files': files}
    if task is None and not raw and files['results.json']['status'] == 'missing':
        learning = _learning_progress(root)
        if learning is not None:
            response['learning'] = learning
    return response
