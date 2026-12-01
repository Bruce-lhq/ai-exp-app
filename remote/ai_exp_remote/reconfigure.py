"""Durable same-size GPU relocation using project-owned recovery verification."""
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from .launcher import expand
from .state import AgentError, atomic_json, emit

ACTIVE_PHASES = {'stopping', 'queued', 'starting'}
FINAL_PHASES = {'ready', 'failed', 'source_completed'}


def validate_recovery(value):
    if not isinstance(value, dict) or value.get('restart') is not True:
        raise AgentError('RECONFIGURE_PROFILE', 'reconfigure 必须声明 restart: true')
    argv = value.get('validator')
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\0' in a for a in argv):
        raise AgentError('RECONFIGURE_PROFILE', 'reconfigure.validator 必须是非空命令数组')
    if value.get('elapsed_clock') not in (None, 'attempt'):
        raise AgentError('RECONFIGURE_PROFILE', 'elapsed_clock 仅支持 attempt')
    expand(argv, dict(python='python', request='request', run_dir='run', project_dir='project'))
    return copy.deepcopy(value)


def public(operation):
    result = {key: value for key, value in operation.items() if key not in {
        'candidate', 'recovery', 'recovery_project', 'source_identity', 'request_digest'}}
    if isinstance(result.get('source_snapshot'), dict):
        result['source_snapshot'] = {k: result['source_snapshot'].get(k) for k in ('id', 'path')}
    return result


def _run(state, run_id):
    run = state['runs'].get(run_id)
    if not run or run.get('external'):
        raise AgentError('RECONFIGURE_RUN', '仅支持工作台管理的实验')
    return run


def _targets(state, run, payload, devices):
    ids = payload.get('gpu_ids')
    if (not isinstance(ids, list) or not ids or any(type(i) is not int or i < 0 for i in ids)
            or len(set(ids)) != len(ids)):
        raise AgentError('RECONFIGURE_GPUS', '请指定不重复的非负 GPU 编号')
    if len(ids) != run['gpu_count']:
        raise AgentError('RECONFIGURE_COUNT', '物理换卡必须保持卡数；改变卡数需项目完整状态转换能力')
    if ids == run.get('gpu_ids'):
        raise AgentError('RECONFIGURE_NO_CHANGE', '目标 GPU 与当前分配相同')
    inventory = {d['index']: d for d in devices}
    occupied = {g for r in state['runs'].values() if r is not run and r.get('status') in
                ('starting', 'running', 'stopping') for g in r.get('gpu_ids', [])}
    occupied.update(g for op in state.get('reconfigurations', {}).values()
                    if op['phase'] in ACTIVE_PHASES for g in op['target_gpu_ids'])
    for gpu in ids:
        if gpu not in inventory or gpu in occupied or (not inventory[gpu]['available'] and gpu not in run.get('gpu_ids', [])):
            raise AgentError('RECONFIGURE_GPU_BUSY', '目标 GPU 不可用；原实验未停止', {'gpu_id': gpu})
    return ids


def _freeze_snapshot(source, destination, code, exclusions, payload):
    from .snapshot import create_snapshot, manifest
    owner = destination.parent / (destination.name + '-candidate.json')
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if owner.exists():
        frozen = json.loads(owner.read_text())
        if frozen.get('request_digest') != digest:
            raise AgentError('REQUEST_CONFLICT', '迁移代码快照属于不同请求')
    else:
        if destination.exists():
            raise AgentError('RECONFIGURE_SNAPSHOT', '存在未验证来源的迁移代码目录')
        frozen = {'request_digest': digest}
        atomic_json(owner, frozen)
    if destination.exists():
        files = manifest(destination, [])
        snapshot = frozen.get('snapshot')
        if snapshot and snapshot['manifest'] != files:
            raise AgentError('CODE_CHANGED', '已固定迁移代码快照发生变化')
        snapshot = snapshot or dict(id=hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest(),
            path=str(destination), manifest=files, commit=None, dirty=None)
    else:
        snapshot = create_snapshot(source, destination, code, exclusions)
    atomic_json(owner, dict(frozen, snapshot=snapshot))
    return snapshot


