import json
import os
from pathlib import Path

import pytest

from ai_exp_app.runs.monitor import remaining_seconds, training_summary
from ai_exp_remote import files


def test_run_progress_returns_timing_instead_of_server_eta(tmp_path):
    (tmp_path/'args.json').write_text(json.dumps({'max_tokens': 2000000000, 'warmup_tokens': 20000000}))
    (tmp_path/'metrics.jsonl').write_text('\n'.join(
        json.dumps({'tokens_seen': i*100_000_000, 'elapsed_s': i*1000.0, 'event': 'train'})
        for i in range(1, 5)) + '\n')
    result = files.run_progress(dict(remote_path=str(tmp_path), status='running'))
    assert result['progress'] == '0.40B/2B'
    assert 'remaining' not in result
    assert result['progress_timing'] == {
        'target_tokens': 2_000_000_000,
        'first_train': {'tokens': 100_000_000, 'elapsed_s': 1000.0},
        'first_eval': None,
        'latest': {'tokens': 400_000_000, 'elapsed_s': 4000.0},
    }

def test_run_progress_omits_remaining_without_anchor_or_when_idle(tmp_path):
    (tmp_path/'args.json').write_text(json.dumps({'max_tokens': 2000000000}))
    (tmp_path/'metrics.jsonl').write_text(json.dumps({'tokens_seen': 100_000_000, 'elapsed_s': 500.0, 'event': 'train'}) + '\n')
    assert 'remaining' not in files.run_progress(dict(remote_path=str(tmp_path), status='running'))
    (tmp_path/'metrics.jsonl').write_text('')
    assert files.run_progress(dict(remote_path=str(tmp_path), status='paused')) == {}


def test_small_run_progress_does_not_round_to_zero(tmp_path):
    (tmp_path/'args.json').write_text(json.dumps({'max_tokens': 1000000}))
    (tmp_path/'metrics.jsonl').write_text(json.dumps({'tokens_seen': 245872, 'elapsed_s': 20}) + '\n')
    result = files.run_progress(dict(remote_path=str(tmp_path), status='paused'))
    assert result['progress'] == '245.87K/1M'


def progress(tmp_path, events):
    (tmp_path/'args.json').write_text(json.dumps({'max_tokens': 5_000_000_000}))
    (tmp_path/'metrics.jsonl').write_text('\n'.join(json.dumps(e) for e in events) + '\n')
    return files.run_progress(dict(remote_path=str(tmp_path), status='running'))


def point(event, seen, elapsed, **extra):
    return dict(event=event, tokens_seen=seen, elapsed_s=elapsed, **extra)


def test_timing_uses_first_completed_eval_and_training_tokens_only(tmp_path):
    result = progress(tmp_path, [point('start', 0, 0), point('train', 10_000_000, 300),
        point('validation', 50_000_000, 900, tokens=9_000_000),
        point('train', 2_000_000_000, 21_600),
        point('validation', 2_000_000_000, 21_700, tokens=9_000_000)])
    timing = result['progress_timing']
    assert timing['first_train'] == {'tokens': 10_000_000, 'elapsed_s': 300}
    assert timing['first_eval'] == {'tokens': 50_000_000, 'elapsed_s': 900}
    assert timing['latest'] == {'tokens': 2_000_000_000, 'elapsed_s': 21_700}
    assert 'remaining' not in result


def test_eval_before_first_train_keeps_both_matching_points(tmp_path):
    timing = progress(tmp_path, [point('validation', 0, 100), point('train', 10_000_000, 300)])['progress_timing']
    assert timing['first_eval'] == {'tokens': 0, 'elapsed_s': 100}
    assert timing['first_train'] == {'tokens': 10_000_000, 'elapsed_s': 300}


