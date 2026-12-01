"""Durable, nonblocking dispatch of one or more Matrix cells through the normal scheduler."""
import threading
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from ..client import APIError, Client
from ..cli_batch_runs import validate_code
from ..db import read_document, read_documents
from ..machines import profiles
from ..platform_runtime import start_service
from .matrix import Address, Entry, LearningRate, Text

Ident = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')]
Seed = Annotated[int, Field(ge=0)]
DEFAULT_FIELD_MAP = {
    'task': 'benchmark',
    'model': 'method',
    'scale': 'scale',
    'param': 'param',
    'split': 'split',
    'order': 'order',
    'seed': 'seed',
    'lr': 'lr',
}


def resolve_field_map(custom: dict[str, str] | None = None) -> dict[str, str]:
    merged = {**DEFAULT_FIELD_MAP, **(custom or {})}
    unknown = set(merged) - set(DEFAULT_FIELD_MAP)
    if unknown:
        raise ValueError(f'Unknown Matrix coordinate field: {sorted(unknown)[0]}')
    if len(set(merged.values())) != len(merged):
        raise ValueError('field_map target parameter names must be distinct')
    return merged


class Candidate(Address):
    param: Text
    split: Literal['dev', 'test']
    order: Text
    seed: Seed
    lr: LearningRate


class Trial(Candidate):
    machine: Ident
    request_id: Ident


class TrialBatch(Entry):
    items: Annotated[list[Trial], Field(min_length=1, max_length=64)]


class Capability(Address):
    param: Text
    split: Literal['dev', 'test']
    orders: Annotated[list[Text], Field(min_length=1)]
    seeds: Annotated[list[Seed], Field(min_length=1)]
    lr: LearningRate | None = None


class Target(Entry):
    project_id: Ident
    rows: Annotated[list[Capability], Field(min_length=1)]
    code: dict
    field_map: dict[Text, Text] | None = None


def devices(config):
    return profiles(config) or {config.local_settings['ssh_alias']: config}


def compatible(row, filters):
    for key, value in filters.items():
        if value is None:
            continue
        if key in ('order', 'seed'):
            if value not in row[key + 's']:
                return False
        elif key == 'lr' and row.get('lr') is None:
            continue
        elif row.get(key) != value:
            return False
    return True


def observe_run(store, run):
    parameters = run.get('parameters')
    training = parameters.get('training') if isinstance(parameters, dict) else None
    contract = ((run.get('project') or {}).get('integration') or {}).get('matrix')
    if run.get('project_id') and (training == {} or contract):
        # A registered group's frozen plan supplies the per-trial coordinates.
        store.put('matrix_group_runs', run['id'], dict(run_id=run['id'], project_id=run['project_id'],
                  contract=contract, snapshot=(run.get('snapshot') or {}).get('id')))
        if contract and not store.get('system', 'matrix_group_publisher'):
            store.put('system', 'matrix_group_publisher', {'enabled': True})
    if not isinstance(training, dict):
        return
    candidate_maps = [DEFAULT_FIELD_MAP]
    for target_spec in store.list('matrix_target'):
        if target_spec.get('field_map') and target_spec.get('project_id') == run.get('project_id'):
            candidate_maps.insert(0, resolve_field_map(target_spec['field_map']))
    for fmap in candidate_maps:
        if set(fmap.values()) <= training.keys():
            address = {coord: training[param_key] for coord, param_key in fmap.items()}
            try:
                cell = Candidate.model_validate(address).model_dump()
            except ValueError:
                continue
            store.put('matrix_candidates', run['id'], dict(cell, project_id=run['project_id'], run_id=run['id']))
            return


