"""Import verified metadata snapshots and search them without cloud connections."""
import fnmatch
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import tempfile
import time

from .file_scan import normalize_paths, within


def connection_identity(connection):
    return {key: connection.get(key, 'ssh' if key == 'connection_mode' else '')
            for key in ('connection_mode', 'ssh_alias', 'remote_root')}


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}', value):
        raise ValueError('Invalid file index ID')
    return value


def _metadata(value, expected_id):
    if not isinstance(value, dict) or value.get('version') != 1 or value.get('snapshot_id') != expected_id:
        raise ValueError('File snapshot identity does not match the verified task')
    roots = normalize_paths(value.get('roots', []))
    excludes = normalize_paths(value.get('excludes', []))
    internal = normalize_paths(value.get('internal_excludes', []))
    if not roots or type(value.get('complete')) is not bool:
        raise ValueError('Invalid file snapshot coverage')
    for key in ('started_at', 'scanned_at'):
        if type(value.get(key)) not in (int, float) or not math.isfinite(value[key]):
            raise ValueError('File snapshot has no completed scan timestamp')
    errors = value.get('errors')
    if (not isinstance(errors, list) or len(errors) > 100 or any(not isinstance(error, dict) for error in errors)
            or type(value.get('error_count')) is not int or value['error_count'] < len(errors)
            or type(value.get('entry_count')) is not int or value['entry_count'] < 0
            or value['scanned_at'] < value['started_at'] or value['complete'] and value['error_count']):
        raise ValueError('Invalid file snapshot completion metadata')
    return {**value, 'roots': roots, 'excludes': excludes, 'internal_excludes': internal}


def import_index(index_root, result_dir, expected_id, connection):
    expected_id = _identifier(expected_id)
    output = Path(result_dir) / 'outputs'
    metadata = _metadata(json.loads((output / 'catalog.json').read_text(encoding='utf-8')), expected_id)
    metadata['connection'] = connection_identity(connection)
    index_root = Path(index_root)
    index_root.mkdir(parents=True, exist_ok=True)
    target = index_root / (expected_id + '.sqlite3')
    fd, temporary = tempfile.mkstemp(prefix='.import-', suffix='.sqlite3', dir=index_root)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temporary)) as db, db:
            db.execute('CREATE TABLE metadata (document TEXT NOT NULL)')
            db.execute('CREATE TABLE entries (path TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, '
                       'size_bytes INTEGER NOT NULL, modified_at REAL NOT NULL, link_target TEXT)')
            count = 0
            with (output / 'catalog.jsonl').open(encoding='utf-8') as stream:
                for line in stream:
                    item = json.loads(line)
                    path = item.get('path') if isinstance(item, dict) else None
                    if (not isinstance(path, str) or normalize_paths([path]) != [path]
                            or not any(within(path, root) for root in metadata['roots'])
                            or any(within(path, root) for root in metadata['excludes'] + metadata['internal_excludes'])
                            or item.get('name') != (posixpath.basename(path) or '/')
                            or item.get('type') not in {'file', 'directory', 'symlink', 'other'}
                            or type(item.get('size_bytes')) is not int or not 0 <= item['size_bytes'] <= 2**63 - 1
                            or type(item.get('modified_at')) not in (int, float) or not math.isfinite(item['modified_at'])
                            or (item.get('type') == 'symlink' and not isinstance(item.get('link_target'), str))
                            or (item.get('type') != 'symlink' and item.get('link_target') is not None)):
                        raise ValueError('Invalid or out-of-scope file snapshot entry')
                    try:
                        db.execute('INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?)',
                                   tuple(item.get(key) for key in ('path', 'name', 'type', 'size_bytes', 'modified_at', 'link_target')))
                    except sqlite3.IntegrityError as exc:
                        raise ValueError('Duplicate file snapshot path') from exc
                    count += 1
            if count != metadata['entry_count']:
                raise ValueError('File snapshot entry count does not match its manifest')
            db.execute('CREATE INDEX entries_name ON entries(name)')
            db.execute('INSERT INTO metadata VALUES (?)', (json.dumps(metadata, ensure_ascii=False),))
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {**metadata, 'scope': {'roots': metadata['roots'], 'excludes': metadata['excludes']}, 'index_path': str(target)}


def _scope(metadata, roots, excludes):
    query_roots = normalize_paths(roots) if roots else metadata['roots']
    query_excludes = normalize_paths(excludes) if roots else normalize_paths([*metadata['excludes'], *excludes])
    for root in query_roots:
        if any(within(root, excluded) for excluded in query_excludes):
            continue
        if any(within(root, excluded) for excluded in metadata['internal_excludes']):
            raise ValueError('Requested root is inside an internally excluded directory; refresh that scope separately')
        if not any(within(root, indexed) for indexed in metadata['roots']):
            raise ValueError('Requested roots are outside the indexed scope; refresh that scope first')
        for omitted in metadata['excludes']:
            if (within(root, omitted) or within(omitted, root)) and not any(
                    within(root if within(root, omitted) else omitted, excluded) for excluded in query_excludes):
                raise ValueError('Requested scope includes an excluded, unindexed subtree; refresh that scope first')
    return query_roots, query_excludes