def test_resume_start_discards_old_eval_even_without_elapsed_in_start(tmp_path):
    timing = progress(tmp_path, [point('train', 10_000_000, 300),
        point('validation', 50_000_000, 900), point('train', 2_000_000_000, 21_600),
        {'event': 'start'}, point('train', 2_010_000_000, 30)])['progress_timing']
    assert timing['first_eval'] is None
    assert timing['first_train'] == timing['latest'] == {'tokens': 2_010_000_000, 'elapsed_s': 30}


def test_counter_reset_detects_resume_without_start_marker(tmp_path):
    for last in [point('train', 2_100_000_000, 60), point('train', 1_000_000, 22_000)]:
        timing = progress(tmp_path, [point('train', 10_000_000, 300),
            point('validation', 50_000_000, 900), point('train', 2_000_000_000, 21_600), last])['progress_timing']
        assert timing['first_eval'] is None
        assert timing['first_train'] == timing['latest']


def test_new_start_without_any_progress_cannot_reuse_old_timing(tmp_path):
    timing = progress(tmp_path, [point('train', 10_000_000, 300),
        point('validation', 50_000_000, 900), {'event': 'start'}])['progress_timing']
    assert timing['first_train'] is timing['first_eval'] is timing['latest'] is None


def test_invalid_samples_do_not_poison_timing(tmp_path):
    result = progress(tmp_path, [point('train', 10_000_000, 300), [],
        point('train', float('nan'), 600), point('validation', 20_000_000, float('inf')),
        point('train', True, 1000), point('validation', 50_000_000, 900)])
    assert result['progress_timing']['first_eval'] == {'tokens': 50_000_000, 'elapsed_s': 900}
    json.dumps(result, allow_nan=False)


def test_training_summary_uses_exact_training_values_and_counts_validation(tmp_path):
    result = progress(tmp_path, [point('train', 1_000_000, 30, step=1, loss=.3, perplexity=1.35),
        point('validation', 2_000_000, 90, step=2, loss=5, perplexity=148, tokens=999),
        point('train', 49_876_432, 29_900.3, step=19160, loss=.1394, perplexity=1.1496),
        point('validation', 49_876_432, 29_910.3, step=19160, loss=4, perplexity=54)])
    run = {**result, 'status': 'running'}
    summary = training_summary(run)
    assert summary == {'tokens_seen': 49_876_432, 'target_tokens': 5_000_000_000,
                       'step': 19160, 'loss': .1394, 'ppl': 1.1496, 'val_count': 2,
                       'tokens_per_s': pytest.approx(47_876_432 / 29_820.3),
                       'eta_seconds': remaining_seconds(run)}
    assert summary['eta_seconds'] == pytest.approx((5_000_000_000 - 49_876_432) / summary['tokens_per_s'])


def test_training_can_report_metrics_without_target_or_elapsed(tmp_path):
    (tmp_path / 'metrics.jsonl').write_text(json.dumps({
        'type': 'training', 'total_tokens': 123456, 'global_step': 12,
        'metrics': {'loss': .5, 'ppl': 1.6}}) + '\n')
    result = files.run_progress({'remote_path': str(tmp_path), 'status': 'running'})
    assert result['training'] == {'tokens_seen': 123456, 'target_tokens': None, 'step': 12,
                                  'loss': .5, 'ppl': 1.6, 'val_count': 0}
    summary = training_summary(result)
    assert summary['eta_seconds'] is None and summary['tokens_per_s'] is None
    assert 'progress' not in result and 'progress_timing' not in result


@pytest.mark.parametrize('restart', [
    {'event': 'start'}, point('train', 100, 1), point('train', 1, 100),
    {'event': 'train', 'tokens_seen': 1},
])
def test_training_summary_does_not_reuse_values_from_previous_attempt(tmp_path, restart):
    result = progress(tmp_path, [point('train', 10, 10, loss=.2, ppl=1.2, step=5),
        point('validation', 10, 12), point('train', 20, 20, loss=.1, ppl=1.1, step=10), restart])
    summary = training_summary({**result, 'status': 'running'})
    assert summary['step'] is summary['loss'] is summary['ppl'] is None
    assert summary['val_count'] == 0
    assert summary['eta_seconds'] is summary['tokens_per_s'] is None
    assert summary['tokens_seen'] == restart.get('tokens_seen')


