import base64
import gzip
import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService
from ai_exp_remote import rpc


def timing():
    return {'target_tokens': 5e9, 'first_train': {'tokens': 1e7, 'elapsed_s': 300},
            'first_eval': {'tokens': 5e7, 'elapsed_s': 900},
            'latest': {'tokens': 2e9, 'elapsed_s': 21600}}


@pytest.fixture
def service(tmp_path):
    store = Store(tmp_path / 'db')
    store.config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'config.json')
    store.config.save_local_settings({'ssh_alias': 'cloud'})
    return RunService(store)


def response():
    return {'runs': [
        {'id': 'active', 'display_name': 'Active training', 'status': 'running', 'gpu_ids': [0], 'remote_path': '/runs/active',
         'progress': '2B/5B', 'progress_timing': timing(), 'schema': {'large': True},
         'training': {'tokens_seen': 2e9, 'target_tokens': 5e9, 'step': 1500, 'loss': .1, 'ppl': 1.1, 'val_count': 3},
         'parameters': {'training': {'large': True}}},
        {'id': 'queued', 'status': 'queued', 'gpu_ids': [0], 'progress_timing': timing()},
        *[{'id': 'failed-' + str(i), 'status': 'failed', 'ended_at': i, 'error': 'exit 1'} for i in range(15)],
    ], 'external_runs': [{'id': 'external', 'status': 'external_running', 'external': True, 'gpu_ids': [1]}],
        'gpus': [{'index': i, 'available': False, 'memory_used': 10, 'memory_total': 20,
                  'utilization': 40, 'uuid': 'gpu-' + str(i)} for i in range(3)],
        'queue': ['queued'], 'paused': True, 'events': []}


def test_full_snapshot_samples_empty_workspace_once_and_keeps_output_small(service, monkeypatch):
    calls = []

    def remote(*args):
        calls.append(args)
        return response()

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    result = service.monitor_snapshot()
    assert calls == [('cloud', 'status', {'include_gpus': True, 'fresh': True, 'monitor_summary': True})]
    assert result['complete'] and not result['stale']
    assert result['connection']['connected']
    assert result['snapshot_at'] == result['checked_at']
    assert result['collected_at'] == result['snapshot_at'] and result['error_count'] == 0
    assert {row['id'] for row in result['runs']} == {'active', 'queued', 'external'}
    active = next(row for row in result['runs'] if row['id'] == 'active')
    assert active['progress_fraction'] == .4
    assert active['remaining_seconds'] == pytest.approx(3e9 * 20700 / 1.95e9)
    assert active['run_id'] == active['id'] == 'active'
    assert active['display_name'] == active['name'] == 'Active training'
    assert active['eta_seconds'] == active['remaining_seconds'] == active['training']['eta_seconds']
    shown = service.display_run(service.run('active'), [])
    assert active['training'] == shown['training'] and active['progress'] == shown['progress']
    assert active['training']['step'] == 1500
    assert 'parameters' not in active and 'schema' not in active
    assert next(row for row in result['runs'] if row['id'] == 'queued')['remaining_seconds'] is None
    assert result['gpus'][0]['run_ids'] == ['active']
    assert result['gpus'][2]['available'] is False and result['gpus'][2]['run_ids'] == []
    assert result['gpus'][0]['memory_unit'] == 'MiB'
    assert result['queue'] == {'paused': True, 'run_ids': ['queued']}
    assert len(result['recent_failures']) == 10
    assert result['recent_failures'][0]['id'] == 'failed-14'


