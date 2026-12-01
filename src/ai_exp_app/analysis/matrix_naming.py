"""Consistent Matrix-aligned run naming and run-to-cell label resolution."""
import math
from collections import defaultdict

from ..db import read_documents
from ..machines import fleet_root, profiles

DEFAULT_PARAM_NAMES = {'', 'default', '默认配置'}


def format_lr(value) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(num) or num <= 0:
        return str(value)
    # Compact scientific notation like 3e-4, 1e-3, 5e-5 for small LRs; plain g otherwise.
    if num < 0.01 or num >= 1000:
        mantissa, exp = f'{num:.3e}'.split('e', 1)
        mantissa = mantissa.rstrip('0').rstrip('.')
        sign = '-' if exp.startswith('-') else ''
        digits = exp.lstrip('+-').lstrip('0') or '0'
        return f'{mantissa}e{sign}{digits}'
    return f'{num:g}'


def format_matrix_cell_label(cell: dict, *, model_labels: dict | None = None, task_labels: dict | None = None) -> str:
    model_id = str(cell.get('model') or '')
    task_id = str(cell.get('task') or '')
    model = (model_labels or {}).get(model_id, model_id)
    task = (task_labels or {}).get(task_id, task_id)
    scale = str(cell.get('scale') or '')
    param = str(cell.get('param') or '').strip()
    split = str(cell.get('split') or '')
    order = str(cell.get('order') or '')
    seed = cell.get('seed')
    lr = cell.get('lr')

    parts = [model]
    if param and param.lower() not in DEFAULT_PARAM_NAMES:
        parts[0] = f'{model} ({param})'
    if task:
        parts.append(task)
    if scale:
        parts.append(scale)
    if split:
        parts.append(split)
    if order:
        parts.append(order)
    if seed is not None:
        parts.append(f's{seed}')
    if lr is not None:
        parts.append(f'lr={format_lr(lr)}')
    return ' · '.join(p for p in parts if p)


def format_matrix_group_label(rows: list[dict], *, model_labels: dict | None = None, task_labels: dict | None = None) -> str:
    if not rows:
        return ''
    if len(rows) == 1:
        return format_matrix_cell_label(rows[0], model_labels=model_labels, task_labels=task_labels)

    ordered = sorted(rows, key=lambda r: (r.get('position') is None, r.get('position') or 0, r.get('lr') or 0))
    current = next((r for r in ordered if r.get('status') == 'running' or r.get('slot') == 'current'), None)
    completed = sum(1 for r in ordered if r.get('status') == 'completed')
    head = current or ordered[0]
    base_cell = {k: head.get(k) for k in ('model', 'param', 'task', 'scale', 'split', 'order', 'seed')}
    base = format_matrix_cell_label(base_cell, model_labels=model_labels, task_labels=task_labels)
    if current and current.get('lr') is not None:
        idx = (current.get('position') + 1) if isinstance(current.get('position'), int) else min(completed + 1, len(ordered))
        return f'{base} [当前 lr={format_lr(current["lr"])} · {idx}/{len(ordered)}]'
    return f'{base} [{len(ordered)} 试验]'


def matrix_labels_by_run(config) -> dict[tuple[str, str], dict]:
    """Build a read-only (machine, run_id) -> {label, cell, trial_count} map from local SQLite caches."""
    if config is None or not hasattr(config, 'data_dir'):
        return {}
    root = fleet_root(config)
    primary_db = root / 'app.sqlite3'
    model_labels, task_labels = {}, {}
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)

    if primary_db.is_file():
        try:
            docs = read_documents(primary_db, ('matrix_snapshot', 'matrix', 'matrix_trial'), timeout=0.05)
        except (OSError, ValueError):
            docs = {}
        snap = (docs.get('matrix_snapshot') or {}).get('current') or {}
        catalog = snap.get('catalog') or (docs.get('matrix') or {}).get('catalog') or {}
        for m in catalog.get('models') or []:
            if isinstance(m, dict) and m.get('id'):
                model_labels[m['id']] = m.get('label') or m['id']
        for t in catalog.get('tasks') or []:
            if isinstance(t, dict) and t.get('id'):
                task_labels[t['id']] = t.get('label') or t['id']
        for act in catalog.get('activity') or []:
            if isinstance(act, dict) and act.get('machine') and act.get('run_id'):
                grouped[(act['machine'], act['run_id'])].append(act)
        for job in (docs.get('matrix_trial') or {}).values():
            if not isinstance(job, dict) or not job.get('machine') or not isinstance(job.get('cell'), dict):
                continue
            rid = job.get('run_id') or job.get('request_id')
            if rid and not grouped.get((job['machine'], rid)):
                grouped[(job['machine'], rid)].append({**job['cell'], 'machine': job['machine'], 'run_id': rid})

    # Also inspect each machine workspace's locally observed matrix_candidates (covers normal CLI submissions).
    try:
        machines = profiles(config) or {config.local_settings.get('ssh_alias') or 'primary': config}
    except (OSError, ValueError):
        machines = {}
    for machine_name, cfg in machines.items():
        db_path = cfg.data_dir / 'app.sqlite3'
        if not db_path.is_file():
            continue
        try:
            cand_map = read_documents(db_path, ('matrix_candidates',), timeout=0.05).get('matrix_candidates') or {}
        except (OSError, ValueError):
            continue
        for cand in cand_map.values():
            if isinstance(cand, dict) and cand.get('run_id') and not grouped.get((machine_name, cand['run_id'])):
                grouped[(machine_name, cand['run_id'])].append({**cand, 'machine': machine_name})

    result = {}
    for key, rows in grouped.items():
        current = next((r for r in rows if r.get('status') == 'running' or r.get('slot') == 'current'), rows[0])
        cell = {k: current.get(k) for k in ('task', 'model', 'scale', 'param', 'split', 'order', 'seed', 'lr') if current.get(k) is not None}
        result[key] = {
            'label': format_matrix_group_label(rows, model_labels=model_labels, task_labels=task_labels),
            'cell': cell,
            'trial_count': len(rows),
        }
    return result
