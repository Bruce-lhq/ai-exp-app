"""Named local workspaces, each backed by its own service process and database."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
from urllib.error import HTTPError
from urllib.request import Request as HTTPRequest

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from .client import Client
from .config import Config
from .db import Store, read_documents
from .platform_runtime import start_service, stop_service
from .transport.ssh import ssh_prefix

RESERVED_NAMES = {'api', 'desktop', 'machines', 'fleet', 'settings', 'workbench'}
VALID_PAGES = {'home', 'configure', 'monitor', 'history', 'analysis', 'matrix'}
DEFAULT_MODES = [
    {
        'id': 'pretrain',
        'label': '预训练',
        'description': '面向长周期连续轨迹实验：聚焦 tokens/PPL 实时曲线、逐层诊断与 checkpoint 续跑',
        'pages': ['home', 'configure', 'monitor', 'history', 'analysis'],
        'monitor_focus': 'curve',
        'default_metric': 'val_ppl',
        'default_axis': 'tokens',
    },
    {
        'id': 'posttrain',
        'label': '后训练 / 矩阵',
        'description': '极简三栏舰队模式：首页 + Matrix + 全舰队运行与队列监控',
        'pages': ['home', 'matrix', 'monitor'],
        'monitor_focus': 'timeline',
        'default_metric': 'loss',
        'default_axis': 'step',
    },
]
_REGISTRY_LOCK = Lock()


def fleet_root(config: Config) -> Path:
    direct = config.data_dir / 'machines.json'
    if direct.exists():
        return config.data_dir
    if config.data_dir.parent.name == 'machines':
        parent = config.data_dir.parent.parent
        candidate = parent / 'machines.json'
        if candidate.exists():
            try:
                raw = json.loads(candidate.read_text(encoding='utf-8'))
                resolved = config.data_dir.resolve()
                if isinstance(raw, dict) and any(
                    isinstance(row, dict) and row.get('data_dir') and Path(row['data_dir']).resolve() == resolved
                    for row in raw.values()
                ):
                    return parent
            except (OSError, ValueError, TypeError):
                pass
    return config.data_dir


def _read_raw_machines(config: Config) -> tuple[Path, dict]:
    root = fleet_root(config)
    path = root / 'machines.json'
    if not path.exists():
        return root, {}
    raw = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(raw, dict):
        raise ValueError('machines.json must be a JSON object')
    return root, raw


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(path)


def profiles(config, errors=None):
    _, raw = _read_raw_machines(config)
    if not raw:
        return {}
    result = {}
    for name, row in raw.items():
        try:
            if not re.fullmatch(r'[a-zA-Z0-9_-]+', name):
                raise ValueError('Invalid machine name')
            directory = Path(row['data_dir'])
            if not directory.is_absolute() or not 0 < int(row['port']) < 65536:
                raise ValueError('Invalid machine workspace')
            result[name] = Config(directory, Path(row['cache_root']), config.web_root,
                                  int(row['port']), Path(row['config_file']))
        except (TypeError, ValueError, KeyError) as exc:
            if errors is None:
                raise
            errors[name] = str(exc)
    return result


def target(config, name):
    machines = profiles(config)
    if name not in machines:
        raise ValueError('Unknown machine: ' + name)
    return machines[name]


def select_cli(config, name):
    selected = target(config, name)
    os.environ.update(AI_EXP_DATA_DIR=str(selected.data_dir), AI_EXP_CACHE_ROOT=str(selected.cache_root),
                      AI_EXP_CONFIG_FILE=str(selected.config_file), AI_EXP_PORT=str(selected.port))


def _machine_detail(name: str, cfg: Config, root: Path, current_dir: Path, meta: dict | None = None) -> dict:
    meta = meta or {}
    try:
        settings = cfg.local_settings
        configured = cfg.configured
    except (OSError, ValueError):
        settings = {}
        configured = False
    return {
        'name': name,
        'label': str(meta.get('label') or name),
        'note': str(meta.get('note') or ''),
        'port': cfg.port,
        'is_primary': cfg.data_dir.resolve() == root.resolve(),
        'is_current': cfg.data_dir.resolve() == current_dir.resolve(),
        'configured': configured,
        'colab': meta.get('colab') if isinstance(meta.get('colab'), dict) else None,
        'local_settings': settings,
    }


def machine_inventory(config: Config) -> dict:
    root, raw = _read_raw_machines(config)
    machines = profiles(config)
    current = next((name for name, item in machines.items() if item.data_dir.resolve() == config.data_dir.resolve()), '')
    primary = next((name for name, item in machines.items() if item.data_dir.resolve() == root.resolve()),
                   next(iter(machines), ''))
    if machines:
        items = [_machine_detail(name, item, root, config.data_dir, raw.get(name)) for name, item in machines.items()]
    else:
        default_name = config.local_settings.get('ssh_alias') or 'primary'
        items = [_machine_detail(default_name, config, root, config.data_dir, {})]
    return {'current': current, 'primary': primary, 'names': list(machines), 'items': items}


def get_machine_settings(config: Config, name: str) -> dict:
    root, raw = _read_raw_machines(config)
    machines = profiles(config)
    if not machines:
        default_name = config.local_settings.get('ssh_alias') or 'primary'
        if name in {default_name, 'primary'}:
            return _machine_detail(default_name, config, root, config.data_dir, {})
    if name not in machines:
        raise ValueError('Unknown machine: ' + name)
    return _machine_detail(name, machines[name], root, config.data_dir, raw.get(name))


def _validate_colab_meta(value):
    if not isinstance(value, dict):
        raise ValueError('colab 元数据必须为 JSON 对象')
    session = value.get('session')
    accelerator = value.get('accelerator')
    high_mem = value.get('high_mem')
    created_at = value.get('created_at')
    origin = value.get('origin')
    if not isinstance(session, str) or not session.strip():
        raise ValueError('colab.session 必须为非空字符串')
    if not isinstance(accelerator, str) or not accelerator.strip():
        raise ValueError('colab.accelerator 必须为非空字符串')
    if not isinstance(high_mem, bool):
        raise ValueError('colab.high_mem 必须为布尔值')
    if isinstance(created_at, bool) or not isinstance(created_at, (int, float)):
        raise ValueError('colab.created_at 必须为数字')
    if origin not in {'created', 'attached'}:
        raise ValueError("colab.origin 必须为 'created' 或 'attached'")
    return {
        'session': session.strip(),
        'accelerator': accelerator.strip(),
        'high_mem': high_mem,
        'created_at': float(created_at),
        'origin': origin,
    }


def save_machine(config: Config, name: str, body: dict) -> dict:
    name = (name or '').strip()
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', name) or name.lower() in RESERVED_NAMES:
        raise ValueError('机器标识须为 1–64 位字母、数字、下划线或短横线，且不能使用保留词')
    if not isinstance(body, dict):
        raise ValueError('请求体必须为 JSON 对象')
    with _REGISTRY_LOCK:
        root, raw = _read_raw_machines(config)
        root_cfg = Config(root, config.cache_root if root.resolve() == config.data_dir.resolve() else root / 'gpu_downloads',
                          config.web_root, 8765 if root.resolve() != config.data_dir.resolve() else config.port,
                          config.config_file if root.resolve() == config.data_dir.resolve() else root / 'config.local.json')
        if not raw:
            # Automatically register the existing primary workspace before adding/updating named machines.
            primary_alias = (root_cfg.local_settings.get('ssh_alias') or 'primary').strip()
            primary_name = primary_alias if re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', primary_alias) and primary_alias.lower() not in RESERVED_NAMES else 'primary'
            if primary_name == name and body.get('create_only'):
                raise ValueError(f'机器 {name} 已存在（当前主工作空间）')
            raw[primary_name] = {
                'data_dir': str(root_cfg.data_dir.resolve()),
                'cache_root': str(root_cfg.cache_root.resolve()),
                'port': int(root_cfg.port),
                'config_file': str(root_cfg.config_file.resolve()),
            }
        elif name in raw and body.get('create_only'):
            raise ValueError(f'机器 {name} 已存在')

        existing = raw.get(name)
        used_ports = {int(row['port']) for key, row in raw.items() if key != name and 'port' in row}
        used_ports.add(int(root_cfg.port) if not existing or Path(existing['data_dir']).resolve() != root.resolve() else -1)
        used_ports.discard(-1)

        if existing:
            port = int(body.get('port') or existing['port'])
            directory = Path(existing['data_dir']).resolve()
            cache_root = Path(existing['cache_root']).resolve()
            config_file = Path(existing['config_file']).resolve()
        else:
            default_port = max([int(root_cfg.port), *(int(r['port']) for r in raw.values())]) + 1
            while default_port in used_ports:
                default_port += 1
            port = int(body.get('port') or default_port)
            directory = (root / 'machines' / name).resolve()
            cache_root = (directory / 'gpu_downloads').resolve()
            config_file = (directory / 'config.local.json').resolve()

        if not 1024 <= port < 65536:
            raise ValueError('本地服务端口须在 1024–65535 之间')
        if port in used_ports:
            raise ValueError(f'端口 {port} 已被其他机器工作空间占用')

        directory.mkdir(parents=True, exist_ok=True)
        selected = Config(directory, cache_root, config.web_root, port, config_file)
        settings_patch = body.get('local_settings')
        if settings_patch is None:
            settings_patch = {k: v for k, v in body.items() if k not in {'label', 'note', 'port', 'create_only', 'colab'}}
        if not isinstance(settings_patch, dict):
            raise ValueError('local_settings 必须为 JSON 对象')
        colab_meta = existing.get('colab') if existing else None
        if 'colab' in body:
            colab_meta = None if body['colab'] is None else _validate_colab_meta(body['colab'])
        if not existing and 'ssh_alias' not in settings_patch:
            settings_patch = {'ssh_alias': name, **settings_patch}
        if settings_patch or not config_file.exists():
            selected.save_local_settings(settings_patch)

        entry = {
            'data_dir': str(directory),
            'cache_root': str(cache_root),
            'port': port,
            'config_file': str(config_file),
        }
        label = str(body.get('label', existing.get('label', '') if existing else '')).strip()
        note = str(body.get('note', existing.get('note', '') if existing else '')).strip()
        if label:
            entry['label'] = label
        if note:
            entry['note'] = note
        if isinstance(colab_meta, dict):
            entry['colab'] = colab_meta
        raw[name] = entry
        _write_json_atomic(root / 'machines.json', raw)
        return _machine_detail(name, selected, root, config.data_dir, entry)


def remove_machine(config: Config, name: str) -> dict:
    with _REGISTRY_LOCK:
        root, raw = _read_raw_machines(config)
        if name not in raw:
            raise ValueError('Unknown machine: ' + name)
        row = raw[name]
        if Path(row['data_dir']).resolve() == root.resolve():
            raise PermissionError('主工作空间不可移除，可直接修改其连接设置')
        selected = Config(Path(row['data_dir']), Path(row['cache_root']), config.web_root,
                          int(row['port']), Path(row['config_file']))
        try:
            stop_service(selected)
        except Exception:
            pass
        del raw[name]
        _write_json_atomic(root / 'machines.json', raw)
        return {'removed': name, 'names': list(raw)}


def workbench_mode(config: Config) -> dict:
    root = fleet_root(config)
    path = root / 'workbench-mode.json'
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(saved, dict) and isinstance(saved.get('modes'), list) and saved['modes']:
                modes = saved['modes']
                current = saved.get('current')
                if not any(m.get('id') == current for m in modes):
                    current = modes[0]['id']
                return {'current': current, 'modes': modes}
        except (OSError, ValueError, TypeError):
            pass
    return {'current': 'posttrain', 'modes': DEFAULT_MODES}


def save_workbench_mode(config: Config, body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError('请求体必须为 JSON 对象')
    state = workbench_mode(config)
    modes = body.get('modes', state['modes'])
    if not isinstance(modes, list) or not modes:
        raise ValueError('至少保留一种实验模式')
    normalized = []
    seen = set()
    for item in modes:
        if not isinstance(item, dict):
            raise ValueError('模式定义必须为对象')
        mode_id = str(item.get('id') or '').strip()
        label = str(item.get('label') or '').strip()
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,40}', mode_id) or not label:
            raise ValueError('模式 ID 与名称不能为空')
        if mode_id in seen:
            raise ValueError(f'重复的模式 ID：{mode_id}')
        seen.add(mode_id)
        pages = [p for p in (item.get('pages') or []) if p in VALID_PAGES]
        if 'home' not in pages:
            pages.insert(0, 'home')
        if 'monitor' not in pages:
            pages.append('monitor')
        focus = item.get('monitor_focus') if item.get('monitor_focus') in {'curve', 'timeline'} else 'curve'
        normalized.append({
            'id': mode_id,
            'label': label,
            'description': str(item.get('description') or '').strip(),
            'pages': pages,
            'monitor_focus': focus,
            'default_metric': str(item.get('default_metric') or ('val_ppl' if focus == 'curve' else 'loss')).strip(),
            'default_axis': str(item.get('default_axis') or ('tokens' if focus == 'curve' else 'step')).strip(),
        })
    current = str(body.get('current') or state['current']).strip()
    if current not in seen:
        current = normalized[0]['id']
    result = {'current': current, 'modes': normalized}
    _write_json_atomic(fleet_root(config) / 'workbench-mode.json', result)
    return result


def fleet_notifications(config: Config) -> list[dict]:
    from .auto_heal import load_config as load_heal_config
    heal_cfg = load_heal_config(config)
    suppress_failures = bool(heal_cfg.get('enabled') and heal_cfg.get('suppress_failure_notifications'))
    machines = profiles(config) or {'': config}
    items = []
    for name, workspace in machines.items():
        db_path = workspace.data_dir / 'app.sqlite3'
        if not db_path.is_file():
            continue
        try:
            docs = read_documents(db_path, ('notifications',), timeout=0.05).get('notifications', {})
        except (OSError, ValueError):
            continue
        for item in docs.values():
            if not isinstance(item, dict) or not item.get('id') or item.get('dismissed'):
                continue
            if suppress_failures and item.get('source') != 'auto_heal':
                title = str(item.get('title') or '')
                if '失败' in title or 'failed' in title.lower():
                    continue
            composite = f"{name}:{item['id']}" if name else item['id']
            items.append({**item, 'notification_id': item['id'], 'id': composite, 'machine': name or None})
    items.sort(key=lambda row: row.get('created_at') or 0, reverse=True)
    return items


def warm_secondary_services(config: Config) -> None:
    """Serially ensure configured secondary machine services are running so fleet views stay fresh."""
    from .platform_runtime import service_status
    root = fleet_root(config)
    if config.data_dir.resolve() != root.resolve():
        return
    machines = profiles(config)
    if len(machines) <= 1:
        return
    for name, profile in machines.items():
        if profile.data_dir.resolve() == root.resolve():
            continue
        try:
            if not profile.configured:
                continue
            if service_status(profile) is None:
                start_service(profile, timeout=20)
        except Exception:
            continue


def mark_fleet_notification_read(config: Config, machine: str | None, notification_id: str) -> dict:
    machines = profiles(config)
    selected = machines.get(machine) if machine else config
    if selected is None:
        raise ValueError('Unknown machine: ' + str(machine))
    store = Store(selected.data_dir / 'app.sqlite3')
    notice = store.get('notifications', notification_id)
    if not notice:
        raise KeyError(notification_id)
    notice['read'] = True
    return store.put('notifications', notification_id, notice)


def delete_fleet_notification(config: Config, machine: str | None, notification_id: str) -> dict:
    machines = profiles(config)
    selected = machines.get(machine) if machine else config
    if selected is None:
        raise ValueError('Unknown machine: ' + str(machine))
    store = Store(selected.data_dir / 'app.sqlite3')
    notice = store.get('notifications', notification_id)
    if notice:
        notice['dismissed'] = True
        notice['read'] = True
        notice['delivered'] = True
        store.put('notifications', notification_id, notice)
    return {'deleted': True, 'machine': machine, 'notification_id': notification_id}


def clear_fleet_notifications(config: Config) -> dict:
    machines = profiles(config) or {'': config}
    removed = 0
    for workspace in machines.values():
        db_path = workspace.data_dir / 'app.sqlite3'
        if not db_path.is_file():
            continue
        store = Store(db_path)
        for item in store.list('notifications'):
            nid = item.get('id')
            if nid and not item.get('dismissed'):
                item['dismissed'] = True
                item['read'] = True
                item['delivered'] = True
                store.put('notifications', nid, item)
                removed += 1
    return {'cleared': removed}


def fleet_history(config: Config) -> list[dict]:
    machines = profiles(config)
    if not machines:
        db_path = config.data_dir / 'app.sqlite3'
        if not db_path.is_file():
            return []
        docs = read_documents(db_path, ('history',), timeout=0.05).get('history', {})
        return [h for h in docs.values() if isinstance(h, dict) and h.get('visibility') not in {'removed', 'tracking'}]
    current_name = next((name for name, item in machines.items() if item.data_dir.resolve() == config.data_dir.resolve()), '')
    result = []
    for name, workspace in machines.items():
        db_path = workspace.data_dir / 'app.sqlite3'
        if not db_path.is_file():
            continue
        try:
            docs = read_documents(db_path, ('history',), timeout=0.05).get('history', {})
        except (OSError, ValueError):
            continue
        for item in docs.values():
            if not isinstance(item, dict) or item.get('visibility') in {'removed', 'tracking'}:
                continue
            raw_id = item.get('id')
            if not raw_id:
                continue
            same = name == current_name
            composite_id = raw_id if same else f'{name}:{raw_id}'
            base_name = item.get('name') or item.get('display_name') or raw_id
            result.append({
                **item,
                'history_id': raw_id,
                'id': composite_id,
                'machine': name,
                'name': base_name if same else f'[{name}] {base_name}',
                'display_name': base_name if same else f'[{name}] {base_name}',
            })
    return result


def smi(config):
    settings = config.local_settings
    argv = ['nvidia-smi']
    if settings['connection_mode'] == 'ssh':
        argv = ssh_prefix(settings, 8) + ['nvidia-smi']
    try:
        result = subprocess.run(argv, capture_output=True, text=True, errors='replace', timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(502, str(exc)) from exc
    if result.returncode:
        raise HTTPException(502, result.stderr.strip() or 'nvidia-smi failed')
    return {'machine': settings['ssh_alias'], 'output': result.stdout}


def forward(selected, method, path, body):
    url = start_service(selected)['url']
    client = Client(url)
    client.connect()
    req = HTTPRequest(url + path, data=body or None, method=method,
                      headers={'Origin': url, 'Content-Type': 'application/json'})
    try:
        upstream = client.opener.open(req, timeout=180)
    except HTTPError as exc:
        upstream = exc

    def chunks():
        with upstream:
            while chunk := upstream.read(65536):
                yield chunk

    headers = {key: val for key, val in upstream.headers.items()
               if key.lower() in {'content-type', 'content-disposition', 'x-experiment-warnings'}}
    return StreamingResponse(chunks(), status_code=upstream.status, headers=headers)


def router(config):
    from .fleet import Fleet, move_queued_runs
    routes = APIRouter()
    fleet = Fleet(config)
    routes.add_api_route('/api/fleet', fleet.cached_snapshot, methods=['GET'])
    routes.add_api_route('/api/fleet', fleet.snapshot, methods=['POST'])
    routes.add_api_route('/api/fleet/monitor', fleet.monitor_overview, methods=['GET'])

    @routes.post('/api/fleet/queue/move')
    def move_queue_items(body: dict):
        return move_queued_runs(config, body)

    @routes.get('/api/machines')
    def choices():
        return machine_inventory(config)

    @routes.get('/api/machines/{name}/settings')
    def read_machine(name: str):
        try:
            return get_machine_settings(config, name)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @routes.put('/api/machines/{name}')
    def upsert_machine(name: str, body: dict):
        try:
            return save_machine(config, name, body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.delete('/api/machines/{name}')
    def delete_machine(name: str):
        try:
            return remove_machine(config, name)
        except PermissionError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @routes.get('/api/workbench/mode')
    def read_mode():
        return workbench_mode(config)

    @routes.put('/api/workbench/mode')
    def update_mode(body: dict):
        try:
            return save_workbench_mode(config, body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.get('/api/fleet/notifications')
    def read_fleet_notifications():
        return fleet_notifications(config)

    @routes.post('/api/fleet/notifications/read')
    def read_one_fleet_notification(body: dict):
        raw_id = str(body.get('notification_id') or body.get('id') or '')
        machine = body.get('machine')
        if not machine and ':' in raw_id:
            machine, raw_id = raw_id.split(':', 1)
        if not raw_id:
            raise HTTPException(422, '缺少提醒 ID')
        try:
            return mark_fleet_notification_read(config, machine, raw_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, '提醒不存在') from exc

    @routes.post('/api/fleet/notifications/delete')
    def delete_one_fleet_notification(body: dict):
        raw_id = str(body.get('notification_id') or body.get('id') or '')
        machine = body.get('machine')
        if not machine and ':' in raw_id:
            machine, raw_id = raw_id.split(':', 1)
        if not raw_id:
            raise HTTPException(422, '缺少提醒 ID')
        try:
            return delete_fleet_notification(config, machine, raw_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @routes.post('/api/fleet/notifications/clear')
    def clear_all_fleet_notifications(body: dict = {}):
        return clear_fleet_notifications(config)

    @routes.get('/api/fleet/history')
    def read_fleet_history():
        return fleet_history(config)

    @routes.post('/api/monitor/smi')
    def gpu_status():
        return smi(config)

    @routes.api_route('/api/machines/{name}/api/{path:path}', methods=['GET', 'POST', 'PATCH', 'PUT', 'DELETE'])
    async def machine_request(name: str, path: str, request: Request):
        parts = path.split('/')
        if parts[0] in {'machines', 'desktop'} or any(part in {'', '.', '..'} for part in parts):
            raise HTTPException(404)
        try:
            selected = target(config, name)
            raw = request.scope['raw_path'].split(b'/api/', 2)[-1].decode('ascii')
            query = request.scope['query_string'].decode('ascii')
            return await run_in_threadpool(forward, selected, request.method,
                                           '/api/' + raw + ('?' + query if query else ''), await request.body())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, RuntimeError) as exc:
            raise HTTPException(502, str(exc)) from exc

    return routes
