"""Bounded task bundles and verified result streams, restricted to task-owned paths."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat

from .state import AgentError
from .tasks_project import validate_project
from .tasks_put import decode_puts
from .environment import validate_environment

UPLOAD_LIMIT = 32 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
LINE_LIMIT = 46 * 1024 * 1024


def canonical_digest(value):
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def relative_name(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value or '\0' in value:
        raise AgentError('TASK_PATH', 'Task paths must be nonempty relative POSIX paths')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {'', '.', '..'} for part in value.split('/')):
        raise AgentError('TASK_PATH', 'Task paths must not escape the task directory')
    return value


def decode_spec(spec):
    if not isinstance(spec, dict):
        raise AgentError('TASK_INPUT', 'Task spec must be an object')
    if set(spec) - {'script', 'files', 'args', 'interpreter', 'keep_remote', 'remote_dir', 'put', 'project', 'environment'}:
        raise AgentError('TASK_INPUT', 'Unknown task spec field')
    validate_project(spec.get('project'))
    validate_environment(spec.get('environment', {}), task=True)
    script = relative_name(spec.get('script'))
    args = spec.get('args', [])
    if not isinstance(args, list) or any(not isinstance(a, str) or '\0' in a for a in args):
        raise AgentError('TASK_INPUT', 'Task arguments must be a string array')
    interpreter = spec.get('interpreter')
    if interpreter is not None and (not isinstance(interpreter, str) or not interpreter or '\0' in interpreter):
        raise AgentError('TASK_INPUT', 'Interpreter must be an executable name or path')
    if interpreter is None and Path(script).suffix not in {'.py', '.sh'}:
        raise AgentError('TASK_INPUT', 'Specify an interpreter for this program type')
    keep = spec.get('keep_remote', False)
    if not isinstance(keep, bool):
        raise AgentError('TASK_INPUT', 'keep_remote must be boolean')
    directory = spec.get('remote_dir')
    if directory is not None:
        if not keep:
            raise AgentError('TASK_DIRECTORY', 'Only --keep-remote permits --remote-dir')
        if not isinstance(directory, str) or not directory.startswith('/') or '\0' in directory:
            raise AgentError('TASK_DIRECTORY', 'Remote directory must be absolute')
    files = spec.get('files')
    if not isinstance(files, list) or not files or len(files) > 10000:
        raise AgentError('TASK_INPUT', 'Provide between 1 and 10000 input files')
    decoded, total = {}, 0
    for item in files:
        if not isinstance(item, dict):
            raise AgentError('TASK_INPUT', 'Input file entries must be objects')
        name = relative_name(item.get('name'))
        if name.split('/')[0] in {'outputs', 'task.log', '.task-owner.json'} or name in decoded:
            raise AgentError('TASK_PATH', 'Duplicate or reserved task input path')
        try:
            data = base64.b64decode(item.get('data', ''), validate=True)
        except (ValueError, TypeError) as exc:
            raise AgentError('TASK_INPUT', 'Invalid input file encoding') from exc
        total += len(data)
        if total > UPLOAD_LIMIT:
            raise AgentError('TASK_INPUT', 'Task input bundle exceeds 32 MiB')
        if hashlib.sha256(data).hexdigest() != item.get('sha256'):
            raise AgentError('TASK_HASH', 'Input checksum mismatch: ' + name)
        decoded[name] = data
    if script not in decoded:
        raise AgentError('TASK_INPUT', 'Program is missing from the uploaded files')
    for name in decoded:
        if any(parent.as_posix() in decoded for parent in PurePosixPath(name).parents if parent != PurePosixPath('.')):
            raise AgentError('TASK_PATH', 'Input files conflict with an input directory')
    puts = decode_puts(spec.get('put', []), UPLOAD_LIMIT - total)
    if len(files) + len(puts) > 10000:
        raise AgentError('TASK_INPUT', 'Task inputs and put entries exceed 10000 files')
    return decoded, puts


def file_path(work, name):
    name = relative_name(name)
    path = Path(work)
    for part in PurePosixPath(name).parts:
        path /= part
        if path.is_symlink():
            raise AgentError('TASK_PATH', 'Symbolic links are not task artifacts: ' + name)
    if not path.is_file():
        raise AgentError('TASK_FILE', 'Task artifact is not a regular file: ' + name)
    return path


def file_hash(path, length=None):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while length is None or length:
            block = stream.read(CHUNK_SIZE if length is None else min(CHUNK_SIZE, length))
            if not block:
                if length:
                    raise AgentError('TASK_FILE_CHANGED', 'Result file changed while reading')
                break
            digest.update(block)
            if length is not None:
                length -= len(block)
    return digest.hexdigest()


def manifest(work, log_only=False):
    work = Path(work)
    names = ['task.log']
    if not log_only:
        outputs = work / 'outputs'
        if outputs.is_symlink() or not outputs.is_dir():
            raise AgentError('TASK_PATH', 'Task outputs must be a directory, not a symlink')
        for folder, directories, files in os.walk(outputs, followlinks=False):
            for name in directories + files:
                path = Path(folder) / name
                if path.is_symlink():
                    raise AgentError('TASK_PATH', 'Symbolic links are not task outputs')
                if not stat.S_ISDIR(path.stat().st_mode) and not stat.S_ISREG(path.stat().st_mode):
                    raise AgentError('TASK_PATH', 'Special files are not task outputs')
            names.extend((Path(folder) / name).relative_to(work).as_posix() for name in files)
            if len(names) > 10000:
                raise AgentError('TASK_OUTPUT_LIMIT', 'Task has more than 10000 result files')
    result = []
    for name in sorted(names):
        path = file_path(work, name)
        before = path.stat()
        digest = file_hash(path)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
            raise AgentError('TASK_FILE_CHANGED', 'Task output changed while creating its manifest')
        result.append({'name': name, 'size': before.st_size, 'sha256': digest})
    return result


def stream_files(work, files, resume, send):
    if not isinstance(resume, dict):
        raise AgentError('TASK_INPUT', 'resume must be an object')
    for item in files:
        path = file_path(work, item['name'])
        if path.stat().st_size != item['size'] or file_hash(path) != item['sha256']:
            raise AgentError('TASK_FILE_CHANGED', 'Task output no longer matches the frozen result')
        previous = resume.get(item['name'], {})
        offset = previous.get('offset', 0) if isinstance(previous, dict) else 0
        if type(offset) is not int or not 0 <= offset <= item['size']:
            offset = 0
        if offset and file_hash(path, offset) != previous.get('sha256'):
            offset = 0
        with path.open('rb') as stream:
            stream.seek(offset)
            while offset < item['size']:
                block = stream.read(min(CHUNK_SIZE, item['size'] - offset))
                if not block:
                    raise AgentError('TASK_FILE_CHANGED', 'Task output ended before its declared length')
                send({'type': 'data', 'name': item['name'], 'offset': offset,
                      'data': base64.b64encode(block).decode('ascii')})
                offset += len(block)
