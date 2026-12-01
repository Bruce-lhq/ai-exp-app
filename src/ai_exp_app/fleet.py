"""Read-only, bounded snapshots across independent GPU hosts."""
import copy
import csv
import shlex
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from fastapi import HTTPException

from .client import APIError, Client
from .db import read_documents
from .machines import _read_raw_machines, fleet_root, profiles
from .transport.ssh import ssh_prefix

DEVICE_QUERY = ['nvidia-smi', '--query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total',
                '--format=csv,noheader,nounits']
PROCESS_QUERY = ['nvidia-smi', '--query-compute-apps=gpu_uuid,pid', '--format=csv,noheader,nounits']
SEPARATOR = '__AI_EXP_PROCESS_LIST__'
ACTIVE_STATUSES = {'running', 'starting', 'external_running'}


def number(value):
    return int(value) if value.isdigit() else None


def parse(devices, processes):
    pids = {}
    for row in csv.reader(processes.splitlines(), skipinitialspace=True):
        if len(row) != 2 or not row[1].strip().isdigit():
            raise ValueError('无法识别 GPU 进程清单')
        pids.setdefault(row[0].strip(), set()).add(int(row[1]))
    cards = []
    for row in csv.reader(devices.splitlines(), skipinitialspace=True):
        idx, uuid, model, util, used, total = [field.strip() for field in row]
        cards.append(dict(index=int(idx), model=model, utilization=number(util), used=number(used),
                          total=number(total), processes=len(pids.get(uuid, ()))))
    if set(pids) - {r[1].strip() for r in csv.reader(devices.splitlines(), skipinitialspace=True)}:
        raise ValueError('进程设备标识与物理卡未匹配')
    return sorted(cards, key=lambda card: card['index'])


def capture(argv):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors='replace', timeout=15)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[-500:] or 'GPU 查询失败')
    return result.stdout


def probe(config):
    settings = config.local_settings
    if settings['connection_mode'] == 'local':
        return parse(capture(DEVICE_QUERY), capture(PROCESS_QUERY))
    command = shlex.join(DEVICE_QUERY) + ' && echo ' + SEPARATOR + ' && ' + shlex.join(PROCESS_QUERY)
    raw = capture(ssh_prefix(settings, 8) + [command])
    devices, processes = raw.split(SEPARATOR + '\n', 1)
    return parse(devices, processes)


def _same_gpu_eval_enabled(run: dict) -> bool:
    if isinstance(run.get('same_gpu_eval'), dict) and run['same_gpu_eval'].get('enabled'):
        return True
    runtime = ((run.get('project') or {}).get('integration') or {}).get('runtime') or {}
    spec = runtime.get('same_gpu_eval')
    return isinstance(spec, dict) and spec.get('mode') not in {None, 'serial', 'off', False}


def _snapshot_reported_ids(snapshot_doc: dict) -> tuple[set | None, float | int | None]:
    snap_at = snapshot_doc.get('snapshot_at')
    snap_usable = (
        snapshot_doc.get('complete') is not False
        and (snapshot_doc.get('connection') or {}).get('connected') is not False
        and (snap_at is not None or isinstance(snapshot_doc.get('runs'), (list, dict)))
    )
    if not snap_usable:
        return None, snap_at
    raw_runs = snapshot_doc.get('runs') or []
    if isinstance(raw_runs, dict):
        raw_runs = list(raw_runs.values())
    return {r.get('run_id') or r.get('id') for r in raw_runs if isinstance(r, dict)}, snap_at


def _is_active_or_queued_visible(
    item: dict,
    run_id: str | None,
    hb_states: dict | None,
    hb_checked: float | int | None,
    reported_ids: set | None,
    snap_at: float | int | None,
) -> bool:
    if hb_states is not None:
        if run_id not in hb_states:
            return False
        if isinstance(hb_checked, (int, float)) and (not isinstance(snap_at, (int, float)) or hb_checked >= snap_at):
            return True
    if reported_ids is not None and run_id not in reported_ids:
        run_ts = max(
            (t for t in (item.get('attempt_started_at'), item.get('created_at')) if isinstance(t, (int, float))),
            default=None,
        )
        if not (isinstance(snap_at, (int, float)) and run_ts is not None and run_ts > snap_at):
            return False
    return True


