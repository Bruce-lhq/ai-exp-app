"""Scheduler-owned, grow-only GPU allocations for independent replica jobs."""
from pathlib import Path
from .state import atomic_json, emit


def enabled(run):
    return run.get('schema', {}).get('integration', {}).get('runtime', {}).get('gpu_allocation') == 'elastic'


def publish(run):
    if enabled(run):
        atomic_json(Path(run['attempt_dir']) / 'gpu-allocation.json',
                    dict(run_id=run['run_id'], attempt_id=run['attempt_id'], gpu_ids=run['gpu_ids']))


def grow(state, store, available):
    reserved = {g for r in state['runs'].values() if r['status'] in ('starting', 'running', 'stopping')
                for g in r.get('gpu_ids', [])}
    targets = {g for op in state.get('reconfigurations', {}).values()
               if op['phase'] in ('stopping', 'queued', 'starting') for g in op['target_gpu_ids']}
    free = sorted(set(available) - reserved - targets)
    for run in state['runs'].values():
        if run['status'] not in ('starting', 'running') or not enabled(run):
            continue
        extra = [] if state['paused'] else free[:max(0, run['gpu_count'] - len(run['gpu_ids']))]
        if extra:
            run['gpu_ids'] = run['gpu_ids'] + extra
            free = [g for g in free if g not in extra]
            emit(state, 'gpu_allocation_expanded', run, dict(gpu_ids=run['gpu_ids'], added=extra))
        # Persist first, even on recovery of a missing allocation file: an evaluator
        # must never see a GPU that is not already reserved in durable scheduler state.
        path = Path(run['attempt_dir']) / 'gpu-allocation.json'
        import json
        expected = dict(run_id=run['run_id'], attempt_id=run['attempt_id'], gpu_ids=run['gpu_ids'])
        try:
            current = json.loads(path.read_text())
        except (OSError, ValueError):
            current = None
        if extra or current != expected:
            atomic_json(store.root / 'state.json', state)
            publish(run)
    return free
