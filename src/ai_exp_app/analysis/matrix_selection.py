"""Select the displayed learning rate from user stars and verified project defaults."""
from collections import defaultdict
import json
import time

from fastapi import HTTPException

GROUP = ('task', 'model', 'scale', 'param')
DEFAULT_BASE_MODEL = 'Llama-3-8B-Instruct'
OPEN = {'submitting', 'queued', 'running', 'unknown'}


def group(row):
    return (row.get('base_model') or DEFAULT_BASE_MODEL, *(row[k] for k in GROUP))


def dev_rates(catalog):
    rates = defaultdict(set)
    primary = (catalog.get('dev_metrics') or catalog.get('metrics') or ['AA'])[0]
    for r in catalog['records']:
        if r['split'] == 'dev' and primary in r['metrics']:
            rates[group(r)].add(r['lr'])
    return rates


def effective(catalog, stars):
    published = catalog['defaults']
    live = defaultdict(list)
    for r in catalog.get('activity', []):
        if r['split'] == 'dev' and r.get('status', 'unknown') in OPEN:
            live[group(r)].append(r)
    scores = dev_rates(catalog)
    defaults = {}
    for row in published:
        key = group(row)
        if row.get('selection') is None and live[key]:
            continue
        if row.get('selection') == 'closed':
            coverage = set(row.get('candidate_lrs') or [])
            if live[key] or (coverage and scores[key] - coverage):
                continue
        defaults[key] = row

    visible = []
    families = {}
    tasks = {t['id'] for t in catalog['tasks']}
    models = {m['id'] for m in catalog['models']}
    for star in sorted(stars, key=lambda r:r['selected_at']):
        if star['task'] not in tasks or star['model'] not in models or star['scale'] not in catalog['scales']:
            continue
        key = group(star)
        visible.append(star)
        families[key[:4]] = key
        extra_bm = {'base_model': star['base_model']} if star.get('base_model') else {}
        defaults[key] = {**extra_bm, **{k:star[k] for k in (*GROUP,'lr')}, 'selection':'manual', 'source':'Matrix 手动标星'}
    for key, row in list(defaults.items()):
        if key[:4] in families:
            defaults[key] = {**row, 'preferred':key == families[key[:4]]}
    result = {**catalog, 'defaults':list(defaults.values())}
    if visible:
        result['stars'] = visible
    if result['defaults'] != published:
        result['published_defaults'] = published
    return result


def set_star(store, catalog, selection):
    row = selection.model_dump()
    key = group(row)
    eligible = row['lr'] in dev_rates(catalog).get(key, ()) or any(
        r['split'] == 'dev' and group(r) == key and r.get('lr') == row['lr'] for r in catalog.get('activity', []))
    if not eligible:
        raise HTTPException(422, '只能选择该参数配置下已登记的具体 dev 学习率')
    identity = json.dumps(key, ensure_ascii=False)
    with store.lock:
        return store.put('matrix_star', identity, {**row, 'selected_at':time.time()})


def clear_star(store, selection):
    key = json.dumps(group(selection.model_dump()), ensure_ascii=False)
    with store.lock:
        current = store.get('matrix_star', key)
        if current and current['lr'] != selection.lr:
            raise HTTPException(409, '该配置的星标已变更，请刷新后再取消')
        store.delete('matrix_star', key)
    return {'removed':True}