_PEER_CACHE: dict = {'at': 0.0, 'root': None, 'runs': []}
_PEER_CACHE_TTL = 15.0


def load_fleet_completed_runs(config) -> list[tuple[str, dict]]:
    """Read completed runs across all registered machines (15s TTL cache, local SQLite only)."""
    try:
        root = str(fleet_root(config))
    except Exception:
        return []
    now = time.monotonic()
    if _PEER_CACHE['root'] == root and now - _PEER_CACHE['at'] < _PEER_CACHE_TTL:
        return _PEER_CACHE['runs']
    collected: list[tuple[str, dict]] = []
    try:
        machines = profiles(config) or {}
    except Exception:
        return []
    for name, cfg in machines.items():
        data_dir = getattr(cfg, 'data_dir', None)
        if not isinstance(data_dir, Path):
            continue
        db_path = data_dir / 'app.sqlite3'
        if not db_path.is_file():
            continue
        try:
            docs = read_documents(db_path, ('runs',), timeout=0.05)
        except (OSError, ValueError):
            continue
        for item in (docs.get('runs') or {}).values():
            if not isinstance(item, dict) or item.get('status') != 'completed':
                continue
            collected.append((name, {
                'id': item.get('id') or item.get('run_id'),
                'status': 'completed',
                'project_id': item.get('project_id'),
                'gpu_ids': item.get('gpu_ids'),
                'parameters': item.get('parameters'),
                'snapshot': item.get('snapshot'),
                'attempt_started_at': item.get('attempt_started_at'),
                'started_at': item.get('started_at'),
                'ended_at': item.get('ended_at'),
                'milestones': item.get('milestones'),
                'progress_timing': item.get('progress_timing'),
            }))
    _PEER_CACHE.update(at=now, root=root, runs=collected)
    return collected


def local_summary(config, meta=None, *, machine_name: str = '', matrix_labels: dict | None = None, peer_runs: list | None = None) -> dict:
    meta = meta or {}
    summary = {
        'label': str(meta.get('label') or ''),
        'note': str(meta.get('note') or ''),
        'colab': meta.get('colab') if isinstance(meta.get('colab'), dict) else None,
        'configured': bool(getattr(config, 'configured', True)),
        'active_runs': [],
        'queued_count': 0,
        'failed_count': 0,
        'queue_paused': False,
        'scheduler_fresh': False,
        'scheduler_checked_at': None,
    }
    data_dir = getattr(config, 'data_dir', None)
    if not isinstance(data_dir, Path):
        return summary
    db_path = data_dir / 'app.sqlite3'
    if not db_path.is_file():
        return summary
    try:
        docs = read_documents(db_path, ('runs', 'system', 'notifications'), timeout=0.05)
    except (OSError, ValueError):
        return summary
    runs_map = docs.get('runs') or {}
    system_map = docs.get('system') or {}
    notifications_map = docs.get('notifications') or {}
    heartbeat = system_map.get('scheduler_heartbeat') or {}
    hb_states = heartbeat.get('states') if isinstance(heartbeat.get('states'), dict) else None
    snapshot_doc = system_map.get('monitor_snapshot') or {}
    now = time.time()
    hb_checked = heartbeat.get('checked_at')
    snap_at = snapshot_doc.get('snapshot_at')
    hb_fresh = bool(heartbeat.get('connected') and isinstance(hb_checked, (int, float)) and 0 <= now - hb_checked <= 120)
    snap_fresh = bool((snapshot_doc.get('connection') or {}).get('connected') and isinstance(snap_at, (int, float)) and 0 <= now - snap_at <= 120)
    scheduler_fresh = hb_fresh or snap_fresh
    checked_candidates = [t for t in (hb_checked, snap_at) if isinstance(t, (int, float))]
    scheduler_checked_at = max(checked_candidates) if checked_candidates else None
    reported_ids, snap_at = _snapshot_reported_ids(snapshot_doc)
    active_runs = []
    queued_count = 0
    failed_count = 0
    labels_map = matrix_labels or {}
    for item in runs_map.values():
        if not isinstance(item, dict) or item.get('monitor_hidden'):
            continue
        run_id = item.get('id')
        status = item.get('status')
        if not item.get('external') and status in {'running', 'starting', 'stopping', 'queued'}:
            if not _is_active_or_queued_visible(item, run_id, hb_states, hb_checked, reported_ids, snap_at):
                continue
        if status in ACTIVE_STATUSES:
            from .runs.monitor import with_history_eta
            peers = peer_runs if peer_runs is not None else load_fleet_completed_runs(config)
            enriched = with_history_eta(item, runs_map.values(), peer_runs=peers, machine_name=machine_name)
            ml = labels_map.get((machine_name, run_id)) or {}
            active_runs.append({
                'id': run_id,
                'display_name': enriched.get('display_name') or run_id,
                'matrix_label': ml.get('label') or '',
                'matrix_cell': ml.get('cell'),
                'status': status,
                'gpu_ids': enriched.get('gpu_ids') or [],
                'progress': enriched.get('progress') or '',
                'remaining': enriched.get('remaining') or '',
                'progress_timing': enriched.get('progress_timing'),
                'attempt_started_at': enriched.get('attempt_started_at'),
                'same_gpu_eval': _same_gpu_eval_enabled(enriched),
                'external': bool(enriched.get('external')),
                'adopted': bool(enriched.get('adopted')),
            })
        elif status == 'queued':
            queued_count += 1
    try:
        from .auto_heal import load_config as load_heal_config
        heal_cfg = load_heal_config(config)
        suppress_failures = bool(heal_cfg.get('enabled') and heal_cfg.get('suppress_failure_notifications'))
    except Exception:
        suppress_failures = False
    for notice in notifications_map.values():
        if not isinstance(notice, dict) or notice.get('dismissed') or notice.get('read'):
            continue
        title = str(notice.get('title') or '')
        if '失败' in title or 'failed' in title.lower():
            if suppress_failures and notice.get('source') != 'auto_heal':
                continue
            failed_count += 1
    queue_doc = system_map.get('queue') or (system_map.get('monitor_snapshot') or {}).get('queue') or {}
    summary.update(
        active_runs=active_runs,
        queued_count=queued_count,
        failed_count=failed_count,
        queue_paused=bool(queue_doc.get('paused')),
        scheduler_fresh=scheduler_fresh,
        scheduler_checked_at=scheduler_checked_at,
    )
    return summary


