import json
import shutil

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.analysis.api import create_router
from ai_exp_app.analysis.metrics import read_metrics
from ai_exp_app.db import Store
from ai_exp_app.history.importer import enrich, import_history
from ai_exp_remote.files import metric_series


def write_rows(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


@pytest.fixture
def merged_run(tmp_path):
    source = tmp_path / 'source'
    target = tmp_path / 'target'
    source.mkdir()
    target.mkdir()
    prefix = [
        {'event': 'validation', 'tokens_seen': 0, 'optimizer_step': 0, 'elapsed_s': 10, 'val_ppl': 50},
        {'event': 'train', 'tokens_seen': 10, 'optimizer_step': 1, 'elapsed_s': 20,
         'loss': 2, 'tokens_per_second': 123.456},
        {'event': 'validation', 'tokens_seen': 10, 'optimizer_step': 1, 'elapsed_s': 25, 'val_ppl': 40},
        {'event': 'train', 'tokens_seen': 20, 'optimizer_step': 2, 'elapsed_s': 30,
         'loss': 1.8, 'tokens_per_second': 200},
        {'event': 'validation', 'tokens_seen': 20, 'optimizer_step': 2, 'elapsed_s': 30.5,
         'val_ppl': 37, 'ca/L01/T01/Rmean': .5},
        {'event': 'stopped', 'tokens_seen': 20, 'optimizer_step': 2, 'elapsed_s': 31},
    ]
    current = [
        {'event': 'continuation', 'tokens_seen': 20, 'optimizer_step': 2, 'elapsed_s': 1},
        {'event': 'validation', 'tokens_seen': 20, 'optimizer_step': 2, 'elapsed_s': 2, 'val_ppl': 36.9},
        {'event': 'train', 'tokens_seen': 30, 'optimizer_step': 3, 'elapsed_s': 5,
         'loss': 1.7, 'tokens_per_second': 321.987},
        {'event': 'validation', 'tokens_seen': 30, 'optimizer_step': 3, 'elapsed_s': 7,
         'val_ppl': 35, 'ca/L01/T01/Rmean': .9},
    ]
    write_rows(source / 'metrics.jsonl', prefix)
    shutil.copyfile(source / 'metrics.jsonl', target / 'metrics_history.jsonl')
    attempts = [{'id': 'target-attempt', 'source_index': 0, 'resume_tokens': 20}]
    manifest = {'version': 1, 'prefix_line_count': len(prefix), 'elapsed_offset': 31,
                'prefix_attempts': [{'id': 'source-attempt', 'source_index': 0}]}
    (target / 'metrics_history.json').write_text(json.dumps(manifest))
    (target / 'run.json').write_text(json.dumps({'attempts': attempts}))
    (target / 'args.json').write_text('{}')
    (target / 'train.log').write_text('0.03K/0.10K val_ppl=35 (9.99K tok/s, 1m)\n')
    write_rows(target / 'metrics.jsonl', current)
    shutil.rmtree(source)
    return target, attempts


def client_for(tmp_path, target, attempts):
    store = Store(tmp_path / 'db')
    history = import_history(store, {'kind': 'local', 'path': str(target)}, tmp_path / 'cache')
    history['attempts'] = attempts
    store.put('history', history['id'], history)
    app = FastAPI()
    app.include_router(create_router(store))
    return TestClient(app), history


def points(client, history, metric='val_ppl', axis='tokens'):
    response = client.post('/api/analysis/series', json={
        'history_ids': [history['id']], 'metric': metric, 'x_axis': axis})
    assert response.status_code == 200
    result = response.json()
    assert not result['warnings']
    return result['series'][0]['points']


@pytest.mark.parametrize('axis,positions', [
    ('tokens', [0, 10, 20, 30]), ('step', [0, 1, 2, 3]), ('elapsed_s', [10, 25, 33, 38]),
])
def test_prefix_survives_source_deletion_and_matches_live_at_boundary(merged_run, axis, positions):
    target, attempts = merged_run
    parsed = read_metrics(target / 'metrics.jsonl', 'target', attempts)
    assert not parsed['warnings']
    local = [{'x': row[axis], 'y': row['value']} for row in parsed['records'] if row['metric'] == 'val_ppl']
    remote = metric_series({'runs': [{'id': 'target', 'path': str(target)}],
                            'metric': 'val_ppl', 'axis': axis})['target']
    assert local == remote['points'] == [
        {'x': x, 'y': y} for x, y in zip(positions, [50, 40, 36.9, 35])]


def test_sync_copies_sidecars_and_json_speed_wins_over_current_log(tmp_path, merged_run):
    target, attempts = merged_run
    client, history = client_for(tmp_path, target, attempts)
    assert {'metrics_history.json', 'metrics_history.jsonl'} <= set(history['files'])
    assert {'metrics_history.json', 'metrics_history.jsonl'} <= {
        row[0] for row in enrich(history)['content_revision']}
    assert points(client, history, 'tokens_per_second') == [
        {'x': 10, 'y': 123.456}, {'x': 20, 'y': 200}, {'x': 30, 'y': 321.987}]
    assert points(client, history, 'tokens_per_second', 'step') == [
        {'x': 1, 'y': 123.456}, {'x': 2, 'y': 200}, {'x': 3, 'y': 321.987}]
    assert points(client, history, 'tokens_per_second', 'elapsed_s') == [
        {'x': 20, 'y': 123.456}, {'x': 30, 'y': 200}, {'x': 36, 'y': 321.987}]
    assert points(client, history, 'R_mean', 'layer') == [{'x': 1, 'y': .9, 'label': 'L1'}]
    table = client.post('/api/analysis/table', json={'history_ids': [history['id']], 'columns': [
        {'kind': 'metric', 'field': 'val_ppl', 'aggregate': 'max'}]}).json()
    assert table['rows'] == [['50.00 @0.00B']]


def test_append_and_sidecar_changes_invalidate_parsed_cache(tmp_path, merged_run):
    from pathlib import Path
    target, attempts = merged_run
    client, history = client_for(tmp_path, target, attempts)
    cache = Path(history['cache_dir'])
    assert points(client, history)[-1] == {'x': 30, 'y': 35}
    with (cache / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'validation', 'tokens_seen': 40, 'optimizer_step': 4,
                                 'elapsed_s': 9, 'val_ppl': 34}) + '\n')
    assert points(client, history)[-1] == {'x': 40, 'y': 34}
    manifest = json.loads((cache / 'metrics_history.json').read_text())
    manifest['elapsed_offset'] = 41
    (cache / 'metrics_history.json').write_text(json.dumps(manifest))
    assert points(client, history, axis='elapsed_s')[-1] == {'x': 50, 'y': 34}
    prefix = (cache / 'metrics_history.jsonl').read_text()
    (cache / 'metrics_history.jsonl').write_text(prefix.replace('"val_ppl": 50', '"val_ppl": 55'))
    assert points(client, history)[0] == {'x': 0, 'y': 55}


