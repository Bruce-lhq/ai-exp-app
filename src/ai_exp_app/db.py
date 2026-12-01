"""Small transactional document store; identity never depends on display names."""
import json
import sqlite3
import threading
from pathlib import Path
from contextlib import closing, contextmanager


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS documents (kind TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(kind,id))")

    @contextmanager
    def connection(self):
        with self.lock:
            db = sqlite3.connect(self.path, timeout=10)
            try:
                with db:
                    yield db
            finally:
                db.close()

    def get(self, kind: str, id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT data FROM documents WHERE kind=? AND id=?", (kind, id)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind: str) -> list[dict]:
        with self.connection() as db:
            rows = db.execute("SELECT data FROM documents WHERE kind=? ORDER BY rowid", (kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def put(self, kind: str, id: str, data: dict) -> dict:
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
        with self.connection() as db:
            db.execute("INSERT INTO documents VALUES (?,?,?) ON CONFLICT(kind,id) DO UPDATE SET data=excluded.data", (kind, id, encoded))
        return json.loads(encoded)

    def delete(self, kind: str, id: str) -> None:
        with self.connection() as db:
            db.execute("DELETE FROM documents WHERE kind=? AND id=?", (kind, id))

    def record_scheduler_check(self, source, checked_at, states=None):
        """Publish the status sample and its connection heartbeat in one transaction."""
        heartbeat = dict(source=source, checked_at=checked_at, connected=states is not None)
        documents = [('scheduler_heartbeat', json.dumps(heartbeat, allow_nan=False))]
        if states is not None:
            documents.append(('scheduler_last_success', documents[0][1]))
            documents.append(('scheduler_states', json.dumps(states, sort_keys=True, separators=(',', ':'))))
        with self.connection() as db:
            db.executemany("""
                INSERT INTO documents (kind,id,data) VALUES ('system',?,?)
                ON CONFLICT (kind,id) DO UPDATE SET data=excluded.data
                WHERE documents.data != excluded.data
            """, documents)


def scheduler_states(path: Path, ids):
    """Read only the requested managed run IDs from the same committed scheduler sample."""
    if not path.is_file() or not ids:
        return {}, {}
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            db.execute('BEGIN')
            row = db.execute("SELECT data FROM documents WHERE kind='system' AND id='scheduler_heartbeat'").fetchone()
            if not row:
                # Older workspace services stored a compact sample only when Monitor was opened.
                prior = db.execute("SELECT data FROM documents WHERE kind='system' AND id='monitor_snapshot'").fetchone()
                if not prior:
                    return {}, {}
                sample = json.loads(prior[0])
                heartbeat = dict(source=sample.get('source'), checked_at=sample.get('snapshot_at'),
                                 connected=sample.get('complete') and sample.get('connection', {}).get('connected'))
                visible = sample.get('runs', []) + sample.get('recent_failures', [])
                states = {(r.get('run_id') or r.get('id')): r.get('status') for r in visible}
                return heartbeat, {identity: states[identity] for identity in ids if identity in states}
            heartbeat = json.loads(row[0])
            if not heartbeat.get('connected'):
                row = db.execute("SELECT data FROM documents WHERE kind='system' AND id='scheduler_last_success'").fetchone()
                previous = json.loads(row[0]) if row else {}
                if previous.get('source') != heartbeat.get('source'):
                    return heartbeat, {}
                heartbeat = {**previous, 'connected': False}
            rows = db.execute("""
                SELECT runs.key, runs.value FROM documents, json_each(documents.data) AS runs
                WHERE documents.kind='system' AND documents.id='scheduler_states'
                    AND runs.key IN (SELECT value FROM json_each(?))
            """, (json.dumps(sorted(ids)),)).fetchall()
            return heartbeat, {run_id: json.loads(value) if value.startswith('{') else value
                               for run_id, value in rows if isinstance(value, str)}
    except sqlite3.Error as exc:
        raise ValueError('Cannot read cached scheduler inventory: ' + str(exc)) from exc


def connect_database(path: Path):
    return Store(path)


def read_document(path: Path, kind: str, identity: str, *, timeout=10) -> dict | None:
    """Read one existing document without initializing or scanning the workspace."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=timeout)) as db:
            row = db.execute('SELECT data FROM documents WHERE kind=? AND id=?', (kind, identity)).fetchone()
    except sqlite3.Error as exc:
        raise ValueError('Cannot read registered workspace document: ' + str(exc)) from exc
    return json.loads(row[0]) if row else None


def read_documents(path: Path, kinds, *, timeout=10) -> dict:
    """Read existing workspace documents, including committed WAL data, without initialization."""
    path = Path(path)
    if not path.is_file() or not kinds:
        return {}
    placeholders = ','.join('?' for _ in kinds)
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=timeout)) as db:
            rows = db.execute('SELECT kind,id,data FROM documents WHERE kind IN (' + placeholders + ')', tuple(kinds)).fetchall()
    except sqlite3.Error as exc:
        raise ValueError('Cannot read registered workspace documents: ' + str(exc)) from exc
    result = {}
    for kind, identity, data in rows:
        result.setdefault(kind, {})[identity] = json.loads(data)
    return result


def matrix_histories(path: Path):
    """Find only histories whose last sync included the project matrix file."""
    if not path.is_file():
        return []
    query = """
        SELECT id, json_extract(data, '$.cache_dir')
        FROM documents
        WHERE kind='history'
          AND instr(data, '"matrix.json"') > 0
          AND coalesce(json_extract(data, '$.visibility'), 'visible') NOT IN ('removed', 'tracking')
          AND EXISTS (SELECT 1 FROM json_each(data, '$.files') WHERE value='matrix.json')
        ORDER BY id
    """
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
            return db.execute(query).fetchall()
    except sqlite3.Error as exc:
        raise ValueError('Cannot read registered matrix sources: ' + str(exc)) from exc