class Fleet:
    def __init__(self, config):
        self.config = config
        self.lock = Lock()
        self.last = {}
        self.result = None
        self.expires = 0

    def _raw_meta(self) -> dict:
        if self.config is None or not hasattr(self.config, 'data_dir'):
            return {}
        try:
            _, raw = _read_raw_machines(self.config)
            return raw
        except (OSError, ValueError):
            return {}

    def _matrix_labels(self) -> dict:
        if self.config is None or not hasattr(self.config, 'data_dir'):
            return {}
        try:
            from .analysis.matrix_naming import matrix_labels_by_run
            return matrix_labels_by_run(self.config)
        except Exception:
            return {}

    def cached_snapshot(self):
        with self.lock:
            labels = self._matrix_labels()
            if self.result is not None:
                machines = profiles(self.config) or {self.config.local_settings['ssh_alias']: self.config}
                raw_meta = self._raw_meta()
                refreshed = []
                for row in self.result['machines']:
                    cfg = machines.get(row['name'])
                    extra = local_summary(cfg, raw_meta.get(row['name']), machine_name=row['name'], matrix_labels=labels) if cfg else {}
                    refreshed.append({**row, **extra})
                return {'machines': refreshed, 'cached': time.monotonic() >= self.expires}
            machines = profiles(self.config) or {self.config.local_settings['ssh_alias']: self.config}
            raw_meta = self._raw_meta()
            rows = []
            for name, cfg in machines.items():
                key = (name, str(cfg.config_file), cfg.local_settings.get('ssh_alias'))
                prior = self.last.get(key, dict(cards=[], sampled_at=None))
                rows.append({
                    'name': name,
                    'error': None,
                    **prior,
                    **local_summary(cfg, raw_meta.get(name), machine_name=name, matrix_labels=labels),
                })
            return {'machines': rows, 'cached': True}

    def snapshot(self):
        with self.lock:
            if self.result and time.monotonic() < self.expires:
                return self.result
            machines = profiles(self.config) or {self.config.local_settings['ssh_alias']: self.config}
            raw_meta = self._raw_meta()
            labels = self._matrix_labels()

            def read(item):
                name, cfg = item
                key = (name, str(cfg.config_file))
                extra = local_summary(cfg, raw_meta.get(name), machine_name=name, matrix_labels=labels)
                try:
                    key = (*key, cfg.local_settings['ssh_alias'])
                    cards = probe(cfg)
                    value = dict(cards=cards, sampled_at=time.time())
                    self.last[key] = value
                    return dict(name=name, error=None, **value, **extra)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    return dict(name=name, error=str(exc), **self.last.get(key, dict(cards=[], sampled_at=None)), **extra)

            with ThreadPoolExecutor(max_workers=min(8, max(1, len(machines)))) as pool:
                self.result = {'machines': list(pool.map(read, machines.items()))}
            self.expires = time.monotonic() + 3
            return self.result

    def monitor_overview(self):
        """Aggregate running experiments, queues and recent failures across all registered servers."""
        machines = profiles(self.config) or {self.config.local_settings['ssh_alias']: self.config}
        raw_meta = self._raw_meta()
        labels = self._matrix_labels()
        running_all = []
        queues_all = []
        failures_all = []
        machine_rows = []
        for name, cfg in machines.items():
            summary = local_summary(cfg, raw_meta.get(name), machine_name=name, matrix_labels=labels)
            for run in summary['active_runs']:
                running_all.append({**run, 'machine': name})

            queued_runs = []
            failed_runs_count = 0
            queue_paused = summary['queue_paused']
            queue_revision = 0
            data_dir = getattr(cfg, 'data_dir', None)
            if isinstance(data_dir, Path) and (data_dir / 'app.sqlite3').is_file():
                try:
                    docs = read_documents(data_dir / 'app.sqlite3', ('runs', 'system'), timeout=0.05)
                except (OSError, ValueError):
                    docs = {}
                runs_map = docs.get('runs') or {}
                system_map = docs.get('system') or {}
                snap_doc = system_map.get('monitor_snapshot') or {}
                queue_doc = system_map.get('queue') or snap_doc.get('queue') or {}
                queue_paused = bool(queue_doc.get('paused', queue_paused))
                queue_revision = int(queue_doc.get('revision') or 0)
                heartbeat = system_map.get('scheduler_heartbeat') or {}
                hb_states = heartbeat.get('states') if isinstance(heartbeat.get('states'), dict) else None
                hb_checked = heartbeat.get('checked_at')
                reported_ids, snap_at = _snapshot_reported_ids(snap_doc)
                ordered_ids = [r.get('id') if isinstance(r, dict) else r for r in (queue_doc.get('runs') or [])]
                seen_q = set()
                for rid in ordered_ids:
                    item = runs_map.get(rid)
                    if not isinstance(item, dict) or item.get('status') != 'queued' or item.get('monitor_hidden'):
                        continue
                    if not _is_active_or_queued_visible(item, rid, hb_states, hb_checked, reported_ids, snap_at):
                        continue
                    seen_q.add(rid)
                    ml = labels.get((name, rid)) or {}
                    queued_runs.append({
                        'id': rid,
                        'machine': name,
                        'display_name': item.get('display_name') or rid,
                        'matrix_label': ml.get('label') or '',
                        'matrix_cell': ml.get('cell'),
                        'gpu_count': (item.get('parameters') or {}).get('runtime', {}).get('gpu_count') or item.get('gpu_count') or 1,
                        'edit': item.get('edit'),
                    })
                for rid, item in runs_map.items():
                    if not isinstance(item, dict) or item.get('monitor_hidden'):
                        continue
                    status = item.get('status')
                    if status == 'failed':
                        failed_runs_count += 1
                        ml = labels.get((name, rid)) or {}
                        failures_all.append({
                            'id': rid,
                            'run_id': rid,
                            'machine': name,
                            'display_name': item.get('display_name') or rid,
                            'matrix_label': ml.get('label') or '',
                            'matrix_cell': ml.get('cell'),
                            'project_id': item.get('project_id'),
                            'status': status,
                            'gpu_ids': item.get('gpu_ids') or [],
                            'gpu_count': (item.get('parameters') or {}).get('runtime', {}).get('gpu_count') or item.get('gpu_count') or 1,
                            'error': item.get('error') or '',
                            'exit_code': item.get('exit_code'),
                            'ended_at': item.get('ended_at') or item.get('updated_at') or item.get('created_at'),
                            'remote_path': item.get('remote_path'),
                        })
                        continue
                    if rid in seen_q or status != 'queued':
                        continue
                    if not _is_active_or_queued_visible(item, rid, hb_states, hb_checked, reported_ids, snap_at):
                        continue
                    ml = labels.get((name, rid)) or {}
                    queued_runs.append({
                        'id': rid,
                        'machine': name,
                        'display_name': item.get('display_name') or rid,
                        'matrix_label': ml.get('label') or '',
                        'matrix_cell': ml.get('cell'),
                        'gpu_count': (item.get('parameters') or {}).get('runtime', {}).get('gpu_count') or item.get('gpu_count') or 1,
                        'edit': item.get('edit'),
                    })
            queues_all.append({
                'machine': name,
                'label': summary['label'] or name,
                'paused': queue_paused,
                'revision': queue_revision,
                'runs': queued_runs,
            })
            machine_rows.append({
                'name': name,
                'label': summary['label'] or name,
                'note': summary['note'],
                'colab': summary.get('colab'),
                'scheduler_fresh': summary['scheduler_fresh'],
                'scheduler_checked_at': summary['scheduler_checked_at'],
                'running_count': len(summary['active_runs']),
                'queued_count': len(queued_runs),
                'failed_count': failed_runs_count,
            })
        failures_all.sort(key=lambda row: row.get('ended_at') or 0, reverse=True)
        return {
            'running': running_all,
            'queues': queues_all,
            'recent_failures': failures_all[:30],
            'machines': machine_rows,
        }


