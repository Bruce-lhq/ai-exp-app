import json
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from ai_exp_app.db import Store
from ai_exp_app.analysis.metrics import read_metrics
from ai_exp_app.history.api import create_router
from ai_exp_app.history.importer import import_history
from ai_exp_remote.files import metric_series


def test_ca_aliases_match_local_and_remote_and_do_not_invent_missing_values(tmp_path):
    row = {'event': 'train', 'tokens_seen': 50_000_000, 'perplexity': 42,
           'ca/L01/T01/Rmin': .2, 'ca/L02/T01/Rmin': .4,
           'ca/L01/T01/Rmean': .7, 'ca/L02/T01/Rmean': .9,
           'ca/L01/T01/update_rms': .01, 'ca/L02/T01/update_rms': .03}
    path = tmp_path / 'metrics.jsonl'
    path.write_text(json.dumps(row) + '\n')
    local = read_metrics(path)
    for metric, expected in [('train_ppl', 42), ('R_min', .3), ('R_mean', .8), ('update_rms', .02), ('ca_update_rms', .02)]:
        values = [r['value'] for r in local['records'] if r['metric'] == metric]
        assert abs(values[0] - expected) < 1e-12
        result = metric_series({'runs': [{'id': 'ca', 'path': str(tmp_path)}], 'metric': metric})
        assert result['ca']['points'][0]['y'] == values[0]
    path.write_text(json.dumps({'event': 'train', 'tokens_seen': 50_000_000, 'perplexity': 43}) + '\n')
    assert 'R_min' not in read_metrics(path)['metadata']
    assert metric_series({'runs': [{'id': 'base', 'path': str(tmp_path)}], 'metric': 'R_min'})['base']['points'] == []


def test_missing_ca_metric_skips_baseline_and_switching_metric_restores_it(tmp_path):
    store = Store(tmp_path / 'db')
    cache = tmp_path / 'cache'
    ids = []
    for name, ca in [('baseline', {}), ('ca', {'ca/L01/T01/Rmin': .2})]:
        folder = tmp_path / name; folder.mkdir()
        (folder / 'args.json').write_text(json.dumps({'ca_lambda': 0 if not ca else .5}))
        (folder / 'metrics.jsonl').write_text(json.dumps({'event': 'train', 'tokens_seen': 1e9, 'perplexity': 42, **ca}) + '\n')
        ids.append(import_history(store, {'kind': 'local', 'path': str(folder)}, cache, name=name)['id'])
    app = FastAPI(); app.include_router(create_router(store, cache)); client = TestClient(app)
    response = client.post('/api/analysis/series', json={'history_ids': ids, 'metric': 'R_min'}).json()
    assert [s['id'] for s in response['series']] == [ids[1]]
    assert any('baseline' in message and 'R_min' in message for message in response['warnings'])
    response = client.post('/api/analysis/series', json={'history_ids': ids, 'metric': 'train_ppl'}).json()
    assert [s['id'] for s in response['series']] == ids
    table = client.post('/api/analysis/table', json={'history_ids': ids, 'columns': [
        {'id': 'r', 'kind': 'metric', 'field': 'R_min', 'aggregate': 'min', 'title': 'R_min'}]}).json()
    assert table['rows'] == [['—'], ['0.20 @1.00B']]


def test_new_update_metrics_survive_local_and_live_readers(tmp_path):
    row = {'event': 'train', 'tokens_seen': 1e9, 'backbone_update_rms': .1,
           'ca_update_rms': .02, 'total_update_rms': .08,
           'ca/L01/T01/update_rms': .03}
    path = tmp_path / 'metrics.jsonl'
    path.write_text(json.dumps(row) + '\n')
    local = read_metrics(path)
    for metric in ('backbone_update_rms', 'ca_update_rms', 'total_update_rms'):
        assert next(r['value'] for r in local['records'] if r['metric'] == metric) == row[metric]
        remote = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': metric})
        assert remote['run']['points'][0]['y'] == row[metric]
    # Never fabricate missing backbone/total values for old runs.
    path.write_text(json.dumps({'event': 'train', 'tokens_seen': 1e9, 'update_rms': .02}) + '\n')
    old = read_metrics(path)
    assert 'backbone_update_rms' not in old['metadata']
    assert 'total_update_rms' not in old['metadata']


