"""Project-independent physical GPU moves through the managed remote runner."""
import copy
import re
import time
import uuid

from fastapi import HTTPException

from ai_exp_app.projects.api import project_payload


OPTIONS = {'gpu_ids', 'dry_run', 'confirmed', 'request_id', 'refresh_code'}


def gpu_ids(value):
    if (not isinstance(value, list) or not value or len(value) > 128
            or any(type(item) is not int or item < 0 for item in value)
            or len(value) != len(set(value))):
        raise HTTPException(422, 'GPU 编号必须是互不重复的非负整数列表')
    return value


def operation_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value):
        raise HTTPException(422, '操作 ID 必须为 1–100 位字母、数字、下划线或连字符')
    return value


def register_routes(router, service, remote):
    store = service.store

    def recovery_for(run, alias):
        project = store.get('projects', run.get('project_id', ''))
        if project is None:
            # Frozen strict-resume support remains usable without a current favorite.
            return {}
        if project.get('ssh_alias', alias) != alias:
            raise HTTPException(409, '实验与当前登记项目位于不同主机')
        profile = project.get('config', {}).get('integration')
        if profile is None:
            schema = remote(alias, 'read_schema', {
                **project_payload(store, project),
                'code': project.get('code', {'kind': 'working_tree', 'ref': None})})
            profile = schema.get('integration', {})
        if not isinstance(profile, dict):
            raise HTTPException(422, '项目接入声明必须为对象')
        execution = {**project_payload(store, project),
                     'code': project.get('code', {'kind': 'working_tree', 'ref': None})}
        original_path = run.get('project', {}).get('path') or run.get('project', {}).get('remote_path')
        if original_path and execution.get('path', '').rstrip('/') != original_path.rstrip('/'):
            raise HTTPException(409, '登记项目目录与原实验代码来源不一致')
        result = {'recovery_project': execution}
        if profile.get('reconfigure') is not None:
            result['recovery'] = copy.deepcopy(profile['reconfigure'])
        return result

    def remember(record, result):
        if (not isinstance(result, dict) or result.get('operation_id') != record['id']
                or result.get('run_id') != record['run_id']):
            raise HTTPException(502, '云端换卡回执与请求身份不一致')
        store.put('reconfigurations', record['id'], {
            **record, 'operation': result, 'updated_at': time.time()})
        return result

    @router.post('/runs/{id}/reconfigure')
    def reconfigure(id: str, body: dict):
        if set(body) - OPTIONS:
            raise HTTPException(422, '换卡仅接受 GPU 编号和操作选项；恢复配置由登记项目提供')
        requested = gpu_ids(body.get('gpu_ids'))
        for field in ('dry_run', 'refresh_code'):
            if field in body and type(body[field]) is not bool:
                raise HTTPException(422, field + ' 必须为布尔值')
        dry_run = body.get('dry_run', False)
        if not dry_run and body.get('confirmed') is not True:
            raise HTTPException(409, '换卡需要确认保存并重启此实验')
        run = service.run(id)
        alias = run.get('ssh_alias') or service.alias()
        if dry_run:
            payload = {'run_id': id, 'gpu_ids': requested, 'refresh_code': body.get('refresh_code', False),
                       **recovery_for(run, alias)}
            return remote(alias, 'reconfigure_preview', payload)
        identity = operation_id(body.get('request_id') or str(uuid.uuid4()))
        existing = store.get('reconfigurations', identity)
        # Project discovery can use SSH; never hold the local database lock across it.
        recovery = {} if existing else recovery_for(run, alias)
        with store.lock:
            record = store.get('reconfigurations', identity)
            if record:
                if (record['run_id'] != id or record['payload']['gpu_ids'] != requested
                        or record['payload'].get('refresh_code', False) != body.get('refresh_code', False)
                        or record['alias'] != alias):
                    raise HTTPException(409, '此换卡请求 ID 已用于其他实验、GPU、代码版本或主机')
            else:
                payload = {'run_id': id, 'gpu_ids': requested, 'confirmed': True,
                           'refresh_code': body.get('refresh_code', False), **recovery}
                record = {'id': identity, 'run_id': id, 'alias': alias,
                          'payload': payload, 'created_at': time.time()}
                store.put('reconfigurations', identity, record)
        return remember(record, remote(record['alias'], 'run_reconfigure', record['payload'], identity))

    def request(identity):
        operation_id(identity)
        record = store.get('reconfigurations', identity)
        if not record:
            raise HTTPException(404, '当前工作空间没有此换卡操作回执')
        return record

    @router.get('/reconfigurations/{identity}')
    def status(identity: str):
        record = request(identity)
        return remember(record, remote(record['alias'], 'reconfigure_status', {'operation_id': identity}))

    @router.post('/reconfigurations/{identity}/wait')
    def wait(identity: str, body: dict = {}):
        if set(body) - {'timeout_s'}:
            raise HTTPException(422, '等待只接受 timeout_s')
        timeout = body.get('timeout_s', 1800)
        if type(timeout) is not int or not 1 <= timeout <= 86400:
            raise HTTPException(422, '等待时限必须为 1–86400 秒整数')
        record = request(identity)
        return remember(record, remote(record['alias'], 'reconfigure_wait', {
            'operation_id': identity, 'timeout_s': timeout}))