def test_unlabelled_or_invalid_metrics_do_not_invent_training_loss_or_ppl(tmp_path):
    result = progress(tmp_path, [point('train', 10, 10, step=True, loss=.3),
        point('validation', 20, 20, loss=.7, perplexity=2.1)])
    summary = training_summary(result)
    assert summary['step'] is summary['ppl'] is None
    assert summary['loss'] == .3  # Do not derive perplexity as exp(loss).
    result = progress(tmp_path, [point(None, 30, 30, loss=.5, ppl=1.65)])
    assert result['training']['loss'] is result['training']['ppl'] is None
    result = progress(tmp_path, [point(None, 30, 30, train_loss=.5, train_ppl=1.65),
        point('final_ca_stats', 30, 40, loss=100)])
    assert result['training']['loss'] == .5 and result['training']['ppl'] == 1.65


def test_missing_training_is_null_but_legacy_exact_timing_remains_usable():
    assert training_summary({}) == dict(tokens_seen=None, target_tokens=None, step=None,
        loss=None, ppl=None, eta_seconds=None, tokens_per_s=None, val_count=None)
    run = {'status': 'completed', 'progress_timing': {'target_tokens': 100,
        'first_train': {'tokens': 10, 'elapsed_s': 10},
        'first_eval': {'tokens': 20, 'elapsed_s': 20},
        'latest': {'tokens': 100, 'elapsed_s': 100}}}
    summary = training_summary(run)
    assert summary['tokens_seen'] == summary['target_tokens'] == 100
    assert summary['step'] is summary['loss'] is summary['ppl'] is summary['val_count'] is None
    assert summary['eta_seconds'] is None and summary['tokens_per_s'] == 1


def test_training_reuses_progress_cache_without_extra_metrics_or_history_reads(tmp_path, monkeypatch):
    progress(tmp_path, [point('train', 10, 10, loss=.3), point('validation', 10, 20)])
    run = {'remote_path': str(tmp_path), 'status': 'running'}
    opens = []
    original_open = Path.open

    def record_open(path, *args, **kwargs):
        if path.name.endswith('.jsonl'): opens.append(path.name)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', record_open)
    first = files.run_progress(run, tmp_path / 'cache')
    assert files.run_progress(run, tmp_path / 'cache') == first
    assert first['training']['val_count'] == 1
    assert opens == ['metrics.jsonl']


def test_terminal_cache_upgrades_once_then_never_stats_run_files(tmp_path, monkeypatch):
    progress(tmp_path, [point('train', 10, 10, loss=.3)])
    run = {'remote_path': str(tmp_path), 'status': 'completed'}
    cache = tmp_path / 'cache'
    expected = files.run_progress(run, cache, terminal=True)
    saved = next(cache.glob('*.json'))
    saved.write_text(json.dumps({'result': {'progress': 'legacy'}}))
    assert files.run_progress(run, cache, terminal=True) == expected

    def unexpected(*args, **kwargs):
        pytest.fail('valid terminal cache must not stat or read run files')

    monkeypatch.setattr(Path, 'stat', unexpected)
    monkeypatch.setattr(files, '_read_run_progress', unexpected)
    assert files.run_progress(run, cache, terminal=True) == expected


def test_terminal_cache_reads_final_samples_and_changes_of_attempt(tmp_path):
    progress(tmp_path, [point('train', 10, 10, loss=.3)])
    run = {'remote_path': str(tmp_path), 'status': 'running', 'attempt_id': 'first'}
    cache = tmp_path / 'cache'
    assert files.run_progress(run, cache)['training']['tokens_seen'] == 10
    with (tmp_path / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps(point('train', 20, 20, loss=.2)) + '\n')
    ended = {**run, 'status': 'completed'}
    assert files.run_progress(ended, cache, terminal=True)['training']['tokens_seen'] == 20
    with (tmp_path / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'start'}) + '\n')
        stream.write(json.dumps(point('train', 30, 10, loss=.1)) + '\n')
    resumed = {**ended, 'attempt_id': 'second'}
    assert files.run_progress(resumed, cache, terminal=True)['training']['tokens_seen'] == 30


