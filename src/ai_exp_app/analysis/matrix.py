"""Validate project catalogs and serve the desktop's consolidated result matrix."""
import sqlite3
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DEFAULT_METRICS = ('AA', 'BWT', 'FT', 'AFR')
DEFAULT_SEEDS = (42, 43, 44)
DEFAULT_BASE_MODEL = 'Llama-3-8B-Instruct'
Score = Annotated[float, Field(allow_inf_nan=False)]
LearningRate = Annotated[float, Field(gt=0, allow_inf_nan=False),
                         AfterValidator(lambda value: float(format(value, '.15g')))]


class Entry(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')


class Model(Entry):
    id: Text
    label: Text


class BaseModelSpec(Model):
    protocol: Text | None = None


class Task(Model):
    orders: Annotated[list[Text], Field(min_length=1)]


class Address(Entry):
    base_model: Text | None = None
    task: Text
    model: Text
    scale: Text


class Configuration(Address):
    param: Text
    lr: LearningRate


class Record(Configuration):
    split: Literal['dev', 'test']
    seed: int
    order: Text
    metrics: dict[Text, Score]
    source: Text


Epoch = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Activity(Address):
    param: Text
    split: Literal['dev', 'test']
    seed: int
    order: Text
    lr: LearningRate | None = None
    machine: Text
    run_id: Text
    lane: Text | None = None
    marker: Text | None = None
    position: Annotated[int, Field(ge=0)] | None = None
    slot: Literal['current', 'waiting'] | None = None
    observed_at: Epoch | None = None
    status: Literal['running', 'queued', 'failed', 'stopped', 'completed', 'submitting', 'unknown'] | None = None
    checked_at: Epoch | None = None
    stale: bool = False


class Unavailable(Address):
    param: Text | None = None
    reason: Text


class Default(Configuration):
    preferred: bool = False
    selection: Literal['locked', 'closed', 'manual'] | None = None
    source: Text | None = None
    candidate_lrs: list[LearningRate] | None = None


class Star(Configuration):
    selected_at: Epoch


class CacheInfo(Entry):
    saved_at: Epoch | None
    stale: bool


def unique(values, label):
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f'Duplicate {label}: {value}')
        seen.add(value)
    return seen


class Catalog(Entry):
    version: int
    base_models: list[BaseModelSpec] | None = None
    tasks: list[Task]
    models: list[Model]
    scales: list[Text]
    metrics: list[Text] | None = None
    dev_metrics: list[Text] | None = None
    seeds: list[int] | None = None
    dev_seeds: list[int] | None = None
    records: list[Record]
    defaults: list[Default]
    published_defaults: list[Default] | None = Field(default=None, exclude=True)
    stars: list[Star] = Field(default_factory=list, exclude=True)
    activity: list[Activity] = Field(default_factory=list)
    unavailable: list[Unavailable] = Field(default_factory=list)
    metric_notes: dict[Text, Text] = Field(default_factory=dict)
    warnings: list[Text] = Field(default_factory=list, exclude=True)
    cache_info: CacheInfo | None = Field(default=None, exclude=True)

    def check(self):
        if self.version != 1:
            raise ValueError('Expected matrix version 1')
        unique((task.id for task in self.tasks), 'task')
        orders = {task.id: unique(task.orders, f'order in {task.id}') for task in self.tasks}
        models = unique((model.id for model in self.models), 'model')
        scales = unique(self.scales, 'scale')
        allowed_metrics = unique(self.metrics, 'metric') if self.metrics is not None else set(DEFAULT_METRICS)
        if self.metrics is not None and not allowed_metrics:
            raise ValueError('Expected at least one metric')
        if self.dev_metrics is not None:
            dev_m = unique(self.dev_metrics, 'dev_metric')
            if not dev_m or not dev_m <= allowed_metrics:
                raise ValueError('dev_metrics must be a non-empty subset of metrics')
        allowed_seeds = unique(self.seeds, 'seed') if self.seeds is not None else set(DEFAULT_SEEDS)
        if self.seeds is not None and not allowed_seeds:
            raise ValueError('Expected at least one seed')
        if self.dev_seeds is not None:
            dev_s = unique(self.dev_seeds, 'dev_seed')
            if not dev_s or not dev_s <= allowed_seeds:
                raise ValueError('dev_seeds must be a non-empty subset of seeds')
        unknown_notes = set(self.metric_notes) - allowed_metrics
        if unknown_notes:
            raise ValueError(f'Unknown metric in metric_notes: {sorted(unknown_notes)[0]}')

        def configuration(row):
            if row.task not in orders or row.model not in models or row.scale not in scales:
                raise ValueError(f'Unknown task/model/scale: {row.task}, {row.model}, {row.scale}')
            return row.task, row.model, row.scale, row.param

        def observation(row):
            key = configuration(row)
            if row.order not in orders[row.task]:
                raise ValueError(f'Unknown order {row.order} for {row.task}')
            if row.seed not in allowed_seeds:
                raise ValueError(f'Unexpected seed {row.seed}; allowed: {sorted(allowed_seeds)}')
            return (*key, row.lr, row.split, row.order, row.seed)

        for row in self.records:
            extra_metrics = set(row.metrics) - allowed_metrics
            if extra_metrics:
                raise ValueError(f'Unknown metric {sorted(extra_metrics)[0]}')

        for binding in self.activity:
            count = sum(v is not None for v in (binding.lane, binding.marker, binding.position))
            if count not in (0, 3):
                raise ValueError('Activity lane, marker and position must be supplied together')
        unique(((*observation(row), row.machine, row.run_id) for row in self.activity), 'run binding')
        unique(((*configuration(row), row.reason) for row in self.unavailable), 'unavailable reason')
        unique((observation(row) for row in self.records), 'observation')
        for default in self.defaults:
            if default.selection == 'closed' and (
                not default.source or not default.candidate_lrs or default.lr not in default.candidate_lrs
            ):
                raise ValueError('A closed search needs its source and candidate learning rates')
        unique((configuration(row) for row in self.defaults), 'default learning rate')
        unique(((row.task, row.model, row.scale) for row in self.defaults if row.preferred),
               'preferred configuration')


