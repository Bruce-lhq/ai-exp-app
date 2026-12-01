"""Standalone metadata scanner uploaded by the managed files command."""
import json
import os
from pathlib import Path
import posixpath
import stat
import sys
import time


DEFAULT_EXCLUDE_NAMES = {'.venv', '__pycache__', '.git', 'node_modules'}


def within(path, root):
    return path == root or path.startswith(root.rstrip('/') + '/')


def normalize_paths(values):
    if not isinstance(values, (list, tuple)) or any(
            not isinstance(value, str) or not value.startswith('/') or '\0' in value for value in values):
        raise ValueError('Search scopes must contain absolute cloud paths')
    paths = sorted(set('/' + posixpath.normpath(value).lstrip('/') for value in values), key=lambda p: (len(p), p))
    result = []
    for path in paths:
        if not any(within(path, root) for root in result):
            result.append(path)
    return result


def scan(scope, output, snapshot_id, internal_excludes=()):
    if not isinstance(scope, dict) or scope.get('version') != 1:
        raise ValueError('Unsupported file scan scope')
    roots = normalize_paths(scope.get('roots', []))
    excludes = normalize_paths(scope.get('excludes', []))
    internal = normalize_paths(internal_excludes)
    include_all = scope.get('include_all', False)
    if type(include_all) is not bool:
        raise ValueError('include_all must be a boolean')
    if not roots:
        raise ValueError('Specify at least one cloud root; no implicit whole-system scan')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    metadata = dict(version=1, snapshot_id=snapshot_id, roots=roots, excludes=excludes,
                    internal_excludes=internal, started_at=time.time(), scanned_at=None,
                    complete=False, error_count=0, errors=[], entry_count=0)

    def save():
        metadata['internal_excludes'] = normalize_paths(internal)
        temporary = output / 'catalog.json.tmp'
        temporary.write_text(json.dumps(metadata, ensure_ascii=False) + '\n', encoding='utf-8')
        temporary.replace(output / 'catalog.json')

    def error(path, exc):
        metadata['error_count'] += 1
        if len(metadata['errors']) < 100:
            metadata['errors'].append({'path': str(path), 'error': str(exc), 'errno': getattr(exc, 'errno', None)})

    save()  # An interrupted scan can never leave a successful completion marker.
    directories = []
    with (output / 'catalog.jsonl').open('w', encoding='utf-8') as stream:
        def inspect(path):
            if any(within(path, excluded) for excluded in [*excludes, *internal]):
                return
            try:
                info = os.lstat(path)
                kind = ('symlink' if stat.S_ISLNK(info.st_mode) else 'directory' if stat.S_ISDIR(info.st_mode)
                        else 'file' if stat.S_ISREG(info.st_mode) else 'other')
                if (kind == 'directory' and not include_all and path not in roots
                        and posixpath.basename(path) in DEFAULT_EXCLUDE_NAMES):
                    internal.append(path)
                    return
                item = dict(path=path, name=posixpath.basename(path) or '/', type=kind,
                            size_bytes=info.st_size, modified_at=info.st_mtime,
                            link_target=os.readlink(path) if kind == 'symlink' else None)
                stream.write(json.dumps(item, ensure_ascii=False) + '\n')
                metadata['entry_count'] += 1
                if kind == 'directory':
                    directories.append(path)
            except OSError as exc:
                error(path, exc)

        try:
            for root in roots:
                inspect(root)
            while directories:
                directory = directories.pop()
                try:
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            inspect(entry.path)
                except OSError as exc:
                    error(directory, exc)
            metadata['complete'] = not metadata['error_count']
        except BaseException as exc:
            error(directories[-1] if directories else '', exc)
            raise
        finally:
            stream.flush()
            metadata['scanned_at'] = time.time()
            save()
    return metadata


def main():
    if len(sys.argv) != 2:
        raise ValueError('Usage: file_scan.py scope.json')
    scope = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    internal = [os.environ['AI_EXP_TASK_DIR']] if os.environ.get('AI_EXP_TASK_DIR') else []
    result = scan(scope, os.environ['AI_EXP_TASK_OUTPUT'], os.environ['AI_EXP_TASK_ID'], internal)
    print(json.dumps({key: result[key] for key in ('snapshot_id', 'complete', 'entry_count', 'error_count')}))


if __name__ == '__main__':
    main()