def _machine_client(profile) -> Client:
    from .platform_runtime import start_service
    return Client(start_service(profile)['url'])


def _load_matrix_targets(config) -> dict[str, dict]:
    try:
        db_path = fleet_root(config) / 'app.sqlite3'
        if not db_path.is_file():
            return {}
        docs = read_documents(db_path, ('matrix_target',), timeout=0.05)
        targets = docs.get('matrix_target') or {}
        return {
            row['machine']: row
            for row in targets.values()
            if isinstance(row, dict) and row.get('machine')
        }
    except (OSError, ValueError):
        return {}


def _resolve_target_project(
    source_run: dict,
    source_machine: str,
    target_machine: str,
    src_projects: list[dict],
    dest_projects: list[dict],
    matrix_targets: dict[str, dict],
    explicit_project_id: str | None = None,
) -> str:
    dest_by_id = {p['id']: p for p in dest_projects if isinstance(p, dict) and p.get('id')}
    if explicit_project_id:
        if explicit_project_id in dest_by_id:
            return explicit_project_id
        raise HTTPException(422, f'目标服务器 {target_machine} 上不存在项目 {explicit_project_id}')

    src_pid = source_run.get('project_id')
    src_mt = matrix_targets.get(source_machine)
    dst_mt = matrix_targets.get(target_machine)
    if src_mt and dst_mt:
        src_known = {src_mt.get('project_id'), *(src_mt.get('previous_projects') or [])}
        dst_pid = dst_mt.get('project_id')
        if src_pid and src_pid in src_known and dst_pid in dest_by_id:
            return dst_pid

    if src_pid and src_pid in dest_by_id:
        return src_pid

    src_name = (source_run.get('project') or {}).get('name')
    if not src_name and src_pid:
        src_match = next((p for p in src_projects if isinstance(p, dict) and p.get('id') == src_pid), None)
        src_name = src_match.get('name') if src_match else None

    if src_name:
        named = [p for p in dest_projects if isinstance(p, dict) and p.get('name') == src_name and p.get('id')]
        if named:
            default_match = next((p for p in named if p.get('is_default')), None)
            return (default_match or named[-1])['id']

    avail = ', '.join(f"{p.get('name', '?')}({p.get('id', '?')})" for p in dest_projects if isinstance(p, dict))
    raise HTTPException(
        422,
        f"目标服务器 {target_machine} 上未找到匹配项目（来源：{src_name or src_pid or '未知'}；可用：{avail or '无'}）",
    )


