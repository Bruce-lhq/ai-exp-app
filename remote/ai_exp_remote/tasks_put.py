"""Explicit persistent deployment files, separate from disposable task inputs."""
import base64
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import tempfile

from .state import AgentError


def destination(value):
    if (not isinstance(value, str) or not value.startswith('/') or value.endswith('/')
            or '\0' in value or '\\' in value or '..' in value.split('/')):
        raise AgentError('TASK_PUT_PATH', 'Put destinations must be absolute file paths without .. or a trailing slash')
    path = '/' + PurePosixPath(value).as_posix().lstrip('/')
    if path == '/':
        raise AgentError('TASK_PUT_PATH', 'Put destination must name a file')
    return path


def decode_puts(values, remaining):
    if not isinstance(values, list) or len(values) > 10000:
        raise AgentError('TASK_INPUT', 'Put entries must be an array of at most 10000 files')
    result, paths = [], set()
    for value in values:
        if not isinstance(value, dict):
            raise AgentError('TASK_INPUT', 'Put file entries must be objects')
        path = destination(value.get('path'))
        if path in paths:
            raise AgentError('TASK_PUT_PATH', 'Duplicate put destination: ' + path)
        mode = value.get('mode', 0o644)
        if type(mode) is not int or not 0 <= mode <= 0o7777:
            raise AgentError('TASK_INPUT', 'Put file mode must be permission bits')
        try:
            data = base64.b64decode(value.get('data', ''), validate=True)
        except (ValueError, TypeError) as exc:
            raise AgentError('TASK_INPUT', 'Invalid put file encoding') from exc
        remaining -= len(data)
        if remaining < 0:
            raise AgentError('TASK_INPUT', 'Task input bundle including put files exceeds 32 MiB')
        checksum = hashlib.sha256(data).hexdigest()
        if checksum != value.get('sha256'):
            raise AgentError('TASK_HASH', 'Put file checksum mismatch: ' + path)
        paths.add(path)
        result.append({'path': path, 'data': data, 'sha256': checksum, 'mode': mode & 0o777})
    for path in paths:
        if any(parent.as_posix() in paths for parent in PurePosixPath(path).parents):
            raise AgentError('TASK_PUT_PATH', 'Put destinations conflict with a parent file')
    return result


def check_target(path):
    """Do not replace directories, devices or links, including ancestor links."""
    for candidate in (path, *path.parents):
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise AgentError('TASK_PUT_PATH', 'Cannot inspect put destination: ' + str(candidate)) from exc
        if stat.S_ISLNK(mode):
            raise AgentError('TASK_PUT_PATH', 'Put destinations must not traverse symbolic links: ' + str(candidate))
        if not (stat.S_ISREG(mode) if candidate == path else stat.S_ISDIR(mode)):
            raise AgentError('TASK_PUT_PATH', 'Put destination must be a regular file under directories: ' + str(candidate))


def validate_targets(values, work, record_root):
    for item in values:
        path = Path(item['path'])
        if any(path == reserved or reserved in path.parents for reserved in (work, record_root)):
            raise AgentError('TASK_PUT_PATH', 'Put destination overlaps a managed task directory: ' + str(path))
        check_target(path)


def put_file(item):
    path = Path(item['path'])
    check_target(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_target(path)
    mode = stat.S_IMODE(path.stat().st_mode) & 0o777 if path.exists() else item['mode']
    fd, temporary = tempfile.mkstemp(prefix='.ai-exp-put-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(item['data'])
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        check_target(path)
        os.replace(temporary, path)
        parent = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        return mode
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
