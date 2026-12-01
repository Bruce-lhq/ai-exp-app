from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
LOCAL_DEFAULTS = {
    'connection_mode': 'ssh',
    'ssh_alias': 'gpu',
    'ssh_config_file': '',
    'remote_agent': '.local/share/ai-exp-app/agent.pyz',
    'remote_root': '.local/share/ai-exp-app',
    'remote_state_dir': '',
    'remote_python': 'python3',
    'remote_gpu_probe': '',
    'remote_runs_root': '',
    'remote_data_root': '',
    'remote_projects_root': '/',
    'remote_groups_root': '',
    'remote_tasks_root': '',
    'remote_import_root': '/',
    'local_import_root': '~/gpu_downloads/',
    'workspace_sync_mode': 'off',
    'workspace_sync_port': '8765',
}


@dataclass(frozen=True)
class Config:
    data_dir: Path
    cache_root: Path
    web_root: Path = ROOT / 'web' / 'dist'
    port: int = 8765
    config_file: Path = ROOT / 'config.local.json'

    @property
    def local_settings(self):
        document = json.loads(self.config_file.read_text(encoding='utf-8')) if self.config_file.exists() else {}
        if not isinstance(document, dict):
            raise ValueError('config.local.json 必须为 JSON 对象')
        return {**LOCAL_DEFAULTS, **{key: document[key] for key in LOCAL_DEFAULTS if key in document}}

    @property
    def configured(self):
        value = self.local_settings
        runs_absolute = str(value['remote_runs_root']).startswith('/') or (
            value['connection_mode'] == 'local' and Path(value['remote_runs_root']).is_absolute())
        return self.config_file.exists() and all(value[key] for key in ('ssh_alias', 'remote_agent', 'remote_python')) and runs_absolute

    def save_local_settings(self, values):
        unknown = set(values) - set(LOCAL_DEFAULTS)
        if unknown:
            raise ValueError('未知配置项：' + ', '.join(sorted(unknown)))
        if any(not isinstance(value, str) or '\0' in value for value in values.values()):
            raise ValueError('配置项必须为不含空字符的字符串')
        previous = self.local_settings
        document = {**previous, **{key: value.strip() for key, value in values.items()}}
        if document['workspace_sync_mode'] not in {'off', 'hub', 'client'}:
            raise ValueError('同步模式必须为 off、hub 或 client')
        if not document['workspace_sync_port'].isdigit() or not 1 <= int(document['workspace_sync_port']) <= 65535:
            raise ValueError('同步端口必须在 1–65535 之间')
        if document['connection_mode'] not in {'ssh', 'local'}:
            raise ValueError('连接方式必须为 ssh 或 local')
        if document['connection_mode'] == 'local':
            for key in ('remote_agent', 'remote_python', 'remote_state_dir'):
                if not Path(document[key]).is_absolute():
                    raise ValueError('本机代理模式的 ' + key + ' 必须为绝对路径')
        if document['remote_root'] != previous['remote_root'] and document['remote_agent'] == previous['remote_agent'] == previous['remote_root'].rstrip('/') + '/agent.pyz':
            document['remote_agent'] = document['remote_root'].rstrip('/') + '/agent.pyz'
        if document['remote_runs_root'] != previous['remote_runs_root'] and document['remote_import_root'] in {'/', previous['remote_runs_root'].rstrip('/') + '/'}:
            document['remote_import_root'] = document['remote_runs_root'].rstrip('/') + '/' if document['remote_runs_root'] else '/'

        if not re.fullmatch(r'[A-Za-z0-9_.-]+', document['ssh_alias']) or document['ssh_alias'].startswith('-'):
            raise ValueError('SSH 别名无效')
        if document['ssh_config_file']:
            if '\n' in document['ssh_config_file'] or not Path(document['ssh_config_file']).is_absolute():
                raise ValueError('ssh_config_file 必须为本机绝对路径且不能包含换行')
        if any('\n' in document[key] for key in ('remote_agent', 'remote_python', 'remote_root')):
            raise ValueError('远端命令和路径不能包含换行')
        if document['remote_runs_root'] == '/':
            raise ValueError('实验根目录必须为专用目录，不能是 /')
        for key in ('remote_runs_root', 'remote_data_root', 'remote_projects_root', 'remote_import_root', 'remote_state_dir', 'remote_groups_root', 'remote_tasks_root', 'remote_gpu_probe'):
            if document[key] and not (document[key].startswith('/') or (
                    document['connection_mode'] == 'local' and Path(document[key]).is_absolute())):
                raise ValueError(key + ' 必须为远端绝对目录')
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.config_file.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(self.config_file)
        return document

    @property
    def env_root(self):
        if self.data_dir.name == 'state':
            return self.data_dir.parent / 'env'
        return self.data_dir / 'env'

    @classmethod
    def load(cls, data_dir: Path | None = None):
        installed = platform_data_dir()
        base = Path(data_dir or os.environ.get('AI_EXP_DATA_DIR', installed)).expanduser().resolve()
        layered_state = base / 'state'
        if (layered_state / 'app.sqlite3').exists() or (layered_state / 'config.local.json').exists() or (layered_state / 'machines.json').exists():
            directory = layered_state
            cache_default = base / 'cache' / 'gpu_downloads'
            config_default = layered_state / 'config.local.json'
        else:
            directory = base
            cache_default = directory / 'gpu_downloads'
            config_default = directory / 'config.local.json'
        path = Path(os.environ.get('AI_EXP_CONFIG_FILE', config_default)).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        cache = Path(os.environ.get('AI_EXP_CACHE_ROOT', cache_default)).expanduser().resolve()
        return cls(directory, cache, web_root=Path(os.environ.get('AI_EXP_WEB_ROOT', ROOT / 'web' / 'dist')).resolve(), port=int(os.environ.get('AI_EXP_PORT', '8765')), config_file=path)


