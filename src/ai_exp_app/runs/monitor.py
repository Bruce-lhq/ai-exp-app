"""Compact monitor snapshots and the same ETA calculation used by the UI."""
import math
import re
from statistics import median
import time


ACTIVE = {'starting', 'running', 'stopping', 'external_running'}
STALE_SECONDS = 30
HISTORY_MATCH_KEYS = ('order', 'task', 'tasks', 'benchmark', 'dataset', 'mode', 'model', 'model_name', 'split', 'scale')
TASK_WORKLOAD_KEYS = ('benchmark', 'order', 'split', 'scale', 'dataset', 'task', 'tasks')
GPU_CLASS_RE = re.compile(r'(h200|h100|a100|a800|a6000|a40|a10|l40s?|v100|5090|4090|3090|3080)', re.IGNORECASE)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_point(point):
    return isinstance(point, dict) and all(finite(point.get(key)) and point[key] >= 0
                                         for key in ('tokens', 'elapsed_s'))


def timing_window(run):
    timing = run.get('progress_timing') or {}
    first_train, first_eval, latest = (timing.get(key) for key in ('first_train', 'first_eval', 'latest'))
    if not all(valid_point(point) for point in (first_train, first_eval, latest)):
        return None
    anchor = first_eval if first_eval['elapsed_s'] >= first_train['elapsed_s'] else first_train
    tokens, elapsed = latest['tokens'] - anchor['tokens'], latest['elapsed_s'] - anchor['elapsed_s']
    if tokens <= 0 or elapsed <= 0:
        return None
    return tokens, elapsed


def remaining_seconds(run):
    timing = run.get('progress_timing') or {}
    now = time.time()
    sequence = timing.get('sequence')
    if isinstance(sequence, dict) and run.get('status') == 'running':
        end = sequence.get('finish_at')
        return end - now if finite(end) and end > now else None
    stage = timing.get('stage')
    if isinstance(stage, dict) and run.get('status') == 'running':
        done, total = stage.get('completed'), stage.get('total')
        period, last = stage.get('seconds_per_stage'), stage.get('last_at')
        if (type(done) is not int or type(total) is not int or not 0 < done < total
                or not finite(period) or period <= 0 or not finite(last)):
            return None
        age = now - last
        current_period = period if age < period else stage.get('longest_stage')
        if age < 0 or not finite(current_period) or age >= current_period:
            return None
        return (total - done - 1) * period + current_period - age
    estimate = timing.get('estimate')
    if isinstance(estimate, dict) and run.get('status') in ACTIVE:
        if estimate.get('scope', 'run') != 'run':
            return None
        eta = estimate.get('eta_seconds')
        observed_at = estimate.get('observed_at')
        if finite(eta) and eta >= 0 and finite(observed_at):
            age = max(0.0, now - observed_at)
            if estimate.get('source') == 'log' and age > max(120.0, eta + 60.0):
                return None
            rem = eta - age
            if rem > 0:
                return rem
            return 0.0 if age <= eta + 30.0 else None
        return None
    target, latest = timing.get('target_tokens'), timing.get('latest')
    window = timing_window(run)
    if run.get('status') not in ACTIVE or not finite(target) or target <= 0 or window is None:
        return None
    tokens, elapsed = window
    remaining = max(0, target - latest['tokens']) * elapsed / tokens
    return remaining if finite(remaining) else None


def _run_params(run):
    params = run.get('parameters')
    if isinstance(params, dict) and isinstance(params.get('training'), dict):
        return params['training']
    return params if isinstance(params, dict) else {}


def _run_gpu_count(run):
    gpus = run.get('gpu_ids')
    if isinstance(gpus, list) and gpus:
        return len(gpus)
    params = run.get('parameters')
    if isinstance(params, dict):
        rt = params.get('runtime')
        if isinstance(rt, dict) and isinstance(rt.get('gpu_count'), int) and rt['gpu_count'] > 0:
            return rt['gpu_count']
    return None


def _task_signature(run):
    params = _run_params(run)
    sig = []
    for k in HISTORY_MATCH_KEYS:
        v = params.get(k)
        if isinstance(v, (str, int, float, bool)) and v != '':
            sig.append((k, v))
    return tuple(sig)


def _gpu_class(machine_name):
    if not machine_name:
        return None
    m = GPU_CLASS_RE.search(str(machine_name))
    return m.group(1).lower() if m else str(machine_name).lower().split('-')[0]


def _workload_signature(run):
    params = _run_params(run)
    sig = []
    for k in TASK_WORKLOAD_KEYS:
        v = params.get(k)
        if isinstance(v, (str, int, float, bool)) and v != '':
            sig.append((k, v))
    return tuple(sig)