def test_plot_metric_options_require_tokens_and_exclude_coordinates_and_summary(tmp_path):
    folder = tmp_path / 'run'
    folder.mkdir()
    (folder / 'args.json').write_text('{}')
    rows = [
        {'event': 'train', 'tokens_seen': 1e6, 'step': 10, 'rank': 0,
         'parameter_count': 100, 'constant_setting': .5, 'perplexity': 42, 'learning_rate': .001},
        {'event': 'train', 'tokens_seen': 2e6, 'constant_setting': .5, 'perplexity': 40, 'learning_rate': .002},
        {'event': 'final_ca_stats', 'tokens_seen': 2e6, 'summary_only': .7},
        {'event': 'train', 'step': 20, 'step_only': .8},
    ]
    (folder / 'metrics.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    store = Store(tmp_path / 'db')
    history = import_history(store, {'kind': 'local', 'path': str(folder)}, tmp_path / 'cache')
    app = FastAPI()
    app.include_router(create_router(store, tmp_path / 'cache'))
    client = TestClient(app)
    for axis in ['tokens', 'step']:
        local = client.post('/api/analysis/series', json={
            'history_ids': [history['id']], 'metric': 'train_ppl', 'x_axis': axis}).json()
        remote = metric_series({'runs': [{'id': 'run', 'path': str(folder)}],
                                'metric': 'train_ppl', 'axis': axis})['run']
        assert local['metrics'] == remote['metrics'] == ['learning_rate', 'train_ppl']
    # Summary metrics remain available for tables; only curve options are filtered.
    assert 'summary_only' in read_metrics(folder / 'metrics.jsonl')['metadata']


def test_cosines_and_latest_layer_axes_match_live_and_offline(tmp_path):
    # Each tick has equal element count. Pool squares before cosine/RMS.
    snapshots = []
    for tokens, scale in [(1e9, 1.), (2e9, 2.)]:
        row = {'event': 'train', 'tokens_seen': tokens, 'backbone_update_rms': 1.5*scale}
        for layer in (1, 2):
            for tick, (b, c, total) in enumerate([(1., 1., 2.), (2., 1., 1.)], 1):
                prefix = f'updates/L{layer:02d}/T{tick:02d}/'
                row.update({prefix+name: scale*value for name, value in zip(
                    ('backbone_update_rms', 'ca_update_rms', 'total_update_rms'), (b, c, total))})
                row[f'ca/L{layer:02d}/T{tick:02d}/Rmean'] = scale*tick
        snapshots.append(row)
    (tmp_path/'args.json').write_text('{}')
    (tmp_path/'metrics.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in snapshots))
    store = Store(tmp_path/'db')
    history = import_history(store, {'kind': 'local', 'path': str(tmp_path)}, tmp_path/'cache')
    app = FastAPI(); app.include_router(create_router(store, tmp_path/'cache')); client = TestClient(app)
    for axis in ('tokens', 'layer', 'layer_tick'):
        for metric in ('backbone_total_cosine', 'backbone_ca_cosine', 'ca_total_cosine', 'backbone_update_rms', 'R_mean'):
            response = client.post('/api/analysis/series', json={'history_ids': [history['id']], 'metric': metric, 'x_axis': axis})
            assert response.status_code == 200
            assert response.json()['series'], (axis, metric, response.json())
            local = response.json()['series'][0]
            remote = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': metric, 'axis': axis})['run']
            assert local['points'] == remote['points']
            if axis != 'tokens':
                assert local['snapshot_tokens'] == remote['snapshot_tokens'] == 2e9
            if metric == 'backbone_ca_cosine':
                if axis == 'layer_tick': assert [p['y'] for p in local['points']] == [1., -1., 1., -1.]
                else:
                    import math
                    assert all(abs(p['y']+1/math.sqrt(10)) < 1e-12 for p in local['points'])
    empty = client.post('/api/analysis/series', json={'history_ids': [history['id']], 'metric': 'val_ppl', 'x_axis': 'layer'}).json()
    assert empty['series'] == [] and empty['warnings']


def test_zero_update_cosines_are_missing_and_do_not_square_global_rms(tmp_path):
    from ai_exp_remote.curves import update_cosines
    assert update_cosines({'backbone_update_rms': 1., 'ca_update_rms': 1., 'total_update_rms': 1.}) == {}
    row = {'updates/L01/T01/backbone_update_rms': 1., 'updates/L01/T01/ca_update_rms': 0., 'updates/L01/T01/total_update_rms': 1.}
    values = update_cosines(row)
    assert values['backbone_total_cosine'] == 1
    assert 'backbone_ca_cosine' not in values and 'ca_total_cosine' not in values
    row['updates/L01/T01/ca_update_rms'] = 1.
    row['updates/L01/T01/total_update_rms'] = 0.
    values = update_cosines(row)
    assert values['backbone_ca_cosine'] == -1
    assert 'backbone_total_cosine' not in values and 'ca_total_cosine' not in values


def test_live_resume_curve_keeps_one_effective_trajectory(tmp_path):
    from ai_exp_remote.files import metric_series
    rows = [
        {'event': 'validation', 'tokens_seen': 10, 'perplexity': 50},
        {'event': 'validation', 'tokens_seen': 20, 'perplexity': 40},
        {'event': 'validation', 'tokens_seen': 30, 'perplexity': 35},
        {'event': 'start', 'tokens_seen': 20},
        {'event': 'validation', 'tokens_seen': 20, 'perplexity': 39},
        {'event': 'validation', 'tokens_seen': 25, 'perplexity': 37},
    ]
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in rows))
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': [
        {'id': 'old', 'source_index': 0},
        {'id': 'resumed', 'source_index': 3, 'resume_tokens': 20},
    ]}))
    result = metric_series({'runs': [{'id': 'same', 'path': str(tmp_path)}], 'metric': 'val_ppl', 'axis': 'tokens'})
    assert result['same']['points'] == [{'x': 10, 'y': 50}, {'x': 20, 'y': 39}, {'x': 25, 'y': 37}]