def _candidate(run, payload, destination):
    from .projects import read_schema
    from .snapshot import manifest
    from .rpc import validate_launch, json_safe
    from .launcher import build_launch
    candidate = copy.deepcopy(run)
    if payload.get('refresh_code') is not None and type(payload['refresh_code']) is not bool:
        raise AgentError('RECONFIGURE_CODE', 'refresh_code 必须是布尔值')
    registered = copy.deepcopy(payload.get('recovery_project') or run['project'])
    old_path = run['project'].get('path') or run['project'].get('remote_path')
    new_path = registered.get('path') or registered.get('remote_path')
    if not old_path or not new_path or Path(old_path).resolve() != Path(new_path).resolve():
        raise AgentError('RECONFIGURE_PROJECT', '恢复声明必须来自原登记项目')
    registered['path'] = new_path
    if payload.get('refresh_code'):
        candidate['snapshot'] = _freeze_snapshot(Path(new_path), destination, registered.get('code') or {'kind': 'working_tree'}, registered.get('exclusions', []), payload)
        candidate['project'] = {**registered, 'runs_root': run['project'].get('runs_root')}
        candidate['schema'] = json_safe(read_schema(dict(path=candidate['snapshot']['path'],
            code={'kind': 'working_tree'}, python=registered.get('python'), integration=registered.get('integration'))))
        candidate['code'] = registered.get('code') or {'kind': 'working_tree'}
        candidate.pop('resume_path', None)
    elif manifest(Path(run['snapshot']['path']), []) != run['snapshot']['manifest']:
        raise AgentError('CODE_CHANGED', '原代码快照已变化，拒绝迁移')
    profile = candidate['schema'].get('integration', {})
    recovery = profile.get('reconfigure') if payload.get('refresh_code') else payload.get('recovery') or profile.get('reconfigure')
    if recovery:
        recovery = validate_recovery(recovery)
        recovery_project = dict(registered)
        if payload.get('refresh_code') or not payload.get('recovery'):
            recovery_project['path'] = candidate['snapshot']['path']
        else:
            frozen = _freeze_snapshot(Path(new_path), destination.parent / 'recovery-code', registered.get('code') or {'kind': 'working_tree'}, registered.get('exclusions', []), payload)
            recovery_project.update(path=frozen['path'], recovery_snapshot=frozen)
    else:
        recovery_project = dict(candidate['project'], path=candidate['snapshot']['path'])
        if not profile.get('resume', {}).get('validator'):
            raise AgentError('RECONFIGURE_UNSUPPORTED', '项目尚未声明可验证的恢复方式；原实验未停止')
    # JSON-style launch validation must not overwrite the active attempt's parameters.
    with tempfile.TemporaryDirectory(prefix='ai-exp-relocate-launch-') as temporary:
        candidate['attempt_dir'] = temporary
        spec = build_launch(candidate['project'], candidate, payload['gpu_ids'])
        if spec['env'].get('CUDA_VISIBLE_DEVICES') != ','.join(map(str, payload['gpu_ids'])):
            raise AgentError('RECONFIGURE_VISIBILITY', '项目环境覆盖了目标 GPU 可见性，原实验未停止')
        candidate['resolved_parameters'] = json_safe(validate_launch(spec))
    candidate.pop('attempt_dir', None)
    return candidate, recovery, recovery_project