def binding_rows(store, config, warnings=None):
    from .matrix_local import local_index, workspaces
    warnings = [] if warnings is None else warnings
    found = {}
    registered = workspaces(config, store, warnings)
    for target in store.list('matrix_target'):
        machine = target['machine']
        profile = registered.get(machine)
        if profile is None:
            continue
        candidates = local_index(profile, store, 'candidates:' + target['project_id'], lambda path: list(
            read_documents(path, ('matrix_candidates',), timeout=.05).get('matrix_candidates', {}).values()), warnings)
        project_ids = {target['project_id'], *target.get('previous_projects', [])}
        for record in candidates:
            identity = record['run_id']
            if record['project_id'] in project_ids:
                row = {k: v for k, v in record.items() if k != 'project_id'}
                found[machine, identity] = dict(row, machine=machine)
    for job in store.list('matrix_trial'):
        a = dict(job['cell'], machine=job['machine'], run_id=job['request_id'])
        found.setdefault((job['machine'], job['request_id']), a)
    return list(found.values())


def deliver(profile, plan):
    client = Client(start_service(profile)['url'])
    result = client.post('/api/runs/batch', plan)
    row = result['items'][0]
    if row.get('request_id') != plan['items'][0]['request_id']:
        raise ValueError('调度器回执与请求 ID 不匹配')
    if row['state'] == 'submitted':
        return {'status': 'submitted', 'run_id': row['request_id'], 'run_status': row.get('run_status')}
    if result.get('validation_errors'):
        return {'status': 'failed', 'error': str(result['validation_errors'])}
    return {'status': 'unknown', 'error': str(row.get('error') or result.get('preflight_error') or '等待调度器确认')}


