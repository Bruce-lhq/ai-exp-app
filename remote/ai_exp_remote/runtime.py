"""Single remote scheduler with durable, fail-closed process handoffs."""
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import time
import uuid
from .launcher import build_launch
from . import elastic
from .runner import alive, stop_attempt
from .scheduler import gpu_status, schedule_head
from .state import atomic_json, emit, Store
from .config import settings

ACTIVE = ('starting', 'running', 'stopping')
GROUPS_ROOT = None

def register_manifest(run):
    # Monitoring plumbing only: mirror terminal launchers so dashboard/gpu-log see the
    # run. Join the newest non-empty manifest so concurrent terminal runs stay visible;
    # register itself replaces any row overlapping our GPUs (same-successor semantics).
    try:
        root = GROUPS_ROOT or Path(settings().get('remote_groups_root') or str(Path(run['project']['runs_root']) / '.gpu_exp_groups'))
        manifests = sorted((p for p in root.glob('*.tsv') if p.stat().st_size), key=lambda p: p.stat().st_mtime, reverse=True)
        batch = manifests[0].stem if manifests else 'workbench-' + time.strftime('%Y%m%dT%H%M%S')
        subprocess.run(['gpu-groups', 'register', batch, ','.join(str(g) for g in run['gpu_ids']), run['remote_path']], capture_output=True, timeout=15)
    except Exception:
        pass

def worker_command(*args):
    return [sys.executable, str(Path(sys.argv[0]).resolve()), *args]

def tail(path, limit=16000):
    if not path.exists():
        return ''
    with path.open('rb') as stream:
        stream.seek(max(0, path.stat().st_size - limit))
        return stream.read(limit).decode('utf-8', errors='replace')

def latest_tokens(path):
    for line in reversed(tail(path, 65536).splitlines()):
        try:
            item = json.loads(line)
            value = item.get('tokens_seen', item.get('tokens'))
            if isinstance(value, (int, float)):
                return value
        except (ValueError, AttributeError):
            continue
    return None

def pause_failure(state, run, reason):
    run['status'] = 'failed'
    run['ended_at'] = time.time()
    run['error'] = reason
    emit(state, 'failed', run, {'reason': reason})
    # 失败不再暂停队列：直接跳到下一个任务，避免无人值守的整夜空转。
    write_metadata(run)

def write_metadata(run):
    output = Path(run['remote_path'])
    # Some programs require a fresh output directory. Do not pre-create it before launch.
    if not output.exists() and run['status'] in ACTIVE:
        return
    output.mkdir(parents=True,exist_ok=True)
    if not (output / 'args.json').exists():
        atomic_json(output / 'args.json', run['parameters']['training'])
    if run['status'] not in ACTIVE and run.get('attempt_dir'):
        launch = Path(run['attempt_dir']) / 'launch.log'
        if launch.exists():
            temporary = output / '.launch.log.tmp'
            shutil.copyfile(launch, temporary)
            os.replace(temporary, output / 'launch.log')
            if not (output / 'train.log').exists():
                shutil.copyfile(launch, output / 'train.log')
    atomic_json(output / 'run.json', {k: run.get(k) for k in (
        'id', 'run_id', 'display_name', 'status', 'project_id', 'attempt_id', 'attempts',
        'stop_tokens', 'ended_at', 'created_at', 'gpu_count')})