def test_legacy_multiattempt_elapsed_and_log_fallback_unchanged(tmp_path):
    target = tmp_path / 'legacy'
    target.mkdir()
    (target / 'args.json').write_text('{}')
    write_rows(target / 'metrics.jsonl', [
        {'event': 'train', 'tokens_seen': 10, 'elapsed_s': 3, 'tokens_per_second': 1},
        {'event': 'train', 'tokens_seen': 20, 'elapsed_s': 2, 'tokens_per_second': 2},
    ])
    attempts = [{'id': 'old', 'source_index': 0}, {'id': 'new', 'source_index': 1, 'resume_tokens': 10}]
    parsed = read_metrics(target / 'metrics.jsonl', 'legacy', attempts)
    assert all(row['elapsed_s'] is None for row in parsed['records'])
    assert any('耗时轴不可用' in warning for warning in parsed['warnings'])
    (target / 'train.log').write_text('0.02K/0.10K (9.99K tok/s, 1m)\n')
    client, history = client_for(tmp_path, target, [])
    assert points(client, history, 'tokens_per_second') == [{'x': 20, 'y': 9990}]


def test_merged_without_json_speed_falls_back_to_log(tmp_path, merged_run):
    target, attempts = merged_run
    for name in ('metrics.jsonl', 'metrics_history.jsonl'):
        rows = [json.loads(line) for line in (target / name).read_text().splitlines()]
        for row in rows:
            row.pop('tokens_per_second', None)
        write_rows(target / name, rows)
    client, history = client_for(tmp_path, target, attempts)
    assert points(client, history, 'tokens_per_second') == [{'x': 30, 'y': 9990}]


def test_later_strict_resume_disables_elapsed_but_preserves_progress(merged_run):
    target, attempts = merged_run
    with (target / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'validation', 'tokens_seen': 40, 'optimizer_step': 4,
                                 'elapsed_s': 2, 'val_ppl': 34}) + '\n')
    attempts = [*attempts, {'id': 'strict-resume', 'source_index': 4, 'resume_tokens': 30}]
    (target / 'run.json').write_text(json.dumps({'attempts': attempts}))
    parsed = read_metrics(target / 'metrics.jsonl', 'target', attempts)
    assert all(row['elapsed_s'] is None for row in parsed['records'])
    assert any('耗时轴不可用' in warning for warning in parsed['warnings'])
    for axis, positions in [('tokens', [0, 10, 20, 30, 40]), ('step', [0, 1, 2, 3, 4])]:
        local = [{'x': row[axis], 'y': row['value']} for row in parsed['records'] if row['metric'] == 'val_ppl']
        remote = metric_series({'runs': [{'id': 'target', 'path': str(target)}],
                                'metric': 'val_ppl', 'axis': axis})['target']
        assert local == remote['points'] == [
            {'x': x, 'y': y} for x, y in zip(positions, [50, 40, 36.9, 35, 34])]
    elapsed = metric_series({'runs': [{'id': 'target', 'path': str(target)}],
                             'metric': 'val_ppl', 'axis': 'elapsed_s'})['target']
    assert elapsed['points'] == []
    assert any('耗时轴不可用' in warning for warning in elapsed['warnings'])
