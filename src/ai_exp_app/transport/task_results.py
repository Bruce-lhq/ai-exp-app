"""Verified, resumable task output files. Nothing is acknowledged before fsync."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

from ai_exp_app.locking import FileLock


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def safe_name(name):
    if (not isinstance(name, str) or not name or '\\' in name or ':' in name or '\0' in name
            or name.startswith('/') or any(p in {'', '.', '..'} for p in name.split('/'))
            or not (name == 'task.log' or name.startswith('outputs/'))):
        raise ValueError('Unsafe task result path: ' + str(name))
    return PurePosixPath(name)


def safe_path(root, name=''):
    path = root / name
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError('Task output must not use symbolic links: ' + str(candidate))
    return path


def atomic_json(path, value):
    temporary = safe_path(path.parent, path.name + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def sync_directory(path):
    if os.name != 'nt':
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Results:
    def __init__(self, directory, task_id):
        requested = Path(directory).expanduser()
        if requested.is_symlink():
            raise ValueError('Task output must not be a symbolic link')
        self.root = requested.resolve()
        safe_path(self.root).mkdir(parents=True, exist_ok=True)
        self.marker = safe_path(self.root, '.ai-exp-task-transfer.json')
        self.lock = FileLock(safe_path(self.root, '.ai-exp-task-output.lock'))
        try:
            self.lock.__enter__()
        except BlockingIOError as exc:
            raise ValueError('Task output directory is already in use') from exc
        try:
            self.document = json.loads(self.marker.read_text()) if self.marker.exists() else {'task_id': task_id}
            if self.document.get('task_id') != task_id:
                raise ValueError('Output directory belongs to a different task')
            self.files = self._files(self.document.get('files', []))
            self.started = set()
            if not self.marker.exists():
                atomic_json(self.marker, self.document)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.lock.__exit__(None, None, None)

    @staticmethod
    def _files(files):
        if not isinstance(files, list) or len(files) > 10000:
            raise ValueError('Invalid task result manifest')
        result = {}
        for item in files:
            if not isinstance(item, dict):
                raise ValueError('Invalid task result manifest entry')
            name = item.get('name')
            safe_name(name)
            if (name in result or type(item.get('size')) is not int or item['size'] < 0
                    or not isinstance(item.get('sha256'), str)
                    or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
                raise ValueError('Invalid task result manifest entry: ' + name)
            result[name] = item
        names = set(result)
        if any(str(parent) in names for name in names for parent in PurePosixPath(name).parents):
            raise ValueError('Conflicting task result paths')
        return result

    def part(self, name):
        safe_name(name)
        return safe_path(self.root, '.ai-exp-task-parts/' + name)

    def resume(self):
        resume = {}
        for name, item in self.files.items():
            final = safe_path(self.root, name)
            partial = self.part(name)
            path = final if self.matches(final, item) else partial
            if path.is_file() and path.stat().st_size <= item['size']:
                resume[name] = {'offset': path.stat().st_size, 'sha256': file_hash(path)}
        return resume

    @staticmethod
    def matches(path, item):
        return path.is_file() and path.stat().st_size == item['size'] and file_hash(path) == item['sha256']

    def manifest(self, frame):
        files = self._files(frame.get('files'))
        expected = digest(frame['files'])
        if frame.get('manifest_digest') != expected:
            raise ValueError('Task result manifest checksum mismatch')
        if self.document.get('manifest_digest') not in {None, expected}:
            raise ValueError('Task result manifest changed after execution')
        for name, item in files.items():
            target = safe_path(self.root, name)
            if target.exists() and name not in self.files and not self.matches(target, item):
                raise ValueError('Refusing to overwrite an existing output: ' + str(target))
            if target.exists() and not target.is_file():
                raise ValueError('Task output is not a regular file: ' + str(target))
        self.files = files
        self.started.clear()
        self.document.update(files=frame['files'], manifest_digest=expected, verified=False)
        atomic_json(self.marker, self.document)

    def data(self, frame):
        name = frame.get('name')
        if name not in self.files or type(frame.get('offset')) is not int:
            raise ValueError('Unexpected task result data')
        try:
            data = base64.b64decode(frame['data'], validate=True)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError('Invalid task result encoding') from exc
        if not data or len(data) > 1024 * 1024:
            raise ValueError('Invalid task result chunk size')
        offset = frame['offset']
        if offset < 0 or offset + len(data) > self.files[name]['size']:
            raise ValueError('Task result data exceeds its manifest')
        path = self.part(name)
        if path.exists() and not path.is_file():
            raise ValueError('Task partial output is not a regular file')
        path.parent.mkdir(parents=True, exist_ok=True)
        if name not in self.started and offset == 0:
            path.write_bytes(b'')
        size = path.stat().st_size if path.exists() else 0
        if offset != size:
            raise ValueError('Unexpected task result offset')
        with path.open('ab') as stream:
            stream.write(data)
        self.started.add(name)

    def verify(self, manifest_digest):
        if manifest_digest != self.document.get('manifest_digest'):
            raise ValueError('Task result completion checksum mismatch')
        for name, item in self.files.items():
            target = safe_path(self.root, name)
            if self.matches(target, item):
                with target.open('rb') as stream:
                    os.fsync(stream.fileno())
                continue
            partial = self.part(name)
            if item['size'] == 0 and not partial.exists():
                partial.parent.mkdir(parents=True, exist_ok=True)
                partial.write_bytes(b'')
            if not self.matches(partial, item):
                raise ValueError('Task result checksum mismatch: ' + name)
            with partial.open('rb') as stream:
                os.fsync(stream.fileno())
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(partial, target)
            sync_directory(target.parent)
        self.document['verified'] = True
        atomic_json(self.marker, self.document)

    def already_verified(self, manifest_digest, files=None):
        if files is not None:
            self._files(files)
            if digest(files) != manifest_digest:
                return False
        return (self.document.get('verified') is True
                and manifest_digest == self.document.get('manifest_digest')
                and digest(list(self.files.values())) == manifest_digest
                and all(self.matches(safe_path(self.root, name), item) for name, item in self.files.items()))