def launch_run(state, store, run, gpu_ids):
    """Remove a queued run from state['queue'], persist its attempt, and spawn the worker."""
    state['queue'].remove(run['run_id'])
    run.update(status='starting', gpu_ids=list(gpu_ids), attempt_id=str(uuid.uuid4()), attempt_started_at=time.time(), stop_requested=None)
    folder = store.root / 'attempts' / run['attempt_id']
    folder.mkdir(parents=True)
    run['attempt_dir'] = str(folder)
    run.pop('identity', None)
    metrics = Path(run['remote_path']) / 'metrics.jsonl'
    with metrics.open('rb') if metrics.exists() else open(os.devnull, 'rb') as stream:
        source_index = sum(1 for _ in stream)
    run.setdefault('attempts', []).append(dict(
        id=run['attempt_id'], source_index=source_index, attempt_id=run['attempt_id'],
        started_at=run['attempt_started_at'], resume_tokens=run.get('resume_tokens'),
        metrics_start_offset=metrics.stat().st_size if metrics.exists() else 0,
    ))
    run['attempts'][-1].update(
        resume_step=run.get('resume_step'), gpu_ids=run['gpu_ids'],
        snapshot={key: run['snapshot'].get(key) for key in ('id', 'path')},
    )
    if 'pending_elapsed_offset' in run:
        run['attempts'][-1].update(elapsed_offset=run.pop('pending_elapsed_offset'), elapsed_clock='attempt')
    elastic.publish(run)
    spec = build_launch(run['project'], run, run['gpu_ids'])
    atomic_json(folder / 'spec.json', spec)
    # Persist before Popen. A missing handshake fails after restart instead of double-starting.
    atomic_json(store.root / 'state.json', state)
    subprocess.Popen(worker_command('attempt', str(folder / 'spec.json')), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    register_manifest(run)
    return run


def tick(store):
    with store.transaction() as state:
        for run in state['runs'].values():
            if run['status'] not in ACTIVE:
                continue
            folder = store.root / 'attempts' / run['attempt_id']
            ident_file, exit_file = folder / 'identity.json', folder / 'exit.json'
            if ident_file.exists():
                run['identity'] = json.loads(ident_file.read_text())
                if run['status'] == 'starting':
                    run['status'] = 'running'
                    emit(state, 'started', run, dict(parameters=run['parameters'], project_id=run['project_id'], code=run['code'], gpu_ids=run['gpu_ids']))
            ended = json.loads(exit_file.read_text()) if exit_file.exists() else None
            if not ended and run.get('stop_requested') and run.get('identity') and not run.get('reconfigure_operation_id'):
                stop_attempt(run['identity'])
                if time.time() - run['stop_requested'] > 20 and alive(run['identity']):
                    os.killpg(run['identity']['pgid'], signal.SIGKILL)
            lost = False
            if not ended and time.time() - run['attempt_started_at'] > 30:
                supervisor = folder / 'supervisor.json'
                lost = not supervisor.exists() or not alive(json.loads(supervisor.read_text()))
                if lost and run.get('identity') and alive(run['identity']):
                    if not run.get('reconfigure_operation_id'):
                        stop_attempt(run['identity'])
                        continue
                    # Relocation already sent its single safe-stop signal; never resend.
                    lost = False
            if ended or lost:
                success = ended and ended['exit_code'] == 0 and not run.get('stop_requested')
                run['status'] = 'completed' if success else 'stopped' if run.get('stop_requested') else 'failed'
                if run['status'] == 'stopped' and run.get('stop_reason') == 'pause':
                    run['status'] = 'paused'
                run['ended_at'], run['exit'] = time.time(), ended
                if run['status'] in ('stopped', 'paused'):
                    run['stop_tokens'] = latest_tokens(Path(run['remote_path']) / 'metrics.jsonl')
                for attempt in run.get('attempts', []):
                    if attempt['attempt_id'] == run['attempt_id']:
                        attempt.update(ended_at=run['ended_at'], status=run['status'], exit=ended)
                emit(state, run['status'], run)
                # 失败不暂停队列：调度循环会继续取下一个任务。
            write_metadata(run)
        from .reconfigure import advance
        advance(state, store)
        try:
            devices = gpu_status()
        except Exception as exc:
            # Commit observed exits even when the GPU inventory query fails.
            if not state['paused']:
                state['paused'] = True
                emit(state, 'queue_paused', payload={'reason': 'gpu_inventory_failed', 'error': str(exc)})
            return
        reserved = {gpu for r in state['runs'].values() if r['status'] in ACTIVE for gpu in r.get('gpu_ids', [])}
        available = [d['index'] for d in devices if d['available'] and d['index'] not in reserved]
        while True:
            operations = state.get('reconfigurations', {})
            relocating = [state['runs'][x] for x in state['queue']
                          if operations.get(state['runs'][x].get('reconfigure_operation_id'), {}).get('phase') == 'queued']
            decision = next((chosen for run in relocating
                             if (chosen := schedule_head([run], available, state['paused']))), None)
            if not decision:
                reserved_targets = {g for operation in operations.values()
                                    if operation['phase'] in ('stopping', 'queued', 'starting')
                                    for g in operation['target_gpu_ids']}
                ordinary = [state['runs'][x] for x in state['queue'] if state['runs'][x] not in relocating]
                decision = schedule_head(ordinary, [g for g in available if g not in reserved_targets], state['paused'])
            if not decision:
                break
            run = state['runs'][decision['run_id']]
            try:
                launch_run(state, store, run, decision['gpu_ids'])
            except Exception as exc:
                pause_failure(state, run, 'launch_failed: ' + str(exc))
                break
            available = [x for x in available if x not in run['gpu_ids']]
        elastic.grow(state, store, available)

def daemon(root):
    import fcntl
    store = Store(root)
    with (store.root / 'daemon.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        while True:
            try:
                tick(store)
            except Exception as exc:
                atomic_json(store.root / 'daemon_error.json', {'error': str(exc), 'at': time.time()})
                try:
                    with store.transaction() as state:
                        if not state['paused']:
                            state['paused'] = True
                            emit(state, 'queue_paused', payload={'reason': 'scheduler_error', 'error': str(exc)})
                except Exception:
                    pass  # Corrupt state must never be replaced with an empty queue.
            time.sleep(3)

def ensure_daemon(root):
    subprocess.Popen(worker_command('daemon', str(root)), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