def _verify(candidate, recovery, project, phase, operation_id=None):
    from .snapshot import manifest
    if manifest(Path(candidate['snapshot']['path']), []) != candidate['snapshot']['manifest']:
        raise AgentError('CODE_CHANGED', '恢复代码快照已变化，拒绝迁移')
    if recovery:
        frozen = project.get('recovery_snapshot')
        if frozen and manifest(Path(frozen['path']), []) != frozen['manifest']:
            raise AgentError('CODE_CHANGED', '恢复校验代码快照已变化')
        request = dict(phase=phase, run_dir=candidate['remote_path'], training=candidate['parameters']['training'],
            runtime={'gpu_count': candidate['gpu_count'], 'gpu_ids': candidate.get('requested_gpu_ids', candidate.get('gpu_ids', []))},
            project_dir=project['path'], snapshot=candidate['snapshot'], source_attempt_id=candidate.get('attempt_id'), operation_id=operation_id)
        with tempfile.TemporaryDirectory(prefix='ai-exp-reconfigure-') as temporary:
            path = Path(temporary) / 'request.json'
            path.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False))
            values = dict(python=project.get('python') or 'python3', request=str(path), run_dir=candidate['remote_path'],
                project_dir=project['path'], gpu_count=str(candidate['gpu_count']), gpu_ids='', parameter_file=str(path), resume='')
            argv = expand(recovery['validator'], values)
            from .environment import project_environment, expand_environment
            environment = dict(os.environ)
            environment.update(expand_environment(project_environment(candidate['schema'].get('integration', {}), project.get('environment')), values))
            environment.update(CUDA_VISIBLE_DEVICES='', PYTHONDONTWRITEBYTECODE='1')
            try:
                result = subprocess.run(argv, cwd=project['path'], capture_output=True, text=True, timeout=90,
                    env=environment)
                if result.returncode:
                    raise ValueError(result.stderr[-2000:])
                receipt = json.loads(result.stdout)
                if (receipt.get('compatible') is not True or receipt.get('preserves_progress') is not True
                        or receipt.get('mode') != 'restart' or not isinstance(receipt.get('progress'), dict)):
                    raise ValueError('校验器未确认原位重启能保留进度')
            except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
                raise AgentError('RECONFIGURE_RECOVERY', '恢复校验未通过', str(exc)) from exc
        return receipt
    from .resume import validate
    receipt = validate(candidate)
    if not any(type(receipt.get(k)) in (int, float) and math.isfinite(receipt[k]) and receipt[k] >= 0 for k in ('step', 'tokens_seen')):
        raise AgentError('RECONFIGURE_POSITION', '严格恢复校验器须返回 checkpoint 的 step 或 tokens_seen，不能猜测恢复位置')
    return dict(receipt, mode='strict', preserves_progress=True,
                progress={k: receipt[k] for k in ('step', 'tokens_seen') if k in receipt})


def preview(state, payload, root, operation_id=None):
    from .scheduler import gpu_status
    run = _run(state, payload.get('run_id'))
    if run.get('status') != 'running' or not run.get('identity'):
        raise AgentError('RECONFIGURE_STATE', '仅迁移已确认运行中的实验')
    if state['paused']:
        raise AgentError('QUEUE_PAUSED', '队列已暂停；原实验未停止')
    if any(op['run_id'] == run['run_id'] and op['phase'] in ACTIVE_PHASES for op in state.get('reconfigurations', {}).values()):
        raise AgentError('RECONFIGURE_BUSY', '此实验已有未完成的迁移')
    ids = _targets(state, run, payload, gpu_status())
    if operation_id:
        destination = Path(root).parent / 'reconfigurations' / operation_id / 'code'
        try:
            candidate, recovery, project = _candidate(run, payload, destination)
            candidate['requested_gpu_ids'] = ids
            receipt = _verify(candidate, recovery, project, 'preview', operation_id)
        except Exception:
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
            for owned in (destination, destination.parent / 'recovery-code'):
                owner = owned.parent / (owned.name + '-candidate.json')
                if owner.is_file() and json.loads(owner.read_text()).get('request_digest') == digest:
                    if owned.is_dir():
                        shutil.rmtree(owned)
                    owner.unlink()
            raise
    else:
        with tempfile.TemporaryDirectory(prefix='ai-exp-reconfigure-preview-') as temporary:
            candidate, recovery, project = _candidate(run, payload, Path(temporary) / 'code')
            candidate['requested_gpu_ids'] = ids
            receipt = _verify(candidate, recovery, project, 'preview')
    value = dict(supported=True, run_id=run['run_id'], source_gpu_ids=run['gpu_ids'], target_gpu_ids=ids,
                 recovery_mode=receipt['mode'], progress=receipt['progress'], refresh_code=bool(payload.get('refresh_code')),
                 recovery_note='从已验证 checkpoint 继续，未保存的进度可能重算；不保证退出时保存最后一步' if receipt['mode'] == 'strict' else '按项目声明保留已完成结果并原位继续')
    return value, candidate, recovery, project, receipt


