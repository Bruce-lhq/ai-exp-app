import json

from ai_exp_app.analysis.metrics import read_metrics
from ai_exp_remote.files import metric_series
from ai_exp_remote.metric_history import migration_elapsed_offset


def test_migration_preserves_origin_and_accumulates_three_attempt_clocks(tmp_path):
    rows = [
        {'event': 'eval', 'step': 0, 'tokens_seen': 0, 'elapsed_s': 2, 'loss': 3},
        {'event': 'eval', 'step': 1, 'tokens_seen': 10, 'elapsed_s': 8, 'loss': 2},
        {'event': 'eval', 'step': 2, 'tokens_seen': 20, 'elapsed_s': 3, 'loss': 1.5},
        {'event': 'eval', 'step': 3, 'tokens_seen': 30, 'elapsed_s': 4, 'loss': 1},
    ]
    attempts = [{'id': 'a', 'source_index': 0},
                {'id': 'b', 'source_index': 2, 'resume_tokens': 10, 'elapsed_offset': 8, 'elapsed_clock': 'attempt'},
                {'id': 'c', 'source_index': 3, 'resume_tokens': 20, 'elapsed_offset': 11, 'elapsed_clock': 'attempt'}]
    path = tmp_path / 'metrics.jsonl'
    original = ''.join(json.dumps(row) + '\n' for row in rows)
    path.write_text(original)
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': attempts}))
    parsed = read_metrics(path, 'run', attempts)
    points = [{'x': r['elapsed_s'], 'y': r['value']} for r in parsed['records'] if r['metric'] == 'val_loss']
    live = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': 'val_loss', 'axis': 'elapsed_s'})['run']
    assert points == live['points'] == [{'x': 2, 'y': 3}, {'x': 8, 'y': 2}, {'x': 11, 'y': 1.5}, {'x': 15, 'y': 1}]
    assert migration_elapsed_offset(tmp_path, attempts) == 15
    assert not parsed['warnings'] and not live['warnings']
    assert path.read_text() == original


def test_existing_cross_run_prefix_offset_is_not_counted_twice(tmp_path):
    (tmp_path / 'metrics_history.jsonl').write_text(json.dumps({'event': 'eval', 'tokens_seen': 0, 'elapsed_s': 2, 'loss': 3}) + '\n')
    (tmp_path / 'metrics_history.json').write_text(json.dumps({'version': 1, 'prefix_line_count': 1,
        'elapsed_offset': 20, 'prefix_attempts': [{'id': 'prefix', 'source_index': 0}]}))
    (tmp_path / 'metrics.jsonl').write_text(json.dumps({'event': 'eval', 'tokens_seen': 10, 'elapsed_s': 5, 'loss': 2}) + '\n' + json.dumps({'event': 'eval', 'tokens_seen': 20, 'elapsed_s': 3, 'loss': 1}) + '\n')
    attempts = [{'id': 'a', 'source_index': 0}, {'id': 'b', 'source_index': 1, 'resume_tokens': 10, 'elapsed_offset': 5, 'elapsed_clock': 'attempt'}]
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': attempts}))
    parsed = read_metrics(tmp_path / 'metrics.jsonl', 'run', attempts)
    assert [r['elapsed_s'] for r in parsed['records'] if r['metric'] == 'val_loss'] == [2, 25, 28]
    assert migration_elapsed_offset(tmp_path, attempts) == 8
    live = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': 'val_loss', 'axis': 'elapsed_s'})['run']
    assert [p['x'] for p in live['points']] == [2, 25, 28]


def test_undeclared_or_reset_clocks_remain_unavailable(tmp_path):
    path = tmp_path / 'metrics.jsonl'
    path.write_text('{"elapsed_s": 8}\n{"elapsed_s": 2}\n')
    assert migration_elapsed_offset(tmp_path, [{'id': 'a', 'source_index': 0}]) is None
    assert migration_elapsed_offset(tmp_path, [{'id': 'a', 'source_index': 0}, {'id': 'b', 'source_index': 1}]) is None
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': [{'id': 'a', 'source_index': 0}, {'id': 'b', 'source_index': 1}]}))
    assert metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'axis': 'elapsed_s'})['run']['points'] == []


def test_replayed_checkpoint_boundary_matches_live_and_history(tmp_path):
    rows = [{'event': 'eval', 'tokens_seen': 0, 'elapsed_s': 1, 'loss': 3},
            {'event': 'eval', 'tokens_seen': 10, 'elapsed_s': 8, 'loss': 2},
            {'event': 'eval', 'tokens_seen': 10, 'elapsed_s': 1, 'loss': 2},
            {'event': 'eval', 'tokens_seen': 20, 'elapsed_s': 3, 'loss': 1}]
    attempts = [{'id': 'a', 'source_index': 0}, {'id': 'b', 'source_index': 2,
        'resume_tokens': 10, 'elapsed_offset': 8, 'elapsed_clock': 'attempt'}]
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': attempts}))
    parsed = read_metrics(tmp_path / 'metrics.jsonl', 'run', attempts)
    points = [{'x': r['elapsed_s'], 'y': r['value']} for r in parsed['records'] if r['metric'] == 'val_loss']
    live = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': 'val_loss', 'axis': 'elapsed_s'})['run']
    assert points == live['points'] == [{'x': 1, 'y': 3}, {'x': 9, 'y': 2}, {'x': 11, 'y': 1}]


def test_step_only_project_drops_replayed_tail_and_keeps_origin(tmp_path):
    rows = [{'event': 'eval', 'step': 0, 'elapsed_s': 1, 'loss': 3},
            {'event': 'eval', 'step': 1, 'elapsed_s': 2, 'loss': 2},
            {'event': 'eval', 'step': 2, 'elapsed_s': 3, 'loss': 1.5},
            {'event': 'eval', 'step': 3, 'elapsed_s': 4, 'loss': 1.4},
            {'event': 'eval', 'step': 2, 'elapsed_s': 1, 'loss': 1.5},
            {'event': 'eval', 'step': 3, 'elapsed_s': 2, 'loss': 1.3}]
    attempts = [{'id': 'a', 'source_index': 0}, {'id': 'b', 'source_index': 4,
        'resume_step': 2, 'elapsed_offset': 4, 'elapsed_clock': 'attempt'}]
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    (tmp_path / 'run.json').write_text(json.dumps({'attempts': attempts}))
    parsed = read_metrics(tmp_path / 'metrics.jsonl', 'run', attempts)
    for axis, xs in [('step', [0, 1, 2, 3]), ('elapsed_s', [1, 2, 5, 6])]:
        local = [{'x': r[axis], 'y': r['value']} for r in parsed['records'] if r['metric'] == 'val_loss']
        live = metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': 'val_loss', 'axis': axis})['run']
        assert local == live['points'] == [{'x': x, 'y': y} for x,y in zip(xs,[3,2,1.5,1.3])]