def _milestones_of(run):
    ms = run.get('milestones')
    if not isinstance(ms, dict):
        pt = run.get('progress_timing')
        ms = pt.get('milestones') if isinstance(pt, dict) else None
    if not isinstance(ms, dict):
        return None
    elapsed_map = ms.get('elapsed_at_stage')
    if not isinstance(elapsed_map, dict) or not elapsed_map:
        return None
    return ms


def history_duration_estimate(run, all_runs, history=None, now=None, *, peer_runs=None, machine_name=''):
    """History-first + milestone-calibrated ETA using same-machine and cross-machine similar runs."""
    if run.get('status') not in ACTIVE:
        return None
    timing = run.get('progress_timing') if isinstance(run.get('progress_timing'), dict) else {}
    # Never override exact pretrain token ETA, legacy TRACE stage, Long-15 sequence, or tqdm-progress bar.
    if any(timing.get(k) for k in ('target_tokens', 'stage', 'sequence', 'bar')):
        return None
    existing_est = timing.get('estimate') if isinstance(timing.get('estimate'), dict) else None
    run_ms = _milestones_of(run)
    # Never override an explicit user-written progress.json (unless it's our own stage-plan N/N finished marker).
    if existing_est and existing_est.get('source') == 'protocol' and not (existing_est.get('finished') and run_ms):
        return None

    started = run.get('attempt_started_at') or run.get('started_at')
    if not finite(started):
        return None
    now = time.time() if now is None else now
    if now < started:
        return None

    project_id = run.get('project_id')
    workload_sig = _workload_signature(run)
    if not project_id and not workload_sig:
        return None

    self_id = run.get('id') or run.get('run_id')
    gpu_count = _run_gpu_count(run)
    sig = _task_signature(run)
    run_params = _run_params(run)
    run_benchmark = run_params.get('benchmark')
    run_method = run_params.get('method')
    run_snap_id = (run.get('snapshot') or {}).get('id') if isinstance(run.get('snapshot'), dict) else None
    my_gpu_class = _gpu_class(machine_name)

    seen = set()
    # (ended_at, duration, same_snap, same_machine, item)
    tier0, tier1, tier2, tier3, tier4 = [], [], [], [], []
    local_sources = [(machine_name, True, item) for item in (list(all_runs or []) + list(history or []))]
    remote_sources = [(mname, bool(machine_name and mname == machine_name), item)
                      for mname, item in (peer_runs or [])]

    for src_machine, same_machine, item in local_sources + remote_sources:
        if not isinstance(item, dict):
            continue
        rid = item.get('id') or item.get('run_id')
        dedup_key = (src_machine, rid)
        if not rid or (same_machine and rid == self_id) or dedup_key in seen:
            continue
        seen.add(dedup_key)
        if item.get('status') != 'completed':
            continue
        item_params = _run_params(item)
        item_benchmark = item_params.get('benchmark')
        # Never mix different benchmarks (e.g. SuperNI 4.8h vs TRACE 27h).
        if run_benchmark and item_benchmark not in (None, run_benchmark):
            continue
        end = item.get('ended_at')
        start = item.get('attempt_started_at') if finite(item.get('attempt_started_at')) else item.get('started_at')
        if not (finite(end) and finite(start)):
            continue
        dur = end - start
        if not (10.0 <= dur <= 30 * 86400):
            continue

        same_proj = bool(project_id and item.get('project_id') == project_id)
        same_gpu = gpu_count is not None and _run_gpu_count(item) == gpu_count
        item_workload = _workload_signature(item)
        same_workload = bool(workload_sig and item_workload == workload_sig)
        if not same_proj and not same_workload:
            continue

        item_snap_id = (item.get('snapshot') or {}).get('id') if isinstance(item.get('snapshot'), dict) else None
        same_snap = bool(run_snap_id and item_snap_id and run_snap_id == item_snap_id)
        same_method = bool(run_method and item_params.get('method') == run_method)
        same_gpu_class = bool(my_gpu_class and _gpu_class(src_machine) == my_gpu_class)
        same_sig = bool(sig and _task_signature(item) == sig)
        entry = (float(end), float(dur), same_snap, same_machine, item)

        # Tier 0: same machine + same GPU count + exact task + (same method or same snapshot)
        if same_machine and same_gpu and (same_proj or same_workload) and same_sig and (same_method or same_snap):
            tier0.append(entry)
        # Tier 1: same machine + same GPU count + exact task signature
        if same_machine and same_gpu and (same_proj or same_workload) and same_sig:
            tier1.append(entry)
        # Tier 2: same machine + same GPU count + same project/workload
        if same_machine and same_gpu and (same_workload or same_proj):
            tier2.append(entry)
        # Tier 3: same GPU class across machines (e.g. a100 / a100-2 / a100-3) + same GPU count + same benchmark workload
        if same_gpu_class and same_gpu and same_workload and run_benchmark:
            tier3.append(entry)
        # Tier 4: any machine + same benchmark workload (used ONLY for self-calibrating milestone ratio scaling!)
        if same_workload and run_benchmark:
            tier4.append(entry)

    # --- Case 1: Milestone-calibrated ETA (self-scales across GPUs/methods & includes final eval!) ---
    if run_ms:
        k = run_ms.get('completed')
        total = run_ms.get('total')
        e_r = (run_ms.get('elapsed_at_stage') or {}).get(str(k))
        t_last = run_ms.get('last_at')
        if isinstance(k, int) and k > 0 and finite(e_r) and e_r > 0 and finite(t_last):
            for bucket in (tier0, tier1, tier2, tier3, tier4):
                if not bucket:
                    continue
                bucket_sorted = sorted(bucket, key=lambda x: x[0], reverse=True)
                ratios = []
                for _, dur, _, _, item in bucket_sorted[:10]:
                    h_ms = _milestones_of(item)
                    if not h_ms or h_ms.get('total') != total:
                        continue
                    e_h = (h_ms.get('elapsed_at_stage') or {}).get(str(k))
                    if finite(e_h) and 0 < e_h <= dur:
                        ratios.append((dur - e_h) / e_h)
                if ratios:
                    med_ratio = float(median(ratios))
                    eta_from_last = round(e_r * med_ratio, 2)
                    if eta_from_last <= 0 and k >= (total or 0):
                        return None
                    return {
                        'eta_seconds': eta_from_last,
                        'observed_at': float(t_last),
                        'scope': 'run',
                        'source': 'history',
                        'calibrated': True,
                        'finished': False,
                        'overrun': False,
                        'sample_count': len(ratios),
                    }
            # Fallback if completed runs haven't populated milestones yet, but we have same-GPU-class total duration:
            # especially critical when k == total (stuck on "收尾中" during multi-hour final eval!).
            if k >= (total or 0):
                same_hw = tier0 or tier1 or tier2 or tier3
                if same_hw:
                    same_hw_sorted = sorted(same_hw, key=lambda x: x[0], reverse=True)[:10]
                    med = float(median([d for _, d, _, _, _ in same_hw_sorted]))
                    elapsed = now - started
                    if med > elapsed:
                        return {
                            'eta_seconds': round(med - elapsed, 2),
                            'observed_at': float(now),
                            'scope': 'run',
                            'source': 'history',
                            'finished': False,
                            'overrun': False,
                            'sample_count': len(same_hw_sorted),
                        }
            # Otherwise keep the live stage-plan estimate (don't clobber with uncalibrated history)
            return None

    # --- Case 2: Whole-run historical prior (replaces missing ETA OR phase-only log ETA like 1.7m 本阶段) ---
    has_live_phase = bool(existing_est and existing_est.get('scope') == 'phase')
    if existing_est and not has_live_phase:
        return None

    chosen = tier0 or tier1 or tier2 or tier3
    if not chosen:
        return None
    chosen.sort(key=lambda pair: pair[0], reverse=True)
    top = chosen[:10]
    durations = [dur for _, dur, _, _, _ in top]
    med = float(median(durations))
    elapsed = now - started
    if med > elapsed:
        return {
            'eta_seconds': round(med - elapsed, 2),
            'observed_at': float(now),
            'scope': 'run',
            'source': 'history',
            'overrun': False,
            'sample_count': len(durations),
        }
    # If we already have a live phase-local estimate, keep it rather than overwriting with overrun!
    if has_live_phase:
        return None
    if run_snap_id and not any(same_snap for _, _, same_snap, _, _ in top):
        return None
    if not any(same_machine for _, _, _, same_machine, _ in top):
        return None
    return {
        'eta_seconds': None,
        'observed_at': float(now),
        'scope': 'run',
        'source': 'history',
        'overrun': True,
        'sample_count': len(durations),
    }