def router(store, config):
    routes = APIRouter()

    def collect():
        from .matrix_sources import with_history
        base = store.get('matrix', 'catalog') or {
            'version': 1, 'tasks': [], 'models': [], 'scales': [], 'records': [], 'defaults': []}
        from .matrix_trials import binding_rows
        from .matrix_activity import merge_bindings
        warnings = []
        extra = binding_rows(store, config, warnings)
        if extra:
            base = {**base, 'activity':merge_bindings([*base.get('activity', []), *extra], warnings)}
        result = with_history(base, config, store)
        if warnings:
            result['warnings'] = list(dict.fromkeys([*warnings, *result.get('warnings', [])]))
        jobs = {j['request_id']: j for j in store.list('matrix_trial')}
        for row in result.get('activity', []):
            job = jobs.get(row['run_id'])
            if job and job['machine'] == row['machine'] and row.get('status') in ('unknown', None):
                if job['status'] in ('submitting', 'queued'):
                    row['status'] = 'submitting'
                elif job['status'] == 'failed':
                    row['status'] = 'failed'
                elif job['status'] == 'submitted' and job.get('run_status') in ('queued', 'running', 'completed'):
                    row.update(status=job['run_status'], checked_at=job['updated_at'], stale=True)
        return result

    def display(catalog):
        from .matrix_selection import effective
        return effective(catalog, store.list('matrix_star'))

    @routes.get('/api/matrix/cache')
    def cached():
        saved = store.get('matrix_snapshot', 'current')
        if saved:
            return {'catalog': display(saved['catalog']), 'saved_at': saved['saved_at']}
        # A pre-upgrade workspace may have a published catalog but no consolidated snapshot.
        base = store.get('matrix', 'catalog')
        if base and base.get('activity'):
            base['activity'] = [{k:v for k,v in row.items() if k not in ('status','checked_at','stale')}
                                for row in base['activity']]
        return {'catalog': display(base) if base else None, 'saved_at': None}

    @routes.get('/api/matrix')
    def show():
        started = time.time_ns()
        try:
            result = collect()
            current = display(result)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error) as exc:
            backup = cached()
            if backup['catalog'] is None:
                raise HTTPException(503, 'Matrix 刷新失败，本机尚无缓存') from exc
            last = backup['catalog']
            return {**last, 'cache_info': {'saved_at':backup['saved_at'], 'stale':True},
                    'warnings':[*last.get('warnings', []), f'Matrix 刷新失败，显示本机缓存：{str(exc)[:200]}']}
        with store.lock:
            saved = store.get('matrix_snapshot', 'current')
            if saved and saved['started_ns'] > started:
                return display(saved['catalog'])
            store.put('matrix_snapshot', 'current', {'catalog':result, 'saved_at':time.time(), 'started_ns':started})
        return current

    @routes.put('/api/matrix/stars')
    def star(selection: Configuration):
        from .matrix_selection import set_star
        return set_star(store, show(), selection)

    @routes.delete('/api/matrix/stars')
    def unstar(selection: Configuration):
        from .matrix_selection import clear_star
        return clear_star(store, selection)

    @routes.post('/api/matrix')
    def replace(body: dict):
        try:
            catalog = Catalog.model_validate(body)
            if catalog.published_defaults is not None:
                catalog.defaults = catalog.published_defaults
            catalog.defaults = [r for r in catalog.defaults if r.selection != 'manual']
            catalog.check()
        except ValidationError as exc:
            raise HTTPException(422, exc.errors(include_input=False, include_context=False,
                                               include_url=False)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        store.put('matrix', 'catalog', catalog.model_dump(exclude_unset=True))
        return {'records': len(catalog.records), 'defaults': len(catalog.defaults)}

    return routes