def start(state, payload, root, operation_id):
    if payload.get('confirmed') is not True:
        raise AgentError('CONFIRM_REQUIRED', '换卡会短暂停止并恢复指定实验，需要确认')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', operation_id):
        raise AgentError('REQUEST_ID', '迁移请求 ID 格式无效')
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    operations = state.setdefault('reconfigurations', {})
    if operation_id in operations:
        if operations[operation_id]['request_digest'] != digest:
            raise AgentError('REQUEST_CONFLICT', '同一迁移请求的内容不同')
        return public(operations[operation_id])
    value, candidate, recovery, project, receipt = preview(state, payload, root, operation_id)
    run = _run(state, payload['run_id'])
    fallback_checkpoint = None
    if receipt['mode'] == 'strict':
        from .resume import pin, validate
        suffix = ''.join(Path(receipt['path']).suffixes) or '.checkpoint'
        fallback_checkpoint = pin(receipt, Path(root).parent / 'checkpoints' / ('relocate-' + operation_id + '-before' + suffix))
        validate(candidate, fallback_checkpoint)
    operation = dict(value, operation_id=operation_id, phase='stopping', source_attempt_id=run['attempt_id'],
        target_attempt_id=None, source_identity=copy.deepcopy(run['identity']), source_snapshot=copy.deepcopy(run['snapshot']),
        candidate=candidate, recovery=recovery, recovery_project=project, receipt=receipt, signal_sent=False, fallback_checkpoint=fallback_checkpoint,
        request_digest=digest, created_at=time.time(), updated_at=time.time())
    operations[operation_id] = operation
    run['reconfigure_operation_id'] = operation_id
    emit(state, 'reconfigure_accepted', run, public(operation))
    return public(operation)


def group_alive(identity):
    """A launcher exit alone is insufficient: wait for its remaining workers too."""
    if Path('/proc/sys/kernel/random/boot_id').read_text().strip() != identity['boot_id']:
        return False
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields = path.read_text().rsplit(')', 1)[1].split()
            if fields[0] != 'Z' and int(fields[2]) == identity['pgid']:
                return True
        except (OSError, ValueError, IndexError):
            continue
    return False


def _fail(operation, message):
    operation.update(phase='failed', error=str(message), updated_at=time.time())