def with_history_eta(run, all_runs, history=None, now=None, *, peer_runs=None, machine_name=''):
    estimate = history_duration_estimate(
        run, all_runs, history=history, now=now, peer_runs=peer_runs, machine_name=machine_name,
    )
    if estimate is None:
        return run
    timing = dict(run.get('progress_timing') or {})
    timing['estimate'] = estimate
    return {**run, 'progress_timing': timing}


def training_summary(run):
    """Exact current-attempt fields, with ETA/rate sharing the monitor's timing window."""
    values = run.get('training') or {}
    summary = {key: values.get(key) if finite(values.get(key)) else None
               for key in ('tokens_seen', 'target_tokens', 'step', 'loss', 'ppl', 'val_count')}
    timing = run.get('progress_timing') or {}
    if summary['tokens_seen'] is None and valid_point(timing.get('latest')):
        summary['tokens_seen'] = timing['latest']['tokens']
    if summary['target_tokens'] is None and finite(timing.get('target_tokens')) and timing['target_tokens'] > 0:
        summary['target_tokens'] = timing['target_tokens']
    window = timing_window(run)
    rate = window[0] / window[1] if window else None
    summary['tokens_per_s'] = rate if finite(rate) else None
    summary['eta_seconds'] = remaining_seconds(run)
    return summary


