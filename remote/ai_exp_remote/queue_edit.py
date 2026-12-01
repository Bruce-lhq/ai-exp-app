"""Durable queued-task edits, guarded by the scheduler's state transaction."""
import copy
import json
import time
import uuid
from .state import AgentError, emit
from .scheduler import choose_gpus


def change(state, operation, payload, validate):
    identity = payload.get('run_id')
    run = state['runs'].get(identity)
    if not run or identity not in state['queue'] or run['status'] != 'queued':
        raise AgentError('QUEUE_STATE', '实验已启动或不在等待队列中，不能修改')
    owner = payload.get('owner')
    if not isinstance(owner, str) or not owner or len(owner) > 128:
        raise AgentError('EDIT_OWNER', '缺少编辑设备标识')
    edit = run.get('edit')
    if operation == 'queue_edit_begin':
        if edit and edit['owner'] != owner:
            raise AgentError('EDIT_LOCKED', '另一设备正在编辑此任务，请先在原设备保存或取消修改')
        if not edit:
            run['edit'] = dict(owner=owner, token=uuid.uuid4().hex, revision=0,
                started_at=time.time(), draft=dict(display_name=run['display_name'],
                    parameters=copy.deepcopy(run['parameters']), inputs={}))
            emit(state, 'queue_edit_started', run)
        return run
    if operation == 'queue_edit_cancel':
        if edit and edit['owner'] != owner and payload.get('confirmed') is not True:
            raise AgentError('EDIT_LOCKED', '另一设备正在编辑，取消其修改需要确认')
        run.pop('edit', None)
        emit(state, 'queue_edit_cancelled', run)
        return run
    if not edit or edit['owner'] != owner or edit['token'] != payload.get('token'):
        raise AgentError('EDIT_LOCKED', '编辑已被取消或由另一设备接管，草稿仍保留在本机')
    if type(payload.get('revision')) is not int or edit['revision'] != payload['revision']:
        raise AgentError('EDIT_CONFLICT', '此任务的草稿已更新，请重新打开修改，避免覆盖新内容')
    draft = payload.get('draft')
    if (not isinstance(draft, dict) or not isinstance(draft.get('display_name'), str)
            or not isinstance(draft.get('parameters'), dict)
            or not isinstance(draft.get('inputs', {}), dict)):
        raise AgentError('EDIT_DRAFT', '编辑草稿格式无效')
    if len(json.dumps(draft, allow_nan=False).encode()) > 262144:
        raise AgentError('EDIT_DRAFT', '编辑草稿超过大小限制')
    if operation == 'queue_edit_draft':
        edit['draft'] = copy.deepcopy(draft)
        edit['revision'] += 1
        return {'revision': edit['revision']}
    name = draft['display_name'].strip()
    if not name:
        raise AgentError('EDIT_NAME', '请填写实验名称')
    candidate = copy.deepcopy(run)
    candidate.update(display_name=name, parameters=copy.deepcopy(draft['parameters']))
    count = candidate['parameters'].get('runtime', {}).get('gpu_count')
    choose_gpus(count, [])
    candidate['gpu_count'] = count
    candidate['resolved_parameters'] = validate(candidate)
    candidate.pop('edit', None)
    candidate['edited_at'] = time.time()
    state['runs'][identity] = candidate
    emit(state, 'queue_updated', candidate)
    return candidate
