"""AI-native compact overview formatters, failure cause extraction, and cross-machine hints."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import quote

from .client import Client
from .db import read_documents
from .machines import profiles
from .platform_runtime import service_status

DEFAULT_BASE_MODEL = 'Llama-3-8B-Instruct'
GENERIC_ERROR_RE = re.compile(
    r'^(?:process\s+exited\s+with\s+code\s+-?\d+|exited\s+with\s+(?:code|status)\s+-?\d+|'
    r'exit\s+code\s+-?\d+|非零退出.*|退出码\s*-?\d+|failed)$',
    re.IGNORECASE,
)
STRONG_ERROR_RE = re.compile(
    r'(?:OutOfMemoryError|CUDA out of memory|CUDA error|NCCL|RuntimeError|FileNotFoundError|'
    r'ModuleNotFoundError|ImportError|ValueError|TypeError|KeyError|IndexError|AssertionError|'
    r'PermissionError|OSError|MemoryError|ZeroDivisionError|TimeoutError|CalledProcessError|'
    r'Traceback \(most recent call last\)|FATAL|CRITICAL|\bERROR\b)',
    re.IGNORECASE,
)
PROGRESS_NOISE_RE = re.compile(r'^\s*(?:\d+%\|.*\|.*|\r|\x1b\[.*)$')


def format_age(ts: float | int | None, now: float | None = None) -> str:
    if not isinstance(ts, (int, float)):
        return '?'
    ref = time.time() if now is None else now
    delta = max(0.0, ref - float(ts))
    if delta < 60:
        return f'{int(delta)}s'
    if delta < 3600:
        return f'{int(delta // 60)}m'
    if delta < 86400:
        return f'{delta / 3600:.1f}h'
    return f'{delta / 86400:.1f}d'


def format_gib(mib: int | float | None) -> str:
    if mib is None:
        return '?'
    gib = max(0.0, float(mib) / 1024.0)
    if gib >= 10:
        return f'{int(round(gib))}G'
    return f'{gib:.1f}G'


def format_lr(value) -> str:
    if value is None:
        return '-'
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num == 0:
        return '0'
    text = f'{num:.3g}'
    text = re.sub(r'e([+-])0+(\d)', r'e\1\2', text)
    return text


def format_score(value) -> str:
    if value is None:
        return '-'
    try:
        return f'{float(value):.2f}'.rstrip('0').rstrip('.')
    except (TypeError, ValueError):
        return str(value)


def extract_log_error(text: str, max_len: int = 180) -> str:
    """Extract the most informative single-line error cause from a log tail."""
    if not text:
        return ''
    cleaned = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    lines = [line for line in lines if not PROGRESS_NOISE_RE.match(line)]
    if not lines:
        return ''
    for line in reversed(lines[-80:]):
        if STRONG_ERROR_RE.search(line) and not line.startswith('Traceback ('):
            return line[:max_len]
    return lines[-1][:max_len]


def tail_file_text(path: Path, max_bytes: int = 2048, max_lines: int = 30) -> str:
    """Read the last bounded lines of a UTF-8 log file."""
    if not path.is_file() or path.is_symlink():
        return ''
    try:
        size = path.stat().st_size
        with path.open('rb') as stream:
            if size > max_bytes:
                stream.seek(size - max_bytes)
            raw = stream.read(max_bytes)
        text = raw.decode('utf-8', errors='replace')
        if size > max_bytes and '\n' in text:
            text = text.split('\n', 1)[1]
        lines = text.splitlines()
        if len(lines) > max_lines:
            lines = lines[-max_lines:]
        return '\n'.join(lines).strip()
    except OSError:
        return ''


def find_machine_hint(config, *, task_id: str | None = None, run_id: str | None = None) -> list[str]:
    """Check other registered machine workspaces locally for a missing task_id or run_id."""
    try:
        all_profiles = profiles(config)
    except Exception:
        return []
    current_dir = getattr(config, 'data_dir', None)
    matches = []
    for name, cfg in all_profiles.items():
        if current_dir and cfg.data_dir == current_dir:
            continue
        if task_id:
            receipt = cfg.data_dir / 'tasks' / task_id / 'receipt.json'
            if receipt.is_file():
                matches.append(name)
        elif run_id:
            db_path = cfg.data_dir / 'app.sqlite3'
            if db_path.is_file():
                try:
                    docs = read_documents(db_path, ('runs',), timeout=0.05)
                    if run_id in (docs.get('runs') or {}):
                        matches.append(name)
                except (OSError, ValueError):
                    pass
    return matches


# ---------------------------------------------------------------------------
# 1. Home / Fleet GPU Overview
# ---------------------------------------------------------------------------

def build_fleet_overview_data(data: dict, *, cached: bool = False, now: float | None = None) -> dict:
    ref = time.time() if now is None else now
    machines_out = []
    total_gpus = 0
    free_gpus = 0
    total_running = 0
    total_queued = 0
    total_failed = 0

    for m in data.get('machines') or []:
        managed_indices = set()
        for run in m.get('active_runs') or []:
            for idx in run.get('gpu_ids') or []:
                managed_indices.add(idx)
        cards_out = []
        m_free = 0
        for card in m.get('cards') or []:
            idx = card.get('index')
            used = card.get('used')
            total = card.get('total')
            free = max(0, total - used) if isinstance(used, (int, float)) and isinstance(total, (int, float)) else None
            procs = card.get('processes') or 0
            util = card.get('utilization')
            if idx in managed_indices:
                state = 'RUN'
            elif procs > 0 or (isinstance(used, (int, float)) and used >= 2048):
                state = 'EXT'
            else:
                state = 'FREE'
                m_free += 1
            cards_out.append({
                'index': idx,
                'model': card.get('model'),
                'state': state,
                'free_gib': round(free / 1024.0, 2) if free is not None else None,
                'used_gib': round(used / 1024.0, 2) if isinstance(used, (int, float)) else None,
                'total_gib': round(total / 1024.0, 2) if isinstance(total, (int, float)) else None,
                'utilization': util,
                'processes': procs,
            })
        n_cards = len(cards_out)
        total_gpus += n_cards
        free_gpus += m_free
        run_cnt = len(m.get('active_runs') or [])
        q_cnt = int(m.get('queued_count') or 0)
        fail_cnt = int(m.get('failed_count') or 0)
        total_running += run_cnt
        total_queued += q_cnt
        total_failed += fail_cnt
        sampled_at = m.get('sampled_at')
        machines_out.append({
            'name': m.get('name'),
            'label': m.get('label') or m.get('name'),
            'error': m.get('error'),
            'sampled_at': sampled_at,
            'age': format_age(sampled_at, ref),
            'free_gpus': m_free,
            'total_gpus': n_cards,
            'running_count': run_cnt,
            'queued_count': q_cnt,
            'queue_paused': bool(m.get('queue_paused')),
            'failed_count': fail_cnt,
            'scheduler_fresh': bool(m.get('scheduler_fresh')),
            'cards': cards_out,
        })

    return {
        'mode': 'cached' if (cached or data.get('cached')) else 'live',
        'summary': {
            'machines': len(machines_out),
            'free_gpus': free_gpus,
            'total_gpus': total_gpus,
            'running': total_running,
            'queued': total_queued,
            'unread_failures': total_failed,
        },
        'machines': machines_out,
    }


def format_fleet_overview(overview: dict) -> str:
    s = overview['summary']
    lines = [
        f"FLEET ({overview['mode']}, {s['machines']} machines) | "
        f"Free GPUs: {s['free_gpus']}/{s['total_gpus']} | "
        f"Running: {s['running']} | Queued: {s['queued']} | Unread Fails: {s['unread_failures']}",
        "Legend: idx:STATE(free/totalG,util%)  [FREE=idle, RUN=managed, EXT=external]",
    ]
    name_w = max((len(str(m['name'])) for m in overview['machines']), default=6)
    for m in overview['machines']:
        name = str(m['name']).ljust(name_w)
        if m['error']:
            err_short = str(m['error']).splitlines()[0][:65]
            status = f"[ERR: {err_short}]"
        else:
            status = f"[OK {m['age']}]"
        card_parts = []
        for c in m['cards']:
            free_s = f"{int(round(c['free_gib']))}" if isinstance(c['free_gib'], (int, float)) and c['free_gib'] >= 10 else (
                f"{c['free_gib']:.1f}" if isinstance(c['free_gib'], (int, float)) else '?'
            )
            tot_s = f"{int(round(c['total_gib']))}G" if isinstance(c['total_gib'], (int, float)) else '?G'
            if c['state'] == 'FREE':
                card_parts.append(f"{c['index']}:FREE({free_s}/{tot_s})")
            else:
                util_s = f",{c['utilization']}%" if c['utilization'] is not None else ''
                card_parts.append(f"{c['index']}:{c['state']}({free_s}/{tot_s}{util_s})")
        cards_str = ' '.join(card_parts) if card_parts else '(no GPU sample)'
        q_str = f"q:{m['queued_count']}(PAUSED)" if m['queue_paused'] else f"q:{m['queued_count']}"
        fail_str = f" fail:{m['failed_count']}" if m['failed_count'] else ''
        lines.append(
            f"{name} {status:<12} free {m['free_gpus']}/{m['total_gpus']} | {cards_str} | run:{m['running_count']} {q_str}{fail_str}"
        )
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# 2. Matrix Multi-Dimensional Overview + Problem Diagnostics
# ---------------------------------------------------------------------------

def _unwrap_catalog(raw: dict) -> tuple[dict, float | None]:
    if isinstance(raw, dict) and 'catalog' in raw:
        return raw.get('catalog') or {}, raw.get('saved_at')
    cache_info = raw.get('cache_info') if isinstance(raw, dict) else None
    saved_at = cache_info.get('saved_at') if isinstance(cache_info, dict) else None
    return raw or {}, saved_at


def _lr_match(a, b) -> bool:
    if a is None or b is None:
        return False
    try:
        fa, fb = float(a), float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)
    return abs(fa - fb) <= max(1e-12, 1e-6 * max(abs(fa), abs(fb)))


def build_matrix_overview_data(
    raw: dict,
    *,
    problems_only: bool = False,
    full: bool = False,
    task_filter: str | None = None,
    model_filter: str | None = None,
    scale_filter: str | None = None,
    base_model_filter: str | None = None,
    now: float | None = None,
) -> dict:
    ref = time.time() if now is None else now
    catalog, saved_at = _unwrap_catalog(raw)
    tasks_meta = {t['id']: t for t in (catalog.get('tasks') or []) if isinstance(t, dict) and t.get('id')}
    models_meta = {m['id']: m for m in (catalog.get('models') or []) if isinstance(m, dict) and m.get('id')}
    scales_order = list(catalog.get('scales') or [])
    expected_seeds = list(catalog.get('seeds') or [42, 43, 44])
    dev_seeds = list(catalog.get('dev_seeds') or [42])
    primary_metric = (catalog.get('dev_metrics') or catalog.get('metrics') or ['AA'])[0]

    records = catalog.get('records') or []
    defaults = catalog.get('defaults') or []
    stars = catalog.get('stars') or []
    activity = catalog.get('activity') or []
    unavailable = catalog.get('unavailable') or []
    warnings = list(catalog.get('warnings') or [])

    def _bm(row: dict) -> str:
        return str(row.get('base_model') or DEFAULT_BASE_MODEL)

    def _match_filters(bm: str, task: str, model: str, scale: str) -> bool:
        if base_model_filter and base_model_filter.casefold() not in bm.casefold():
            return False
        if task_filter and task_filter.casefold() not in task.casefold() and task_filter.casefold() not in str(tasks_meta.get(task, {}).get('label', '')).casefold():
            return False
        if model_filter and model_filter.casefold() not in model.casefold() and model_filter.casefold() not in str(models_meta.get(model, {}).get('label', '')).casefold():
            return False
        if scale_filter and scale_filter.casefold() != scale.casefold():
            return False
        return True

    # Index unavailable
    unavail_map: dict[tuple, str] = {}
    for row in unavailable:
        bm = _bm(row)
        unavail_map[(bm, row.get('task'), row.get('model'), row.get('scale'), row.get('param'))] = row.get('reason') or 'unavailable'

    def _is_unavailable(bm, task, model, scale, param):
        return (
            unavail_map.get((bm, task, model, scale, param))
            or unavail_map.get((bm, task, model, scale, None))
        )

    # Index effective defaults & stars by (bm, task, scale, model, param)
    star_map: dict[tuple, dict] = {}
    for s in stars:
        star_map[(_bm(s), s.get('task'), s.get('scale'), s.get('model'), s.get('param'))] = s

    default_map: dict[tuple, dict] = {}
    for d in defaults:
        default_map[(_bm(d), d.get('task'), d.get('scale'), d.get('model'), d.get('param'))] = d

    # Index measured records
    # cell_records[(bm, task, scale, model, param)] -> list of records
    cell_records: dict[tuple, list[dict]] = {}
    measured_trials: set[tuple] = set()
    for r in records:
        bm = _bm(r)
        key = (bm, r.get('task'), r.get('scale'), r.get('model'), r.get('param'))
        if not _match_filters(bm, str(r.get('task') or ''), str(r.get('model') or ''), str(r.get('scale') or '')):
            continue
        cell_records.setdefault(key, []).append(r)
        measured_trials.add((bm, r.get('task'), r.get('scale'), r.get('model'), r.get('param'),
                             r.get('split'), r.get('order'), r.get('seed'), format_lr(r.get('lr'))))

    # Index activity
    cell_activity: dict[tuple, list[dict]] = {}
    for a in activity:
        bm = _bm(a)
        key = (bm, a.get('task'), a.get('scale'), a.get('model'), a.get('param'))
        if not _match_filters(bm, str(a.get('task') or ''), str(a.get('model') or ''), str(a.get('scale') or '')):
            continue
        cell_activity.setdefault(key, []).append(a)

    # Collect all known (bm, task, scale, model, param) keys
    all_keys = set(cell_records) | set(cell_activity)
    for k in set(default_map) | set(star_map):
        if _match_filters(k[0], str(k[1] or ''), str(k[3] or ''), str(k[2] or '')):
            all_keys.add(k)

    problems: list[dict] = []
    seen_problem_keys = set()

    def _add_problem(kind: str, detail: str, **extra):
        sig = (kind, detail)
        if sig in seen_problem_keys:
            return
        seen_problem_keys.add(sig)
        problems.append({'kind': kind, 'detail': detail, **extra})

    for w in warnings:
        _add_problem('WARN', str(w))

    # Build grouped sections: base_model -> (task, scale) -> rows
    sections: dict[str, dict[tuple[str, str], list[dict]]] = {}

    for key in sorted(all_keys, key=lambda k: (k[0], str(k[1]), scales_order.index(k[2]) if k[2] in scales_order else 99, str(k[3]), str(k[4]))):
        bm, task, scale, model, param = key
        t_info = tasks_meta.get(task) or {'id': task, 'label': task, 'orders': []}
        m_label = (models_meta.get(model) or {}).get('label') or model
        t_label = t_info.get('label') or task
        orders = list(t_info.get('orders') or [])
        primary_order = orders[0] if orders else None

        recs = cell_records.get(key) or []
        acts = cell_activity.get(key) or []
        star_entry = star_map.get(key)
        def_entry = default_map.get(key)
        selected_lr = (star_entry or def_entry or {}).get('lr')
        is_starred = star_entry is not None
        unavail_reason = _is_unavailable(bm, task, model, scale, param)

        # Check activity problems (collapse multi-LR trials sharing the same run_id)
        active_notes = []
        active_test_seeds = set()
        grouped_act_problems: dict[tuple, dict] = {}
        for a in acts:
            st = a.get('status')
            trial_sig = (bm, task, scale, model, param, a.get('split'), a.get('order'), a.get('seed'), format_lr(a.get('lr')))
            if st in {'failed', 'stopped'} and trial_sig not in measured_trials:
                kind = 'FAIL' if st == 'failed' else 'STOP'
                gkey = (kind, a.get('machine'), a.get('run_id'), a.get('split'), a.get('order'), a.get('seed'))
                entry = grouped_act_problems.setdefault(gkey, {'lrs': [], 'checked_at': a.get('checked_at')})
                if a.get('lr') is not None:
                    lr_s = format_lr(a.get('lr'))
                    if lr_s not in entry['lrs']:
                        entry['lrs'].append(lr_s)
            elif st in {'running', 'queued', 'submitting'}:
                if a.get('stale'):
                    gkey = ('STALE', a.get('machine'), a.get('run_id'), a.get('split'), a.get('order'), a.get('seed'))
                    entry = grouped_act_problems.setdefault(gkey, {'lrs': [], 'checked_at': a.get('checked_at')})
                    if a.get('lr') is not None:
                        lr_s = format_lr(a.get('lr'))
                        if lr_s not in entry['lrs']:
                            entry['lrs'].append(lr_s)
                if a.get('split') == 'test' and (primary_order is None or a.get('order') == primary_order):
                    if selected_lr is None or _lr_match(a.get('lr'), selected_lr):
                        active_test_seeds.add(a.get('seed'))
                note = f"{st}({a.get('split')}/s{a.get('seed')}, {a.get('machine')})"
                if note not in active_notes:
                    active_notes.append(note)

        for (kind, mach, rid, split, order, seed), info in grouped_act_problems.items():
            lrs = info['lrs']
            lr_part = f" lr={','.join(lrs)}" if lrs else ''
            age_part = f", {format_age(info['checked_at'], ref)} ago" if kind == 'STALE' else ''
            _add_problem(
                kind,
                f"{t_label}/{scale} {m_label}({param}) {split} {order or ''} s{seed}{lr_part} [{mach}:{rid}{age_part}]".replace('  ', ' '),
                machine=mach, run_id=rid,
            )

        # Dev scores across LRs
        dev_by_lr: dict[str, dict] = {}
        for r in recs:
            if r.get('split') == 'dev' and (primary_order is None or r.get('order') == primary_order):
                lr_s = format_lr(r.get('lr'))
                score = (r.get('metrics') or {}).get(primary_metric)
                if score is not None:
                    dev_by_lr[lr_s] = {'lr': r.get('lr'), 'score': score}

        best_dev = max(dev_by_lr.values(), key=lambda x: x['score']) if dev_by_lr else None
        if selected_lr is None and dev_by_lr and not unavail_reason:
            _add_problem(
                'NO_STAR',
                f"{t_label}/{scale} {m_label}({param}): {len(dev_by_lr)} dev LRs measured, "
                f"best {primary_metric}={format_score(best_dev['score'])}@lr={format_lr(best_dev['lr'])}, no default/star",
            )

        # Dev score for selected_lr (or best)
        display_lr = selected_lr if selected_lr is not None else (best_dev['lr'] if best_dev else None)
        dev_score = None
        if display_lr is not None:
            for r in recs:
                if r.get('split') == 'dev' and _lr_match(r.get('lr'), display_lr) and (primary_order is None or r.get('order') == primary_order):
                    dev_score = (r.get('metrics') or {}).get(primary_metric)
                    break

        # Test scores for selected_lr on primary_order
        test_scores: dict[int, float] = {}
        extra_order_scores: dict[str, dict[int, float]] = {}
        for r in recs:
            if r.get('split') != 'test':
                continue
            if display_lr is not None and not _lr_match(r.get('lr'), display_lr):
                continue
            score = (r.get('metrics') or {}).get(primary_metric)
            if score is None:
                continue
            order_name = r.get('order') or ''
            if primary_order is None or order_name == primary_order:
                test_scores[r.get('seed')] = score
            else:
                extra_order_scores.setdefault(order_name, {})[r.get('seed')] = score

        # Missing test seeds check when default/star is established
        if selected_lr is not None and not unavail_reason:
            missing_seeds = [s for s in expected_seeds if s not in test_scores and s not in active_test_seeds]
            if missing_seeds and len(missing_seeds) < len(expected_seeds):
                _add_problem(
                    'MISS_TEST',
                    f"{t_label}/{scale} {m_label}({param}) lr={format_lr(selected_lr)}: "
                    f"missing test seeds {','.join('s' + str(s) for s in missing_seeds)}",
                )

        row_obj = {
            'model': model,
            'model_label': m_label,
            'param': param,
            'lr': display_lr,
            'lr_str': format_lr(display_lr) + ('★' if is_starred else ('*' if def_entry else '')),
            'dev': dev_score,
            'test': {str(s): test_scores.get(s) for s in expected_seeds},
            'extra_orders': {o: {str(s): v for s, v in smap.items()} for o, smap in extra_order_scores.items()},
            'unavailable': unavail_reason,
            'active': active_notes[:3],
            'dev_lrs': {k: v['score'] for k, v in dev_by_lr.items()} if full else None,
        }
        sections.setdefault(bm, {}).setdefault((task, scale), []).append(row_obj)

    return {
        'saved_at': saved_at,
        'age': format_age(saved_at, ref) if saved_at else None,
        'summary': {
            'tasks': len(tasks_meta),
            'models': len(models_meta),
            'scales': len(scales_order),
            'records': len(records),
            'activity': len(activity),
            'problems': len(problems),
            'warnings': len(warnings),
        },
        'primary_metric': primary_metric,
        'expected_seeds': expected_seeds,
        'dev_seeds': dev_seeds,
        'problems': problems,
        'sections': None if problems_only else {
            bm: {
                f"{(tasks_meta.get(t) or {}).get('label', t)} | {sc}": rows
                for (t, sc), rows in group_map.items()
            }
            for bm, group_map in sections.items()
        },
    }


def format_matrix_overview(overview: dict, *, full: bool = False) -> str:
    s = overview['summary']
    age_s = f"cached {overview['age']} ago" if overview.get('age') else 'live'
    lines = [
        f"MATRIX ({age_s}) | {s['tasks']} tasks, {s['models']} models, {s['scales']} scales | "
        f"records:{s['records']} activity:{s['activity']} | problems:{s['problems']} warnings:{s['warnings']}"
    ]
    problems = overview.get('problems') or []
    if problems:
        lines.append(f"\n## ATTENTION / PROBLEMS ({len(problems)})")
        for p in problems:
            lines.append(f"- [{p['kind']}] {p['detail']}")
    else:
        lines.append("\n## ATTENTION / PROBLEMS (0) — clean")

    sections = overview.get('sections')
    if sections is None:
        return '\n'.join(lines)

    seeds = overview.get('expected_seeds') or [42, 43, 44]
    seeds_hdr = '/'.join(f's{x}' for x in seeds)
    metric = overview.get('primary_metric') or 'AA'

    for bm, groups in sections.items():
        lines.append(f"\n## SCORES (Base: {bm} | Metric: {metric})")
        for group_title, rows in groups.items():
            lines.append(f"\n### {group_title}")
            lines.append(f"{'Model':<16} | {'Param':<10} | {'LR':<8} | {'dev':<6} | test({seeds_hdr}) | Note")
            for r in rows:
                if r['unavailable']:
                    lines.append(f"{r['model_label'][:16]:<16} | {str(r['param'])[:10]:<10} | {'N/A':<8} | {'-':<6} | {'-':<17} | N/A: {r['unavailable']}")
                    continue
                test_vals = '/'.join(format_score(r['test'].get(str(sd))) for sd in seeds)
                notes = list(r['active'])
                if r['extra_orders']:
                    for ord_name, smap in r['extra_orders'].items():
                        vals = '/'.join(format_score(smap.get(str(sd))) for sd in seeds)
                        notes.append(f"{ord_name}:{vals}")
                note_s = '; '.join(notes)
                lines.append(
                    f"{r['model_label'][:16]:<16} | {str(r['param'])[:10]:<10} | {r['lr_str'][:8]:<8} | "
                    f"{format_score(r['dev']):<6} | {test_vals:<17} | {note_s}"
                )
                if full and r.get('dev_lrs'):
                    lr_items = ', '.join(f"{k}={format_score(v)}" for k, v in r['dev_lrs'].items())
                    lines.append(f"  └─ dev LRs: {lr_items}")
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# 3. Fleet Monitor Overview (Running + Queued + Failed with Root Cause)
# ---------------------------------------------------------------------------

def _fetch_failure_log_cause(profile_cfg, run_id: str) -> str:
    try:
        status = service_status(profile_cfg)
    except Exception:
        return ''
    if not status:
        return ''
    try:
        client = Client(status['url'], timeout=3)
        reply = client.get(f'/api/runs/{quote(run_id, safe="")}/log?tail=true&limit=4096')
        text = reply.get('text') or reply.get('content') or '' if isinstance(reply, dict) else str(reply)
        return extract_log_error(text)
    except Exception:
        return ''


def build_monitor_overview_data(
    data: dict,
    config=None,
    *,
    failures_limit: int = 10,
    fetch_log_cause: bool = True,
    now: float | None = None,
) -> dict:
    ref = time.time() if now is None else now
    running = list(data.get('running') or [])
    queues = list(data.get('queues') or [])
    machines = list(data.get('machines') or [])
    raw_failures = list(data.get('recent_failures') or [])[:max(0, failures_limit)]

    all_profiles = {}
    if fetch_log_cause and config is not None and raw_failures:
        try:
            all_profiles = profiles(config)
        except Exception:
            all_profiles = {}

    failures_out = []
    for f in raw_failures:
        err = str(f.get('error') or '').strip()
        cause = err
        if (not cause or GENERIC_ERROR_RE.match(cause)) and fetch_log_cause:
            cfg = all_profiles.get(f.get('machine'))
            if cfg is not None:
                extracted = _fetch_failure_log_cause(cfg, str(f.get('id') or f.get('run_id') or ''))
                if extracted:
                    cause = extracted
        failures_out.append({
            **f,
            'age': format_age(f.get('ended_at'), ref),
            'cause': cause or '(no error message; inspect with run log)',
        })

    total_queued = sum(len(q.get('runs') or []) for q in queues)
    stale_machines = [m for m in machines if not m.get('scheduler_fresh')]

    return {
        'summary': {
            'machines': len(machines),
            'running': len(running),
            'queued': total_queued,
            'recent_failures': len(failures_out),
            'stale_machines': [m['name'] for m in stale_machines],
        },
        'recent_failures': failures_out,
        'running': running,
        'queues': queues,
        'machines': machines,
    }


def format_monitor_overview(overview: dict) -> str:
    s = overview['summary']
    lines = [
        f"MONITOR ({s['machines']} machines) | Running: {s['running']} | "
        f"Queued: {s['queued']} | Recent Failures: {s['recent_failures']}"
    ]
    if s['stale_machines']:
        lines.append(f"WARNING: stale scheduler heartbeat on: {', '.join(s['stale_machines'])}")

    failures = overview.get('recent_failures') or []
    if failures:
        lines.append(f"\n## FAILED ({len(failures)})")
        for idx, f in enumerate(failures, 1):
            label = f.get('matrix_label') or f.get('display_name') or f.get('id')
            gpus = ','.join(str(g) for g in (f.get('gpu_ids') or []))
            exit_s = f"exit={f['exit_code']}" if f.get('exit_code') is not None else 'exit=?'
            lines.append(f"{idx}. [{f.get('machine')}] {f.get('id')} | {label}")
            lines.append(f"   ended {f['age']} ago | {exit_s} | gpu=[{gpus}] | cause: {f['cause']}")
    else:
        lines.append("\n## FAILED (0)")

    running = overview.get('running') or []
    lines.append(f"\n## RUNNING ({len(running)})")
    if not running:
        lines.append("  (none)")
    for r in running:
        label = r.get('matrix_label') or r.get('display_name') or r.get('id')
        gpus = ','.join(str(g) for g in (r.get('gpu_ids') or []))
        prog = r.get('progress') or ''
        rem = r.get('remaining') or ''
        ext = ' [EXT]' if r.get('external') else ''
        extra = ' | '.join(part for part in (prog, f"ETA {rem}" if rem else '') if part)
        lines.append(f"- [{r.get('machine')}] g[{gpus}] {r.get('id')}{ext} | {label}" + (f" | {extra}" if extra else ''))

    queues = [q for q in (overview.get('queues') or []) if q.get('runs') or q.get('paused')]
    if queues:
        lines.append(f"\n## QUEUED ({s['queued']})")
        for q in queues:
            state = 'PAUSED' if q.get('paused') else 'active'
            lines.append(f"- [{q.get('machine')}] ({state}, {len(q.get('runs') or [])} queued)")
            for idx, item in enumerate(q.get('runs') or [], 1):
                label = item.get('matrix_label') or item.get('display_name') or item.get('id')
                lines.append(f"    #{idx} {item.get('id')} ({item.get('gpu_count', 1)}GPU) | {label}")
    return '\n'.join(lines)