def test_cached_snapshot_survives_restart_and_does_not_refresh(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    fresh = service.monitor_snapshot()

    def unexpected(*args):
        pytest.fail('cached snapshot accessed the cloud')

    monkeypatch.setattr('ai_exp_app.runs.service.remote', unexpected)
    restarted = RunService(service.store)
    cached = restarted.monitor_snapshot(cached=True)
    assert cached['snapshot_at'] == fresh['snapshot_at']
    assert cached['gpus'] == fresh['gpus'] and cached['runs'] == fresh['runs']


def test_failed_refresh_preserves_last_snapshot_time_and_data(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.time.time', lambda: 100.)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    fresh = service.monitor_snapshot()

    def disconnected(*args):
        raise HTTPException(502, 'connection lost')

    monkeypatch.setattr('ai_exp_app.runs.service.time.time', lambda: 150.)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', disconnected)
    failed = service.monitor_snapshot()
    assert failed['snapshot_at'] == fresh['snapshot_at'] == 100.
    assert failed['checked_at'] == 150. and failed['age_seconds'] == 50.
    assert failed['collected_at'] == 100. and failed['error_count'] == 1
    assert failed['stale'] and not failed['complete'] and not failed['connection']['connected']
    assert failed['gpus'] == fresh['gpus'] and failed['runs'] == fresh['runs']
    assert failed['errors'][0] == {'source': 'connection', 'message': 'connection lost'}


def test_partial_gpu_failure_preserves_inventory_but_marks_it_stale(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    fresh = service.monitor_snapshot()
    partial = {**response(), 'gpus': [], 'gpu_error': 'GPU probe unavailable'}
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: partial)
    failed = service.monitor_snapshot()
    assert failed['connection']['connected'] and not failed['complete'] and failed['stale']
    assert failed['snapshot_at'] == fresh['snapshot_at']
    assert failed['collected_at'] == fresh['collected_at'] and failed['error_count'] == 1
    assert failed['gpus'] == fresh['gpus']
    assert {'source': 'gpus', 'message': 'GPU probe unavailable'} in failed['errors']


def test_cached_empty_snapshot_is_explicitly_unavailable(service):
    result = service.monitor_snapshot(cached=True)
    assert result['snapshot_at'] is None and result['checked_at'] is None
    assert result['age_seconds'] is None and result['stale'] and not result['complete']
    assert result['errors']
    assert result['collected_at'] is None and result['error_count'] == len(result['errors'])


def test_legacy_cached_snapshot_gains_aliases_without_refreshing_or_changing_time(service, monkeypatch):
    original = {'source': service.monitor_source(), 'snapshot_at': 100., 'checked_at': 110.,
                'complete': False, 'gpus': [], 'errors': [{'source': 'gpus', 'message': 'offline'}],
                'runs': [{'id': 'old', 'name': 'Old training', 'status': 'running',
                          'tokens': 200, 'target_tokens': 500, 'remaining_seconds': 12., 'progress': '200/500'}],
                'recent_failures': [{'id': 'failed', 'name': 'Failed experiment', 'status': 'failed',
                                     'remaining_seconds': None}]}
    service.store.put('system', 'monitor_snapshot', original)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: pytest.fail('cached snapshot connected'))
    monkeypatch.setattr('ai_exp_app.runs.service.time.time', lambda: 150.)
    cached = service.monitor_snapshot(cached=True)
    assert cached['snapshot_at'] == cached['collected_at'] == 100.
    assert cached['checked_at'] == 110. and cached['age_seconds'] == 50. and cached['stale']
    assert cached['error_count'] == 1
    row = cached['runs'][0]
    assert row['run_id'] == row['id'] == 'old'
    assert row['display_name'] == row['name'] == 'Old training'
    assert row['eta_seconds'] == row['remaining_seconds'] == row['training']['eta_seconds'] == 12.
    assert row['training']['tokens_seen'] == 200 and row['training']['step'] is None
    assert cached['recent_failures'][0]['run_id'] == 'failed'
    assert service.store.get('system', 'monitor_snapshot') == original


def test_multiple_collection_errors_have_exact_count(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: {
        **response(), 'gpu_error': 'GPU unavailable', 'external_error': 'inventory unavailable'})
    snapshot = service.monitor_snapshot()
    assert snapshot['error_count'] == len(snapshot['errors']) == 2
    assert snapshot['collected_at'] is None and not snapshot['complete'] and snapshot['stale']


def test_snapshot_identifies_actual_project_alias_and_cloud_source(service, monkeypatch):
    service.store.put('projects', 'p', {'id': 'p', 'ssh_alias': 'project-cloud'})
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    snapshot = service.monitor_snapshot()
    assert snapshot['source'] == {
        'connection_mode': 'ssh', 'ssh_alias': 'project-cloud',
        'remote_root': service.store.config.local_settings['remote_root'], 'remote_state_dir': '',
    }


@pytest.mark.parametrize('changed', [{'ssh_alias': 'other'}, {'remote_root': '/other'},
                                    {'remote_state_dir': '/other/state'}])
def test_cached_snapshot_of_another_source_is_explicitly_unavailable(service, monkeypatch, changed):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    service.monitor_snapshot()
    service.store.config.save_local_settings(changed)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: pytest.fail('cached snapshot connected'))
    cached = service.monitor_snapshot(cached=True)
    assert not cached['complete'] and cached['snapshot_at'] is None
    assert cached['gpus'] == [] and cached['runs'] == []
    assert 'different cloud source' in cached['errors'][0]['message']
    for key, value in changed.items():
        assert cached['source'][key] == value


def test_connection_failure_after_source_switch_cannot_reuse_old_data(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    service.monitor_snapshot()
    service.store.config.save_local_settings({'ssh_alias': 'other'})

    def disconnected(*args):
        raise HTTPException(502, 'other cloud is offline')

    monkeypatch.setattr('ai_exp_app.runs.service.remote', disconnected)
    failed = service.monitor_snapshot()
    assert not failed['complete'] and failed['snapshot_at'] is None
    assert failed['gpus'] == [] and failed['runs'] == []
    assert failed['source']['ssh_alias'] == 'other'


def test_fresh_snapshot_never_includes_old_managed_rows_absent_from_current_response(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: response())
    service.monitor_snapshot()
    service.store.config.save_local_settings({'ssh_alias': 'other'})
    current = {**response(), 'runs': [], 'external_runs': [], 'queue': []}
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: current)
    fresh = service.monitor_snapshot()
    assert fresh['complete'] and fresh['source']['ssh_alias'] == 'other'
    assert fresh['runs'] == [] and fresh['recent_failures'] == []
    assert all(gpu['run_ids'] == [] for gpu in fresh['gpus'])
    assert service.store.get('runs', 'active') is not None  # Do not delete unrelated cached records.