class TrialQueue:
    def __init__(self, store, config):
        self.store, self.config = store, config
        self.lock = threading.RLock()
        self.workers = set()

    def targets(self, **filters):
        targets = []
        for machine in devices(self.config):
            spec = self.store.get('matrix_target', machine)
            rows = [r for r in spec['rows'] if compatible(r, filters)] if spec else []
            reason = None if rows else ('此设备没有该配方的已登记运行条件' if spec else '此设备尚未配置 Matrix 项目')
            entry = dict(machine=machine, available=bool(rows), rows=rows, reason=reason)
            if spec and spec.get('field_map'):
                entry['field_map'] = spec['field_map']
            targets.append(entry)
        return {'targets': targets}

    def configure(self, machine, spec):
        profile = devices(self.config).get(machine)
        if not profile or not read_document(profile.data_dir / 'app.sqlite3', 'projects', spec.project_id):
            raise HTTPException(422, '设备或该设备下的项目尚未登记')
        try:
            code = validate_code(spec.code)
            fmap = resolve_field_map(spec.field_map) if spec.field_map else None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if any(r.split == 'test' and r.lr is None for r in spec.rows):
            raise HTTPException(422, '测试配方需要已锁定的学习率')
        with self.lock:
            previous = self.store.get('matrix_target', machine) or {}
            history = set(previous.get('previous_projects', []))
            if previous.get('project_id'):
                history.add(previous['project_id'])
            history.discard(spec.project_id)
            doc = {**spec.model_dump(exclude_none=True), 'code': code,
                   'machine': machine, 'previous_projects': sorted(history)}
            if fmap:
                doc['field_map'] = fmap
            self.store.put('matrix_target', machine, doc)
        return {'machine': machine, 'project_id': spec.project_id, 'rows': len(spec.rows)}

    def launch(self, request: Trial):
        cell = request.model_dump(exclude={'machine', 'request_id'})
        machine, identity = request.machine, request.request_id
        with self.lock:
            job = self.store.get('matrix_trial', identity)
            if job:
                if job['cell'] != cell or job['machine'] != machine:
                    raise HTTPException(409, '该请求 ID 已关联其他实验')
                if job['status'] != 'unknown':
                    return self.public(job)
            else:
                spec = self.store.get('matrix_target', machine)
                if (machine not in devices(self.config) or not spec or
                        not any(compatible(row, cell) for row in spec['rows'])):
                    raise HTTPException(422, '此设备未登记该实验配方或该测试学习率')
                fmap = resolve_field_map(spec.get('field_map'))
                training = {fmap[coord]: value for coord, value in cell.items() if coord in fmap and value is not None}
                from .matrix_naming import format_matrix_cell_label
                item = dict(request_id=identity, display_name=format_matrix_cell_label(cell),
                            parameters={'training': training, 'runtime': {'gpu_count': 1}})
                plan = dict(version=1, kind='run-batch', batch_id=identity, project_id=spec['project_id'],
                            mode='queue', code=spec['code'], items=[item])
                job = dict(request_id=identity, machine=machine, cell=cell, plan=plan)
            job.update(status='queued', updated_at=time.time())
            job.pop('error', None)
            self.store.put('matrix_trial', identity, job)
            self.start(machine)
            return self.public(job)

    def launch_batch(self, batch: TrialBatch):
        seen_ids = set()
        for item in batch.items:
            if item.request_id in seen_ids:
                raise HTTPException(422, f'重复的请求 ID：{item.request_id}')
            seen_ids.add(item.request_id)
        # Pre-validate all items before writing so a bad row doesn't partially enqueue.
        with self.lock:
            known_devices = devices(self.config)
            for item in batch.items:
                cell = item.model_dump(exclude={'machine', 'request_id'})
                existing = self.store.get('matrix_trial', item.request_id)
                if existing:
                    if existing['cell'] != cell or existing['machine'] != item.machine:
                        raise HTTPException(409, f'请求 ID {item.request_id} 已关联其他实验')
                    continue
                spec = self.store.get('matrix_target', item.machine)
                if (item.machine not in known_devices or not spec or
                        not any(compatible(row, cell) for row in spec['rows'])):
                    raise HTTPException(422, f'设备 {item.machine} 未登记该实验配方或学习率：{cell}')
            results = [self.launch(item) for item in batch.items]
        return {'items': results, 'count': len(results)}

    @staticmethod
    def public(job):
        return {k: v for k, v in job.items() if k != 'plan'}

    def recover(self):
        for job in self.store.list('matrix_trial'):
            if job['status'] in ('queued', 'submitting'):
                self.start(job['machine'])

    def start(self, machine):
        with self.lock:
            if machine not in self.workers:
                self.workers.add(machine)
                threading.Thread(target=self.work, args=(machine,), daemon=True, name='matrix-submit-' + machine).start()

    def work(self, machine):
        while True:
            with self.lock:
                job = next((j for j in self.store.list('matrix_trial') if j['machine'] == machine and
                            j['status'] in ('queued', 'submitting')), None)
                if not job:
                    self.workers.discard(machine)
                    return
                identity = job['request_id']
                job.update(status='submitting', updated_at=time.time())
                self.store.put('matrix_trial', identity, job)
            try:
                result = deliver(devices(self.config)[machine], job['plan'])
            except Exception as exc:
                rejected = isinstance(exc, APIError) and exc.status in (400, 404, 409, 422)
                result = dict(status='failed' if rejected else 'unknown', error=str(exc))
            with self.lock:
                self.store.put('matrix_trial', identity, {**job, **result, 'updated_at': time.time()})


def router(queue):
    routes = APIRouter(prefix='/api/matrix')

    @routes.get('/targets')
    def targets(task: str | None = None, model: str | None = None, scale: str | None = None,
                param: str | None = None, split: str | None = None, order: str | None = None,
                seed: int | None = None, lr: float | None = None):
        return queue.targets(task=task, model=model, scale=scale, param=param, split=split, order=order, seed=seed, lr=lr)

    @routes.put('/targets/{machine}')
    def configure(machine: str, spec: Target):
        return queue.configure(machine, spec)

    @routes.post('/trials', status_code=202)
    def launch(request: Trial):
        return queue.launch(request)

    @routes.post('/trials/batch', status_code=202)
    def launch_batch(request: TrialBatch):
        return queue.launch_batch(request)

    @routes.get('/trials/{identity}')
    def status(identity: str):
        job = queue.store.get('matrix_trial', identity)
        if job is None:
            raise HTTPException(404, 'Matrix 中没有该提交请求')
        return queue.public(job)

    return routes