def migrate_data_dir_to_layered(root: Path | None = None) -> dict:
    """Losslessly reorganize a flat AI Experiment data directory into state/, env/, and cache/."""
    import shutil

    base = Path(root or platform_data_dir()).expanduser().resolve()
    state_dir = base / 'state'
    env_dir = base / 'env'
    cache_dir = base / 'cache'
    if (state_dir / 'app.sqlite3').exists() or (state_dir / 'config.local.json').exists():
        env_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)
        return {'migrated': False, 'reason': 'already_layered', 'root': str(base)}

    state_items = [
        'app.sqlite3', 'app.sqlite3-wal', 'app.sqlite3-shm', 'config.local.json',
        'machines.json', 'machines', 'desktop-token', 'service.json', 'service.lock',
        'service.log', 'native.lock', 'run-waits', 'tasks', 'backups',
        'matrix-sources.json', 'workbench-mode.json', 'agent.pyz',
    ]
    cache_items = ['gpu_downloads', 'file-indexes']

    state_dir.mkdir(parents=True, exist_ok=True)
    env_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    moved_state: list[str] = []
    moved_cache: list[str] = []
    for name in state_items:
        src = base / name
        dst = state_dir / name
        if src.exists() and not dst.exists():
            shutil.move(str(src), str(dst))
            moved_state.append(name)
    for name in cache_items:
        src = base / name
        dst = cache_dir / name
        if src.exists() and not dst.exists():
            shutil.move(str(src), str(dst))
            moved_cache.append(name)
    machines_file = state_dir / 'machines.json'
    if machines_file.is_file():
        try:
            raw = json.loads(machines_file.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                old_prefix = str(base / 'machines')
                new_prefix = str(state_dir / 'machines')
                changed = False
                for row in raw.values():
                    if not isinstance(row, dict):
                        continue
                    for field in ('data_dir', 'config_file', 'cache_root'):
                        val = row.get(field)
                        if not isinstance(val, str):
                            continue
                        if field == 'data_dir' and val == str(base):
                            row[field] = str(state_dir)
                            changed = True
                        elif field == 'config_file' and val == str(base / 'config.local.json'):
                            row[field] = str(state_dir / 'config.local.json')
                            changed = True
                        elif field == 'cache_root' and val == str(base / 'gpu_downloads'):
                            row[field] = str(cache_dir / 'gpu_downloads')
                            changed = True
                        elif val.startswith(old_prefix):
                            row[field] = new_prefix + val[len(old_prefix):]
                            changed = True
                if changed:
                    machines_file.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        except (OSError, ValueError):
            pass
    # Rewrite stored local cache/machine paths inside SQLite documents so history & Matrix find moved files.
    import sqlite3
    old_gpu, new_gpu = str(base / 'gpu_downloads'), str(cache_dir / 'gpu_downloads')
    old_mach, new_mach = str(base / 'machines'), str(state_dir / 'machines')
    for db in [state_dir / 'app.sqlite3', *sorted((state_dir / 'machines').glob('*/app.sqlite3'))]:
        if not db.is_file():
            continue
        try:
            con = sqlite3.connect(str(db), timeout=5.0)
            cur = con.cursor()
            cols = [r[1] for r in cur.execute('PRAGMA table_info(documents)').fetchall()]
            if not cols:
                con.close()
                continue
            val_col = 'data' if 'data' in cols else cols[-1]
            rows = cur.execute(
                f'SELECT kind, id, {val_col} FROM documents WHERE {val_col} LIKE ? OR {val_col} LIKE ?',
                (f'%{old_gpu}%', f'%{old_mach}%'),
            ).fetchall()
            for kind, doc_id, payload in rows:
                fixed = payload.replace(old_gpu, new_gpu).replace(old_mach, new_mach)
                if fixed != payload:
                    cur.execute(f'UPDATE documents SET {val_col} = ? WHERE kind = ? AND id = ?', (fixed, kind, doc_id))
            con.commit()
            con.close()
        except (OSError, sqlite3.Error):
            pass
    return {
        'migrated': True,
        'root': str(base),
        'state_dir': str(state_dir),
        'env_dir': str(env_dir),
        'cache_dir': str(cache_dir),
        'moved_state': moved_state,
        'moved_cache': moved_cache,
    }


def platform_data_dir():
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'AI Experiment'
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'AI Experiment'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'ai-exp-app'


def local_settings(store=None):
    config = getattr(store, 'config', None) or Config.load()
    return config.local_settings