def test_trace_wall_time_includes_evaluation_and_skips_partial_or_stale_stages(tmp_path, monkeypatch):
    (tmp_path / 'args.json').write_text('{}')
    order = ['a', 'b', 'c', 'd']
    (tmp_path / 'identity.json').write_text(json.dumps({'order': order}))
    run = dict(remote_path=str(tmp_path), status='running', attempt_started_at=90)
    events = []
    for stage, (task, stamp) in enumerate(zip(['d', 'a', 'b', 'c', 'd'], [100, 220, 320, 430, 600])):
        events.append({'stage': stage, f'eval/{task}/primary': 0.5})
        path = tmp_path / f'predictions-stage{stage}-{task}.json'
        path.write_text('[]')
        os.utime(path, (stamp, stamp))
        if 0 < stage < 4:
            events.append({'stage': stage, 'tokens_seen': 200 * stage, 'step': 20 * stage})
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps(event) + '\n' for event in events))
    result = files.run_progress(run)
    assert result['progress_timing']['stage'] == {
        'completed': 3, 'total': 4, 'last_at': 430, 'seconds_per_stage': 110, 'longest_stage': 120}
    for now, expected in [(450, 90), (542, 8), (551, None)]:
        monkeypatch.setattr('ai_exp_app.runs.monitor.time.time', lambda: now)
        assert remaining_seconds({**run, **result}) == expected
    assert 'progress_timing' not in files.run_progress({**run, 'attempt_started_at': 610})
    assert 'progress_timing' not in files.run_progress({**run, 'status': 'completed'})
    (tmp_path / 'predictions-stage2-b.json').unlink()
    assert files.run_progress(run)['progress_timing']['stage']['seconds_per_stage'] is None


def test_long15_counts_completed_training_and_separate_final_tests(tmp_path, monkeypatch):
    run = dict(remote_path=str(tmp_path), status='running', attempt_started_at=1000,
               parameters={'training': {'order':'order4'}}, snapshot={'path':str(tmp_path)})
    order = [f'T{i}' for i in range(15)]
    (tmp_path/'run15.py').touch()
    (tmp_path/'main-sample.json').write_text(json.dumps({
        'public_order4':order, 'tasks':{t:{'n_train':30,'n_test':10} for t in order}}))
    def touch(name, stamp):
        path=tmp_path/name
        path.touch()
        os.utime(path,(stamp,stamp))
    assert files.run_progress(run)['progress']=='训练 0/15'
    cursor=1000
    for i,t in enumerate(order,1):
        cursor+=30;touch(f'adapter-{i:02d}.pt',cursor)
        if i<15:
            cursor+=10;touch(f'stage{i:02d}-{t}.jsonl.gz',cursor)
    for task in order[:3]:
        cursor+=10;touch(f'stage15-{task}.jsonl.gz',cursor)
    touch('stage15-T3.jsonl.writing',cursor)
    out=files.run_progress(run)
    assert out['progress']=='训练 15/15 · 终测 3/15'
    assert out['progress_timing']['sequence']['finish_at']==cursor+120
    monkeypatch.setattr('ai_exp_app.runs.monitor.time.time',lambda:cursor+10)
    assert remaining_seconds({**run,**out})==110
    for t in order[3:]:
        cursor+=10;touch(f'stage15-{t}.jsonl.gz',cursor)
    assert files.run_progress(run)['progress_timing']['sequence']['finished']
    assert files.run_progress({**run,'attempt_started_at':cursor+50})['progress']=='训练 0/15'
