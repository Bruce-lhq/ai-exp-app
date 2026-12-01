"""Combine normalized catalogs already downloaded by history synchronization."""
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

from ..db import matrix_histories
from ..history.sync import MATRIX_FILE_LIMIT
from .matrix_local import local_index, machine_source, workspaces as registered_workspaces
from .matrix import Catalog
from .matrix_activity import merge_bindings, resolve_activity


def cached_catalogs(config, warnings, store=None):
    workspaces = {config.data_dir: config}
    for profile in registered_workspaces(config,store,warnings).values():
        workspaces.setdefault(profile.data_dir, profile)
    for directory, workspace in workspaces.items():
        histories = local_index(workspace,store,'histories',
                                lambda path:[list(row) for row in matrix_histories(path)],warnings)
        source,readable = machine_source(workspace,store,warnings)
        for identity, cache_dir in histories:
            cache_key = json.dumps([str(directory.resolve()), source, identity, cache_dir],sort_keys=True)
            try:
                if not readable:
                    raise OSError('设备配置暂不可用')
                folder = Path(cache_dir).resolve(strict=True)
                file = folder / 'matrix.json'
                if not folder.is_relative_to(workspace.cache_root.resolve()) or file.is_symlink():
                    raise ValueError('Invalid matrix cache path')
                if not file.is_file():
                    raise ValueError('Missing matrix cache file')
                with file.open('rb') as stream:
                    data = stream.read(MATRIX_FILE_LIMIT + 1)
                if len(data) > MATRIX_FILE_LIMIT:
                    raise ValueError('matrix.json exceeds 2 MiB')
                digest = hashlib.sha256(data).hexdigest()
                saved = store.get('matrix_history_cache', cache_key) if store else None
                if saved and saved['digest'] == digest:
                    yield identity, saved['catalog']
                    continue
                catalog = Catalog.model_validate(json.loads(data))
                catalog.check()
                value = catalog.model_dump(exclude_unset=True)
                if store:
                    store.put('matrix_history_cache', cache_key, {'digest':digest, 'catalog':value})
                yield identity, value
            except (OSError, ValueError, TypeError) as exc:
                saved = store.get('matrix_history_cache', cache_key) if store else None
                message = f'{identity}/matrix.json: {str(exc)[:240]}'
                if saved:
                    yield identity, saved['catalog']
                    message += '。显示上次成功读取的结果。'
                warnings.append(message)