def advance(state, store):
    from .runner import alive, stop_attempt
    from .resume import pin
    for operation in state.get('reconfigurations', {}).values():
        if operation['phase'] not in ACTIVE_PHASES:
            continue
        run = _run(state, operation['run_id'])
        try:
            if operation['phase'] == 'stopping':
                if run.get('attempt_id') != operation['source_attempt_id']:
                    raise AgentError('RECONFIGURE_ATTEMPT', '来源执行尝试已变化')
                if not operation['signal_sent']:
                    if run.get('status') == 'completed':
                        operation.update(phase='source_completed', updated_at=time.time())
                        run.pop('reconfigure_operation_id', None)
                        continue
                    if run.get('status') not in ('running', 'stopping') or not alive(operation['source_identity']):
                        raise AgentError('RECONFIGURE_SOURCE_EXIT', '来源在迁移停止前已退出；未启动替代进程')
                    operation.update(signal_sent=True, signal_at=time.time(), updated_at=time.time())
                    run.update(status='stopping', stop_requested=time.time(), stop_reason='reconfigure')
                    # Persist the one-shot intent before signalling. A crash here fails closed.
                    atomic_json(store.root / 'state.json', state)
                    stop_attempt(operation['source_identity'])
                    continue
                if run.get('status') in ('running', 'starting', 'stopping') or group_alive(operation['source_identity']):
                    if time.time() - operation['signal_at'] > 900:
                        raise AgentError('RECONFIGURE_STOP_TIMEOUT', '等待安全退出超过 900 秒；未强杀、未重启')
                    continue
                if not isinstance(run.get('exit'), dict) or type(run['exit'].get('exit_code')) is not int:
                    raise AgentError('RECONFIGURE_EXIT', '缺少来源进程退出凭据；未重启')
                candidate = operation['candidate']
                receipt = _verify(candidate, operation['recovery'], operation['recovery_project'], 'validate', operation['operation_id'])
                operation['receipt'] = receipt
                if receipt['mode'] == 'strict':
                    suffix = ''.join(Path(receipt['path']).suffixes) or '.checkpoint'
                    resume_path = pin(receipt, store.root.parent / 'checkpoints' / ('relocate-' + operation['operation_id'] + suffix))
                    run['resume_path'] = resume_path
                    run['resume_tokens'] = receipt.get('tokens_seen')
                    run['resume_step'] = receipt.get('step')
                else:
                    run.pop('resume_path', None)
                    run.pop('resume_tokens', None)
                    run.pop('resume_step', None)
                if (operation.get('recovery') or {}).get('elapsed_clock') == 'attempt' or receipt.get('elapsed_clock') == 'attempt':
                    from .metric_history import migration_elapsed_offset
                    offset = migration_elapsed_offset(Path(run['remote_path']), run.get('attempts', []))
                    if offset is not None:
                        run['pending_elapsed_offset'] = offset
                for attempt in run.get('attempts', []):
                    if attempt['attempt_id'] == operation['source_attempt_id']:
                        attempt.setdefault('snapshot', {k: operation['source_snapshot'].get(k) for k in ('id', 'path')})
                        attempt.setdefault('gpu_ids', operation['source_gpu_ids'])
                for key in ('snapshot', 'schema', 'project', 'code', 'resolved_parameters'):
                    run[key] = candidate[key]
                run.update(status='queued', requested_gpu_ids=operation['target_gpu_ids'], stop_requested=None)
                run.pop('stop_reason', None)
                state['queue'] = [run['run_id']] + [identity for identity in state['queue'] if identity != run['run_id']]
                operation.update(phase='queued', updated_at=time.time())
                emit(state, 'reconfigure_recovering', run, {'operation_id': operation['operation_id']})
            elif operation['phase'] == 'queued':
                if run.get('attempt_id') != operation['source_attempt_id']:
                    operation.update(phase='starting', target_attempt_id=run['attempt_id'], updated_at=time.time())
                elif run.get('status') != 'queued' or run['run_id'] not in state['queue']:
                    raise AgentError('RECONFIGURE_QUEUE', '迁移恢复队列已被更改；未重复提交')
            if operation['phase'] == 'starting':
                if run.get('attempt_id') != operation['target_attempt_id']:
                    raise AgentError('RECONFIGURE_ATTEMPT', '恢复执行尝试已变化')
                if run['status'] == 'running' and run.get('identity') and alive(run['identity']):
                    operation.update(phase='ready', gpu_ids=run['gpu_ids'], updated_at=time.time())
                    run.pop('reconfigure_operation_id', None)
                    run.pop('requested_gpu_ids', None)
                    emit(state, 'reconfigure_ready', run, public(operation))
                elif run['status'] not in ('starting', 'running'):
                    raise AgentError('RECONFIGURE_START', '恢复进程未成功运行，原目录及恢复文件已保留')
        except Exception as exc:
            _fail(operation, exc)
            emit(state, 'reconfigure_failed', run, {'operation_id': operation['operation_id'], 'error': str(exc)})


def status(state, operation_id):
    operation = state.get('reconfigurations', {}).get(operation_id)
    if not operation:
        raise AgentError('RECONFIGURE_NOT_FOUND', '迁移操作不存在')
    return public(operation)


def wait(root, payload):
    from .state import Store
    seconds = payload.get('timeout_s', 1800)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0 or seconds > 86400:
        raise AgentError('RECONFIGURE_TIMEOUT', '等待期限必须在 0 到 86400 秒之间')
    store = Store(root)
    deadline = time.monotonic() + seconds
    while True:
        with store.transaction(write=False) as state:
            result = status(state, payload.get('operation_id'))
        if result['phase'] in FINAL_PHASES:
            return result
        if time.monotonic() >= deadline:
            return dict(result, wait_timed_out=True)
        time.sleep(min(1, max(0, deadline - time.monotonic())))