def compact_run(run):
    training = training_summary(run)
    current, target = training['tokens_seen'], training['target_tokens']
    identity = run.get('run_id') or run.get('id')
    name = run.get('display_name') or run.get('name') or identity
    return {'run_id': identity, 'id': identity,
            'display_name': name, 'name': name, 'status': run.get('status'),
            'gpu_ids': run.get('gpu_ids') or [], 'remote_path': run.get('remote_path'),
            'external': bool(run.get('external')), 'progress': run.get('progress'),
            'tokens': current, 'target_tokens': target,
            'progress_fraction': min(1, current / target) if current is not None and target else None,
            'training': training, 'eta_seconds': training['eta_seconds'],
            'remaining_seconds': training['eta_seconds'], 'error': run.get('error'),
            'ended_at': run.get('ended_at')}


def empty_snapshot():
    return {'connection': {'connected': False, 'error': 'No complete monitor snapshot has been collected'},
            'snapshot_at': None, 'collected_at': None, 'checked_at': None, 'complete': False, 'stale': True,
            'gpus': [], 'runs': [], 'recent_failures': [], 'queue': {'paused': None, 'run_ids': []},
            'errors': [{'source': 'snapshot', 'message': 'No complete monitor snapshot has been collected'}],
            'error_count': 1}


def cached_run_aliases(run):
    """Add current field names to saved summaries without resampling or recomputing ETA."""
    identity = run.get('run_id') or run.get('id')
    name = run.get('display_name') or run.get('name') or identity
    training = run.get('training')
    if not isinstance(training, dict):
        training = {key: None for key in
                    ('tokens_seen', 'target_tokens', 'step', 'loss', 'ppl', 'val_count', 'tokens_per_s')}
        training.update(tokens_seen=run.get('tokens'), target_tokens=run.get('target_tokens'),
                        eta_seconds=run.get('eta_seconds', run.get('remaining_seconds')))
    return {**run, 'run_id': identity, 'id': identity, 'display_name': name, 'name': name,
            'training': training, 'eta_seconds': training.get('eta_seconds'),
            'remaining_seconds': training.get('eta_seconds')}


def with_age(snapshot, now):
    sampled = snapshot.get('snapshot_at')
    age = max(0, now - sampled) if sampled is not None else None
    return {**snapshot, 'collected_at': sampled, 'error_count': len(snapshot.get('errors', [])),
            'runs': [cached_run_aliases(run) for run in snapshot.get('runs', [])],
            'recent_failures': [cached_run_aliases(run) for run in snapshot.get('recent_failures', [])],
            'age_seconds': age,
            'stale': not snapshot.get('complete') or age is None or age > STALE_SECONDS}


def summarize(snapshot, runs, connection, previous, checked_at):
    previous = previous or empty_snapshot()
    if not connection['connected']:
        return {**previous, 'connection': connection, 'checked_at': checked_at, 'complete': False,
                'collected_at': previous.get('snapshot_at'), 'error_count': 1,
                'errors': [{'source': 'connection', 'message': connection['error']}]}
    errors = [{'source': source, 'message': snapshot[key]}
              for source, key in (('gpus', 'gpu_error'), ('external_runs', 'external_error'))
              if key in snapshot]
    active = [compact_run(run) for run in runs if run.get('status') in ACTIVE | {'queued'}]
    failed = sorted((run for run in runs if run.get('status') == 'failed'),
                    key=lambda run: run.get('ended_at') or 0, reverse=True)[:10]
    if 'gpu_error' in snapshot:
        gpus = previous['gpus']
    else:
        gpus = [{**{key: gpu.get(key) for key in
                    ('index', 'uuid', 'available', 'memory_used', 'memory_total', 'utilization')},
                 'memory_unit': 'MiB', 'utilization_unit': 'percent',
                 'run_ids': [run['id'] for run in active
                             if run['status'] in ACTIVE and gpu['index'] in run['gpu_ids']]}
                for gpu in snapshot.get('gpus', [])]
    sampled = previous['snapshot_at'] if errors else checked_at
    return {'connection': connection, 'snapshot_at': sampled, 'collected_at': sampled,
            'checked_at': checked_at, 'complete': not errors, 'gpus': gpus, 'runs': active,
            'recent_failures': [compact_run(run) for run in failed],
            'queue': {'paused': bool(snapshot.get('paused')), 'run_ids': snapshot.get('queue', [])},
            'errors': errors, 'error_count': len(errors)}
