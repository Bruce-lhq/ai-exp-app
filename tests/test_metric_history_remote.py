import copy
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from ai_exp_remote.files import metric_series, file_manifest
from ai_exp_remote.metric_history import (
    attach_metric_history, combined_attempts, has_metric_history, iter_metric_lines,
)
from ai_exp_remote.rpc import handle
from ai_exp_remote.state import AgentError, Store


def write_rows(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


@pytest.fixture
def pair(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.mkdir()
    target.mkdir()
    frozen = tmp_path / 'frozen.pt'
    frozen.write_bytes(b'complete optimizer-boundary checkpoint')
    shutil.copyfile(frozen, source / 'latest.pt')
    rows = [
        {'event': 'config', 'elapsed_s': 1, 'trainable_parameters': 100},
        {'event': 'validation', 'optimizer_step': 0, 'tokens_seen': 0, 'elapsed_s': 2, 'perplexity': 50},
        {'event': 'train', 'optimizer_step': 1, 'tokens_seen': 10, 'elapsed_s': 10, 'loss': 2},
        {'event': 'validation', 'optimizer_step': 1, 'tokens_seen': 10, 'elapsed_s': 11, 'perplexity': 40},
        {'event': 'train', 'optimizer_step': 2, 'tokens_seen': 20, 'elapsed_s': 20, 'loss': 1.8},
        {'event': 'validation', 'optimizer_step': 2, 'tokens_seen': 20, 'elapsed_s': 21, 'perplexity': 37},
        {'event': 'stopped', 'optimizer_step': 2, 'tokens_seen': 20, 'elapsed_s': 22},
    ]
    write_rows(source / 'metrics.jsonl', rows)
    current = [
        {'event': 'config', 'elapsed_s': .5, 'trainable_parameters': 100},
        {'event': 'continuation', 'optimizer_step': 2, 'tokens_seen': 20, 'elapsed_s': 1,
         'source_cursor': 2, 'source_tokens': 20, 'source_checkpoint': str(frozen),
         'source_world_size': 2, 'target_world_size': 4},
        {'event': 'validation', 'optimizer_step': 2, 'tokens_seen': 20, 'elapsed_s': 2, 'perplexity': 36},
        {'event': 'train', 'optimizer_step': 3, 'tokens_seen': 30, 'elapsed_s': 4, 'loss': 1.6},
        {'event': 'validation', 'optimizer_step': 3, 'tokens_seen': 30, 'elapsed_s': 5, 'perplexity': 35,
         'ca/L01/T01/Rmean': .7},
    ]
    write_rows(target / 'metrics.jsonl', current)
    runs = {}
    for identity, root, status, world in [('source', source, 'stopped', 2), ('target', target, 'running', 4)]:
        attempts = [{'id': identity + '-attempt', 'attempt_id': identity + '-attempt', 'source_index': 0}]
        runs[identity] = {'id': identity, 'run_id': identity, 'project_id': 'p', 'status': status,
                          'gpu_count': world, 'remote_path': str(root), 'attempts': attempts,
                          'parameters': {'training': {'continue_from': str(frozen) if identity == 'target' else ''}}}
        (root / 'run.json').write_text(json.dumps({'attempts': attempts}))
        (root / 'args.json').write_text('{}')
    return {'runs': runs}, {'source_run_id': 'source', 'target_run_id': 'target'}, source, target, frozen


def test_rpc_attach_preserves_open_live_file_and_is_idempotent(pair, tmp_path):
    state, payload, source, target, _ = pair
    store_root = tmp_path / 'state'
    with Store(store_root).transaction() as stored:
        stored['runs'] = copy.deepcopy(state['runs'])
    source_bytes = (source / 'metrics.jsonl').read_bytes()
    live_path = target / 'metrics.jsonl'
    before = {name: (target / name).read_bytes() for name in ('metrics.jsonl', 'run.json', 'args.json')}
    inode = live_path.stat().st_ino
    request = {'version': 1, 'operation': 'attach_metric_history', 'payload': payload, 'request_id': 'attach'}
    with live_path.open('a') as live:
        result = handle(request, store_root, False)
        assert result['attached'] and not result['reused']
        assert {name: (target / name).read_bytes() for name in before} == before
        assert live_path.stat().st_ino == inode
        assert (target / 'metrics_history.jsonl').read_bytes() == source_bytes
        manifest = result['history']
        assert manifest['prefix_line_count'] == 7 and manifest['elapsed_offset'] == 22
        assert manifest['checkpoint_sha256'] == hashlib.sha256((source / 'latest.pt').read_bytes()).hexdigest()
        assert manifest['source']['parameters'] == state['runs']['source']['parameters']
        signatures = [(target / name).stat().st_mtime_ns for name in ('metrics_history.json', 'metrics_history.jsonl')]
        assert handle(request, store_root, False) == result
        assert handle({**request, 'request_id': 'again'}, store_root, False)['reused']
        assert signatures == [(target / name).stat().st_mtime_ns for name in ('metrics_history.json', 'metrics_history.jsonl')]
        live.write(json.dumps({'event': 'train', 'optimizer_step': 4, 'tokens_seen': 40, 'elapsed_s': 6}) + '\n')
        live.flush()
    assert live_path.stat().st_ino == inode
    rows = [json.loads(line) for line in iter_metric_lines(target)]
    assert rows[-1]['tokens_seen'] == 40 and rows[-1]['elapsed_s'] == 28
    assert (source / 'metrics.jsonl').read_bytes() == source_bytes
    attempts = combined_attempts(target, state['runs']['target']['attempts'])
    assert [a['source_index'] for a in attempts] == [0, 7]
    assert attempts[-1]['resume_tokens'] == 20
    assert state['runs']['target']['attempts'][0]['source_index'] == 0
    assert {'metrics_history.json', 'metrics_history.jsonl'} <= {row['name'] for row in file_manifest({'path': str(target)})['files']}
    with Store(store_root).transaction(write=False) as stored:
        assert stored['runs'] == state['runs']
        assert stored['requests']['attach']['result'] == result
        assert stored['events'][-1]['kind'] == 'metric_history_attached'


@pytest.mark.parametrize('axis,expected', [
    ('tokens', [0, 10, 20, 30]), ('step', [0, 1, 2, 3]), ('elapsed_s', [2, 11, 24, 27]),
])
def test_live_curves_survive_source_deletion_and_replace_overlap(pair, axis, expected):
    state, payload, source, target, frozen = pair
    attach_metric_history(state, payload)
    shutil.rmtree(source)
    frozen.unlink()
    assert attach_metric_history(state, payload)['reused']
    result = metric_series({'runs': [{'id': 'new', 'path': str(target)}], 'metric': 'val_ppl', 'axis': axis})['new']
    assert not result['warnings']
    assert result['points'] == [{'x': x, 'y': y} for x, y in zip(expected, [50, 40, 36, 35])]
    layers = metric_series({'runs': [{'id': 'new', 'path': str(target)}], 'metric': 'R_mean', 'axis': 'layer'})['new']
    assert layers['points'] == [{'x': 1, 'y': .7, 'label': 'L1'}]


@pytest.mark.parametrize('change,code', [
    ('active', 'METRIC_HISTORY_ACTIVE'), ('project', 'METRIC_HISTORY_PROJECT'),
    ('identity', 'METRIC_HISTORY_RUN'), ('checkpoint', 'METRIC_HISTORY_CHECKPOINT'),
    ('source_attempts', 'METRIC_HISTORY_ELAPSED'), ('target_attempts', 'METRIC_HISTORY_ELAPSED'),
    ('cursor', 'METRIC_HISTORY_BOUNDARY'), ('tokens', 'METRIC_HISTORY_BOUNDARY'),
    ('world', 'METRIC_HISTORY_BOUNDARY'), ('path', 'METRIC_HISTORY_CHECKPOINT'),
    ('duplicate_event', 'METRIC_HISTORY_BOUNDARY'), ('no_event', 'METRIC_HISTORY_BOUNDARY'),
])
def test_wrong_source_is_rejected_before_writing(pair, change, code):
    state, payload, source, target, frozen = pair
    if change == 'active': state['runs']['source']['status'] = 'running'
    elif change == 'project': state['runs']['target']['project_id'] = 'other'
    elif change == 'identity': state['runs']['source']['run_id'] = 'other'
    elif change == 'checkpoint': frozen.write_bytes(b'wrong checkpoint')
    elif change.endswith('_attempts'):
        state['runs'][change.split('_')[0]]['attempts'].append({'id': 'second', 'source_index': 3})
    else:
        path = target / 'metrics.jsonl'
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        event = rows[1]
        if change == 'cursor': event['source_cursor'] = 1
        elif change == 'tokens': event['source_tokens'] = 19
        elif change == 'world': event['source_world_size'] = 4
        elif change == 'path': event['source_checkpoint'] = str(source / 'latest.pt')
        elif change == 'duplicate_event': rows.append(event)
        elif change == 'no_event': rows.remove(event)
        write_rows(path, rows)
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    with pytest.raises(AgentError) as error:
        attach_metric_history(state, payload)
    assert error.value.code == code
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before


def test_different_source_and_tampered_prefix_are_rejected(pair):
    state, payload, source, target, _ = pair
    attach_metric_history(state, payload)
    state['runs']['other'] = {**state['runs']['source'], 'id': 'other', 'run_id': 'other'}
    with pytest.raises(AgentError) as error:
        attach_metric_history(state, {**payload, 'source_run_id': 'other'})
    assert error.value.code == 'METRIC_HISTORY_CONFLICT'
    (target / 'metrics_history.jsonl').write_text('{}\n')
    with pytest.raises(AgentError) as error:
        attach_metric_history(state, payload)
    assert error.value.code == 'METRIC_HISTORY_INVALID'


def test_source_rollbacks_are_clipped_but_config_and_stop_are_preserved(pair):
    state, payload, source, target, _ = pair
    rows = [json.loads(line) for line in (source / 'metrics.jsonl').read_text().splitlines()]
    rows.insert(-1, {'event': 'validation', 'optimizer_step': 3, 'tokens_seen': 30, 'elapsed_s': 30, 'perplexity': 999})
    write_rows(source / 'metrics.jsonl', rows)
    result = attach_metric_history(state, payload)
    prefix = [json.loads(line) for line in (target / 'metrics_history.jsonl').read_text().splitlines()]
    assert [row['event'] for row in prefix][::len(prefix) - 1] == ['config', 'stopped']
    assert all(row.get('perplexity') != 999 for row in prefix)
    assert result['history']['prefix_line_count'] == 7


def test_second_connection_flattens_prefix_and_has_no_old_directory_dependency(pair, tmp_path):
    state, payload, source, target, _ = pair
    attach_metric_history(state, payload)
    state['runs']['target']['status'] = 'stopped'
    with (target / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'stopped', 'optimizer_step': 3, 'tokens_seen': 30, 'elapsed_s': 6}) + '\n')
    (target / 'latest.pt').write_bytes(b'next checkpoint')
    frozen = tmp_path / 'next.pt'
    shutil.copyfile(target / 'latest.pt', frozen)
    last = tmp_path / 'last'
    last.mkdir()
    write_rows(last / 'metrics.jsonl', [
        {'event': 'continuation', 'source_cursor': 3, 'source_tokens': 30, 'optimizer_step': 3,
         'tokens_seen': 30, 'source_checkpoint': str(frozen), 'source_world_size': 4,
         'target_world_size': 4, 'elapsed_s': 1},
        {'event': 'train', 'optimizer_step': 4, 'tokens_seen': 40, 'loss': 1, 'elapsed_s': 3},
    ])
    state['runs']['last'] = {**state['runs']['target'], 'id': 'last', 'run_id': 'last',
        'remote_path': str(last), 'status': 'running', 'attempts': [{'id': 'last', 'source_index': 0}],
        'parameters': {'training': {'continue_from': str(frozen)}}}
    result = attach_metric_history(state, {'source_run_id': 'target', 'target_run_id': 'last'})
    assert result['history']['prefix_line_count'] == 13
    assert result['history']['elapsed_offset'] == 28
    assert result['history']['source']['history']['source_run_id'] == 'source'
    shutil.rmtree(source)
    shutil.rmtree(target)
    rows = [json.loads(line) for line in iter_metric_lines(last)]
    assert rows[1]['tokens_seen'] == 0
    assert rows[-1]['tokens_seen'] == 40 and rows[-1]['elapsed_s'] == 31
    assert len(combined_attempts(last, state['runs']['last']['attempts'])) == 3