def test_ordinary_poll_stays_lightweight_and_does_not_replace_complete_snapshot(service, monkeypatch):
    monkeypatch.setattr('ai_exp_app.runs.service.time.time', lambda: 100.)
    calls = []

    def remote(alias, operation, payload):
        calls.append(payload)
        return response() if payload['include_gpus'] else {**response(), 'gpus': []}

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    fresh = service.monitor_snapshot()
    monkeypatch.setattr('ai_exp_app.runs.service.time.time', lambda: 131.)
    service.refresh()
    cached = service.monitor_snapshot(cached=True)
    assert calls == [{'include_gpus': True, 'fresh': True, 'monitor_summary': True}, {'include_gpus': False}]
    assert cached['gpus'] == fresh['gpus'] and cached['snapshot_at'] == 100.
    assert cached['stale'] and cached['age_seconds'] == 31.


def test_concurrent_complete_snapshots_share_one_collection(service, monkeypatch):
    entered, duplicate, release = (threading.Event() for _ in range(3))
    calls = []

    def remote(*args):
        calls.append(args)
        (entered if len(calls) == 1 else duplicate).set()
        assert release.wait(2)
        return response()

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.monitor_snapshot)
        assert entered.wait(2)
        second = pool.submit(service.monitor_snapshot)
        try:
            assert not duplicate.wait(.15)
        finally:
            release.set()
        one, two = first.result(timeout=2), second.result(timeout=2)
        assert one['snapshot_at'] == two['snapshot_at']
        assert one['gpus'] == two['gpus'] and one['runs'] == two['runs']
    assert len(calls) == 1


@pytest.mark.parametrize('status', ['paused', 'completed', 'failed', 'queued', 'external_exited'])
def test_terminal_or_queued_eta_is_unknown(status):
    from ai_exp_app.runs.monitor import remaining_seconds
    assert remaining_seconds({'status': status, 'progress_timing': timing()}) is None


@pytest.mark.parametrize('changed', [
    {'first_eval': None}, {'latest': {'tokens': 1, 'elapsed_s': 5}},
    {'latest': {'tokens': float('nan'), 'elapsed_s': 10}},
    {'latest': {'tokens': 2e9, 'elapsed_s': float('inf')}},
    {'target_tokens': float('inf')},
])
def test_eta_rejects_missing_or_reset_progress(changed):
    from ai_exp_app.runs.monitor import remaining_seconds
    assert remaining_seconds({'status': 'running', 'progress_timing': {**timing(), **changed}}) is None


def test_eta_uses_current_attempt_and_later_anchor():
    from ai_exp_app.runs.monitor import remaining_seconds
    assert remaining_seconds({'status': 'running', 'progress_timing': {
        'target_tokens': 5e9, 'first_train': {'tokens': 2e9, 'elapsed_s': 60},
        'first_eval': {'tokens': 2.05e9, 'elapsed_s': 120},
        'latest': {'tokens': 2.1e9, 'elapsed_s': 180}}}) == 3480
    before_train = {**timing(), 'first_eval': {'tokens': 0, 'elapsed_s': 100}}
    assert remaining_seconds({'status': 'external_running', 'progress_timing': before_train}) == pytest.approx(32110.5527638191)


@pytest.mark.parametrize('payload', [{'include_gpus': True}, {'include_gpus': False, 'fresh': True},
                                   {'include_gpus': False, 'monitor_summary': True}])
def test_explicit_dynamic_snapshot_bypasses_and_does_not_poison_status_cache(monkeypatch, capsys, payload):
    result = {'gpus': [{'index': 1}], 'external_runs': [{'id': 'new'}], 'padding': 'x' * 5000}
    monkeypatch.setattr(rpc, '_status_cache_key', lambda: 'unchanged-state')
    monkeypatch.setattr(rpc, '_status_cache_load', lambda *_: pytest.fail('fresh request read stale full-response cache'))
    monkeypatch.setattr(rpc, '_status_cache_store', lambda *_: pytest.fail('fresh response polluted lightweight cache'))
    monkeypatch.setattr(rpc, 'handle', lambda request: result)
    monkeypatch.setattr(rpc.sys, 'stdin', io.StringIO(json.dumps({
        'version': 1, 'request_id': 'snapshot', 'operation': 'status',
        'payload': payload, 'accept_encoding': 'gzip'})))
    rpc.main()
    output = json.loads(capsys.readouterr().out)
    assert output['ok']
    assert json.loads(gzip.decompress(base64.b64decode(output['result']))) == result