def _as_http_exception(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, APIError):
        status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 600 else 502
        return HTTPException(status, exc.detail)
    return HTTPException(502, str(exc))


def _format_validation_errors(errors) -> str:
    if isinstance(errors, str):
        return errors
    if isinstance(errors, dict):
        return '；'.join(f'{k}: {v}' for k, v in errors.items())
    if isinstance(errors, list):
        return '；'.join(str(item) for item in errors)
    return str(errors)


def move_queued_runs(config, body: dict) -> dict:
    """Move one or more queued runs from source_machine's queue to target_machine's queue."""
    if not isinstance(body, dict):
        raise HTTPException(422, '请求体必须为 JSON 对象')
    source_machine = str(body.get('source_machine') or '').strip()
    target_machine = str(body.get('target_machine') or '').strip()
    position = str(body.get('position') or 'tail').strip()
    explicit_project_id = str(body.get('project_id') or '').strip() or None
    raw_gpu_ids = body.get('gpu_ids')
    if raw_gpu_ids is None and body.get('gpu_id') is not None:
        raw_gpu_ids = [body['gpu_id']]
    gpu_ids: list[int] | None = None
    if raw_gpu_ids is not None:
        if (not isinstance(raw_gpu_ids, list) or not raw_gpu_ids
                or any(isinstance(g, bool) or not isinstance(g, int) or g < 0 for g in raw_gpu_ids)):
            raise HTTPException(422, 'gpu_ids 必须是非负整数列表')
        gpu_ids = list(dict.fromkeys(raw_gpu_ids))

    raw_ids = body.get('run_ids')
    if raw_ids is None and body.get('run_id') is not None:
        raw_ids = [body.get('run_id')]
    if not isinstance(raw_ids, list) or not raw_ids or not all(isinstance(r, str) and r.strip() for r in raw_ids):
        raise HTTPException(422, '请提供至少一个待换卡的排队实验 ID')
    run_ids = list(dict.fromkeys(r.strip() for r in raw_ids))

    if position not in {'tail', 'head'}:
        raise HTTPException(422, 'position 仅支持 tail 或 head')
    if not source_machine or not target_machine:
        raise HTTPException(422, '必须指定来源服务器和目标服务器')
    if source_machine == target_machine:
        raise HTTPException(422, '目标服务器不能与当前服务器相同')

    machines = profiles(config)
    if source_machine not in machines:
        raise HTTPException(422, f'未知来源服务器：{source_machine}')
    if target_machine not in machines:
        raise HTTPException(422, f'未知目标服务器：{target_machine}')

    try:
        source_client = _machine_client(machines[source_machine])
        target_client = _machine_client(machines[target_machine])
        src_projects = source_client.get('/api/projects')
        dest_projects = target_client.get('/api/projects')
    except Exception as exc:
        raise _as_http_exception(exc) from exc

    matrix_targets = _load_matrix_targets(config)
    moved: list[dict] = []
    failed: list[dict] = []
    single = len(run_ids) == 1

    for run_id in run_ids:
        try:
            source_run = source_client.get('/api/runs/' + quote(run_id, safe=''))
            if source_run.get('external'):
                raise HTTPException(409, '终端启动的外部实验不支持换卡')
            if source_run.get('status') != 'queued':
                raise HTTPException(409, '实验已启动或不在等待队列中，无法换卡')
            if source_run.get('edit'):
                raise HTTPException(409, '该排队任务正在编辑中，请先保存或取消修改再换卡')
            parameters = copy.deepcopy(source_run.get('parameters') or {})
            if source_run.get('resume') or parameters.get('resume'):
                raise HTTPException(422, '续跑任务依赖原服务器上的 checkpoint 路径，不能直接换卡')
            if 'training' not in parameters:
                parameters = {'training': parameters, 'runtime': {'gpu_count': source_run.get('gpu_count') or 1}}

            target_project_id = _resolve_target_project(
                source_run,
                source_machine,
                target_machine,
                src_projects if isinstance(src_projects, list) else [],
                dest_projects if isinstance(dest_projects, list) else [],
                matrix_targets,
                explicit_project_id=explicit_project_id,
            )

            code = None
            raw_code = source_run.get('code')
            if isinstance(raw_code, dict) and raw_code.get('kind'):
                code = {'kind': raw_code['kind'], 'ref': raw_code.get('ref')}

            display_name = source_run.get('display_name') or run_id

            # 1. Pre-validate on target machine before touching source queue.
            vbody: dict = {'parameters': parameters}
            if code:
                vbody['code'] = code
            vresult = target_client.post('/api/projects/' + quote(target_project_id, safe='') + '/parameters/validate', vbody)
            if vresult.get('errors'):
                raise HTTPException(422, f"目标服务器参数校验失败：{_format_validation_errors(vresult['errors'])}")
            validated_params = vresult.get('parameters') or parameters

            # 2. Atomically remove from source queue first so a run that just started won't duplicate.
            source_client.request('DELETE', '/api/queue/' + quote(run_id, safe=''))

            # 3. Submit to target queue.
            req_id = str(uuid.uuid4())
            submit_body: dict = {
                'project_id': target_project_id,
                'parameters': validated_params,
                'mode': 'queue',
                'display_name': display_name,
                'request_id': req_id,
            }
            if code:
                submit_body['code'] = code
            try:
                created = target_client.post('/api/runs', submit_body)
            except Exception as exc:
                http_exc = _as_http_exception(exc)
                raise HTTPException(
                    http_exc.status_code,
                    f"已从 {source_machine} 移出队列，但提交到 {target_machine} 失败（request_id={req_id}）：{http_exc.detail}",
                ) from exc

            # 4. Hide the stopped source monitor record (best-effort) so it doesn't clutter the source monitor.
            try:
                source_client.post('/api/runs/' + quote(run_id, safe='') + '/remove', {'confirmed': True})
            except Exception:
                pass

            new_run_id = created.get('run_id') or created.get('id') or req_id
            final_status = created.get('status') or 'queued'
            started_gpus = created.get('gpu_ids')
            if gpu_ids is not None and final_status == 'queued':
                try:
                    started = target_client.post(
                        '/api/queue/' + quote(new_run_id, safe='') + '/start',
                        {'gpu_ids': gpu_ids},
                    )
                    final_status = started.get('status') or 'starting'
                    started_gpus = started.get('gpu_ids') or gpu_ids
                except Exception as exc:
                    http_exc = _as_http_exception(exc)
                    raise HTTPException(
                        http_exc.status_code,
                        f"已迁移到 {target_machine}（run_id={new_run_id}），但指定 GPU {gpu_ids} 并行启动失败：{http_exc.detail}",
                    ) from exc

            moved.append({
                'source_run_id': run_id,
                'target_run_id': new_run_id,
                'request_id': req_id,
                'display_name': display_name,
                'project_id': target_project_id,
                'status': final_status,
                'gpu_ids': started_gpus,
            })
        except Exception as exc:
            http_exc = _as_http_exception(exc)
            if single:
                raise http_exc from exc
            failed.append({
                'source_run_id': run_id,
                'status_code': http_exc.status_code,
                'error': str(http_exc.detail),
            })

    if not moved and failed:
        first = failed[0]
        raise HTTPException(first['status_code'], first['error'])

    if position == 'head' and moved and gpu_ids is None:
        try:
            target_queue = target_client.get('/api/queue')
            current_ids = [
                (item.get('id') if isinstance(item, dict) else item)
                for item in (target_queue.get('runs') or [])
            ]
            moved_ids = [item['target_run_id'] for item in moved if item['target_run_id'] in current_ids]
            if moved_ids:
                moved_set = set(moved_ids)
                reordered = moved_ids + [rid for rid in current_ids if rid not in moved_set]
                if reordered != current_ids:
                    target_client.request(
                        'PUT',
                        '/api/queue/order',
                        {'run_ids': reordered, 'revision': target_queue.get('revision', 0)},
                    )
        except Exception:
            pass

    return {
        'source_machine': source_machine,
        'target_machine': target_machine,
        'position': position,
        'moved': moved,
        'failed': failed,
        'count': len(moved),
    }