def _read_metadata(path):
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        document = db.execute('SELECT document FROM metadata').fetchone()
    return _metadata(json.loads(document[0]), path.stem)


def _select(index_root, connection, index_id, roots, excludes):
    root = Path(index_root).absolute()
    paths = [root / (_identifier(index_id) + '.sqlite3')] if index_id else list(root.glob('*.sqlite3'))
    candidates = []
    coverage_error = None
    for path in paths:
        if not path.is_file():
            continue
        metadata = _read_metadata(path)
        if metadata.get('connection') != connection_identity(connection):
            if index_id:
                raise ValueError('File index belongs to a different cloud connection')
            continue
        try:
            if roots or excludes or index_id:
                _scope(metadata, roots, excludes)
        except ValueError as exc:
            coverage_error = exc
            continue
        candidates.append((path, metadata))
    if not candidates:
        raise coverage_error or ValueError('No file index for this cloud connection and scope; build an index first')
    return max(candidates, key=lambda candidate: (candidate[1]['scanned_at'], candidate[1]['snapshot_id']))


def _tree_clause(root, values):
    prefix = root.rstrip('/') + '/'
    values.extend((root, prefix, prefix[:-1] + '0'))
    return '(path = ? OR (path >= ? AND path < ?))'


def find_files(index_root, *, connection, index_id=None, roots=(), excludes=(), name=None, path=None,
               kind=None, min_size=None, max_size=None, modified_after=None, modified_before=None,
               limit=100, offset=0):
    if type(limit) is not int or limit < 1 or type(offset) is not int or offset < 0:
        raise ValueError('File search limit must be positive and offset nonnegative')
    if kind is not None and kind not in {'file', 'directory', 'symlink', 'other'}:
        raise ValueError('Invalid file type')
    for value in (min_size, max_size):
        if value is not None and (type(value) is not int or not 0 <= value <= 2**63 - 1):
            raise ValueError('File sizes must be nonnegative byte counts')
    for value in (modified_after, modified_before):
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
            raise ValueError('Modification times must be finite timestamps')
    if ((min_size is not None and max_size is not None and min_size > max_size)
            or (modified_after is not None and modified_before is not None and modified_after > modified_before)):
        raise ValueError('File search range is reversed')
    for value in (name, path):
        if value is not None and not isinstance(value, str):
            raise ValueError('File search patterns must be strings')
    database, metadata = _select(index_root, connection, index_id, roots, excludes)
    query_roots, query_excludes = _scope(metadata, roots, excludes)
    values = []
    clauses = ['(' + ' OR '.join(_tree_clause(root, values) for root in query_roots) + ')']
    # Import already rejects internally excluded entries; avoid thousands of redundant SQL clauses.
    for excluded in query_excludes:
        clauses.append('NOT ' + _tree_clause(excluded, values))
    for column, pattern in [('name', name), ('path', path)]:
        if pattern is not None:
            clauses.append(column + ' = ?' if not any(char in pattern for char in '*?[') else 'matches(' + column + ', ?)')
            values.append(pattern)
    for column, operation, value in [('type', '=', kind), ('size_bytes', '>=', min_size),
                                    ('size_bytes', '<=', max_size), ('modified_at', '>=', modified_after),
                                    ('modified_at', '<=', modified_before)]:
        if value is not None:
            clauses.append(column + ' ' + operation + ' ?')
            values.append(value)
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.create_function('matches', 2, fnmatch.fnmatchcase, deterministic=True)
        for root in query_roots:
            if any(within(root, excluded) for excluded in query_excludes):
                continue
            for link in db.execute("SELECT path FROM entries WHERE type = 'symlink'"):
                if root != link['path'] and within(root, link['path']):
                    raise ValueError('Requested root is inside a symbolic link that was not traversed')
        where = ' WHERE ' + ' AND '.join(clauses)
        total = db.execute('SELECT COUNT(*) FROM entries' + where, values).fetchone()[0]
        items = [dict(row) for row in db.execute('SELECT * FROM entries' + where + ' ORDER BY path LIMIT ? OFFSET ?',
                                               [*values, limit, offset])]
    for item in items:
        try:
            item['modified_iso'] = datetime.fromtimestamp(item['modified_at'], timezone.utc).isoformat().replace('+00:00', 'Z')
        except (ValueError, OverflowError, OSError):
            item['modified_iso'] = None
    return {'snapshot_id': metadata['snapshot_id'], 'scanned_at': metadata['scanned_at'],
            'age_seconds': max(0, time.time() - metadata['scanned_at']),
            'scope': {'roots': query_roots, 'excludes': query_excludes},
            'internal_excludes': metadata['internal_excludes'], 'coverage_complete': metadata['complete'],
            'errors': metadata['errors'], 'error_count': metadata['error_count'], 'items': items,
            'total': total, 'limit': limit, 'offset': offset, 'truncated': offset + len(items) < total}