def test_changed_source_and_damaged_sidecar_fail_closed(pair, monkeypatch):
    import ai_exp_remote.metric_history as module
    state, payload, source, target, _ = pair
    original = module._prefix
    def changing(*args):
        result = original(*args)
        with (source / 'metrics.jsonl').open('a') as stream:
            stream.write('{}\n')
        return result
    monkeypatch.setattr(module, '_prefix', changing)
    with pytest.raises(AgentError) as error:
        attach_metric_history(state, payload)
    assert error.value.code == 'METRIC_HISTORY_CHANGED'
    assert not has_metric_history(target)
    (target / 'metrics_history.json').write_text('{}')
    with pytest.raises(AgentError):
        list(iter_metric_lines(target))


def test_target_restart_after_attach_disables_elapsed_but_preserves_effective_tokens(pair):
    state, payload, _, target, _ = pair
    attach_metric_history(state, payload)
    attempts = state['runs']['target']['attempts'] + [
        {'id': 'restart', 'source_index': 5, 'resume_tokens': 20}]
    (target / 'run.json').write_text(json.dumps({'attempts': attempts}))
    with (target / 'metrics.jsonl').open('a') as stream:
        stream.write(json.dumps({'event': 'validation', 'optimizer_step': 3, 'tokens_seen': 25,
                                 'elapsed_s': 2, 'perplexity': 34}) + '\n')
    for axis, positions in [('tokens', [0, 10, 20, 25]), ('step', [0, 1, 2, 3]), ('elapsed_s', [])]:
        result = metric_series({'runs': [{'id': 'new', 'path': str(target)}],
                                'metric': 'val_ppl', 'axis': axis})['new']
        assert [point['x'] for point in result['points']] == positions
        assert 'elapsed_s' not in result['axes']
        assert any('耗时轴不可用' in warning for warning in result['warnings'])


def test_checkpoint_hashing_does_not_require_python_311(pair, monkeypatch):
    monkeypatch.delattr(hashlib, 'file_digest', raising=False)
    state, payload, _, _, _ = pair
    assert attach_metric_history(state, payload)['attached']