def merge(catalogs, warnings):
    tasks, models, scales, notes, base_models = {}, {}, {}, {}, {}
    custom_metrics, custom_dev_metrics, custom_seeds, custom_dev_seeds = {}, {}, {}, {}
    observations, choices = {}, defaultdict(list)
    activity, unavailable = [], {}
    disputed_scores, disputed_metrics = set(), set()
    for source, catalog in catalogs:
        incompatible = set()
        for task in catalog['tasks']:
            known = tasks.setdefault(task['id'], task)
            if known['orders'] != task['orders']:
                incompatible.add(task['id'])
                warnings.append(f'{source}: {task["id"]} 的顺序定义冲突，已跳过该来源中此任务的数据')
        for model in catalog['models']:
            models.setdefault(model['id'], model)
        for bm in catalog.get('base_models') or []:
            if isinstance(bm, dict) and bm.get('id'):
                base_models.setdefault(bm['id'], bm)
        scales.update(dict.fromkeys(catalog['scales']))
        if catalog.get('metrics'):
            custom_metrics.update(dict.fromkeys(catalog['metrics']))
        if catalog.get('dev_metrics'):
            custom_dev_metrics.update(dict.fromkeys(catalog['dev_metrics']))
        if catalog.get('seeds'):
            custom_seeds.update(dict.fromkeys(catalog['seeds']))
        if catalog.get('dev_seeds'):
            custom_dev_seeds.update(dict.fromkeys(catalog['dev_seeds']))
        for metric, note in catalog.get('metric_notes', {}).items():
            if notes.setdefault(metric, note) != note and metric not in disputed_metrics:
                disputed_metrics.add(metric)
                warnings.append(f'{source}: {metric} 定义冲突，已隐藏此指标')
        activity.extend(row for row in catalog.get('activity', []) if row['task'] not in incompatible)
        for row in catalog.get('unavailable', []):
            if row['task'] not in incompatible:
                key = tuple(row.get(k) for k in ('base_model', 'task', 'model', 'scale', 'param', 'reason'))
                unavailable[key] = row
        for row in catalog['records']:
            if row['task'] in incompatible:
                continue
            key = (row.get('base_model'), *(row[field] for field in ('task', 'model', 'scale', 'param', 'lr', 'split', 'order', 'seed')))
            if key not in observations:
                observations[key] = ({**row, 'metrics': {}}, {})
            result, sources = observations[key]
            sources[row['source']] = None
            for metric, value in row['metrics'].items():
                scores = result['metrics']
                if (key, metric) in disputed_scores:
                    continue
                if not math.isclose(scores.setdefault(metric, value), value, rel_tol=0, abs_tol=1e-9):
                    del scores[metric]
                    disputed_scores.add((key, metric))
                    warnings.append(f'{metric} 分数冲突，已留空：{key}（{", ".join(sources)}）')
        for row in catalog['defaults']:
            if row['task'] in incompatible or row.get('selection') == 'manual':
                continue
            key = (row.get('base_model'), *(row[field] for field in ('task', 'model', 'scale', 'param')))
            choices[key].append(row)

    selections = {}
    priorities = {'locked': 2, 'closed': 1}
    for key, rows in choices.items():
        priority = max(priorities.get(row.get('selection'), 0) for row in rows)
        strongest = [row for row in rows if priorities.get(row.get('selection'), 0) == priority]
        if len({row['lr'] for row in strongest}) != 1:
            warnings.append(f'学习率选择冲突，已留空：{key}')
            continue
        selections[key] = dict(strongest[0])
        if any(row.get('preferred') for row in strongest):
            selections[key]['preferred'] = True

    records = []
    for row, sources in observations.values():
        for metric in disputed_metrics:
            row['metrics'].pop(metric, None)
        row['source'] = ', '.join(sources)
        records.append(row)
    preferred = defaultdict(list)
    for key, row in selections.items():
        if row.get('preferred'):
            preferred[key[:4]].append(row)
    for family, rows in preferred.items():
        if len(rows) > 1:
            warnings.append(f'模型的默认参数组合冲突：{family}')
            for row in rows:
                row['preferred'] = False
    result = dict(version=1, tasks=list(tasks.values()), models=list(models.values()), scales=list(scales),
                  records=records, defaults=list(selections.values()))
    if base_models:
        result['base_models'] = list(base_models.values())
    if custom_metrics:
        result['metrics'] = [m for m in custom_metrics if m not in disputed_metrics]
    if custom_dev_metrics:
        result['dev_metrics'] = [m for m in custom_dev_metrics if m not in disputed_metrics]
    if custom_seeds:
        result['seeds'] = list(custom_seeds)
    if custom_dev_seeds:
        result['dev_seeds'] = list(custom_dev_seeds)
    if activity:
        result['activity'] = merge_bindings(activity, warnings)
    if unavailable:
        result['unavailable'] = list(unavailable.values())
    if notes:
        result['metric_notes'] = {k: v for k, v in notes.items() if k not in disputed_metrics}
    if warnings:
        result['warnings'] = warnings
    return result


def with_history(base, config, store=None):
    warnings = []
    sources = list(cached_catalogs(config, warnings, store))
    scored = {}
    if store:
        from .matrix_legacy import catalogs
        try:
            sources.extend(catalogs(store, config, base, warnings, scored))
            warnings.extend((store.get('system','matrix_legacy_errors') or {}).get('warnings',[]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            warnings.append(f'Matrix source registry: {str(exc)[:240]}')
    if sources:
        base = merge([('matrix import', base), *sources], warnings)
    elif warnings:
        base = {**base, 'warnings': warnings}
    return resolve_activity(base, config, store, scored)
