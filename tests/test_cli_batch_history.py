"""Batch history plans freeze selection and preserve backend deletion guards."""
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.app import create_app
from ai_exp_app.cli_batch_history import dispatch
from ai_exp_app.client import APIError


@pytest.fixture
def batch(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(workspace / 'config.local.json'))
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(workspace))
    app = create_app(workspace)
    browser = TestClient(app, base_url='http://127.0.0.1')
    browser.get('/')
    browser.headers['Origin'] = 'http://127.0.0.1'

    class Client:
        def __init__(self): self.calls = []

        def request(self, method, path, body=None):
            if body is None and method not in {'GET', 'HEAD'}:
                body = {}
            self.calls.append((method, path, body))
            response = browser.request(method, path, json=body)
            if response.is_error:
                raise APIError(response.status_code, response.json()['detail'])
            return response.json()

        def get(self, path): return self.request('GET', path)
        def post(self, path, body=None): return self.request('POST', path, {} if body is None else body)

    client = Client()
    monkeypatch.setattr(cli, 'client_for', lambda *args: client)

    def invoke(*args):
        return dispatch(cli.parser().parse_args(['batch', *args]), client)

    def write(value, name='manifest.json'):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def history(name, parameters=None, **fields):
        source = tmp_path / name
        source.mkdir()
        (source / 'args.json').write_text(json.dumps(parameters or {'seed': 0}))
        record = client.post('/api/history/import', {'source': {'kind': 'local', 'path': str(source)}, 'name': name})
        record.update(status='completed', **fields)
        app.state.store.put('history', record['id'], record)
        return record

    return app, client, invoke, write, history


def cache(record):
    return Path(record['cache_dir'])


def test_selection_matches_all_filters_and_nested_parameter_precedence(batch):
    app, client, invoke, write, history = batch
    chosen = history('trial-a', {'seed': 2, 'training': {'seed': 99, 'mask': [1, 2], 'active': False}, 'runtime': {'gpu_count': 2}},
                     tags=['baseline', 'review'], notes='chosen')
    history('trial-b', {'seed': 2, 'training': {'mask': [1, 2], 'active': True}, 'runtime': {'gpu_count': 2}}, tags=['baseline'])
    history('other', {'seed': 3})
    result = invoke('select', '--search', 'trial', '--status', 'completed', '--source', 'local',
                    '--tag', 'baseline', '--tag', 'review', '--where', 'seed=2', '--where', 'mask=[1,2]',
                    '--where', 'active=false', '--where', 'gpu_count=2')
    assert result['count'] == result['total_matches'] == 1 and result['truncated'] is False
    assert result['items'][0]['id'] == chosen['id']
    assert result['items'][0]['source'] == chosen['source']
    assert invoke('select', '--where', 'missing=null')['total_matches'] == 0
    assert invoke('select', '--where', 'active=0')['total_matches'] == 0
    client.request('DELETE', '/api/history/' + chosen['id'])
    assert invoke('select', '--search', 'trial-a')['count'] == 0
    assert invoke('select', '--visibility', 'removed')['items'][0]['id'] == chosen['id']
    assert invoke('select', '--all')['count'] == 3
    assert invoke('select', chosen['id'])['items'][0]['id'] == chosen['id']


def test_selection_refuses_implicit_all_invalid_ids_and_truncation(batch):
    app, client, invoke, write, history = batch
    first, second = history('a'), history('b')
    for args in [(), ('--limit', '1'), ('--search', ''), ('--all', '--limit', '0'),
                 (first['id'], '--search', 'a'), (first['id'], first['id']), ('missing',),
                 ('--where', 'seed'), ('--where', 'seed=0', '--where', 'seed=1')]:
        with pytest.raises(ValueError): invoke('select', *args)
    selected = invoke('select', '--all', '--limit', '1')
    assert selected['total_matches'] == 2 and selected['count'] == 1 and selected['truncated'] is True
    for action in ('archive', 'remove', 'restore'):
        with pytest.raises(ValueError): invoke(action, '--file', write(selected))
    with pytest.raises(ValueError): invoke('delete', '--file', write(selected), '--dry-run')
    with pytest.raises(ValueError): invoke('archive', '--file', write(invoke('select', '--search', 'none')))
    assert cache(first).exists() and cache(second).exists()


def test_visibility_batch_uses_frozen_ids_and_keeps_all_files(batch):
    app, client, invoke, write, history = batch
    first, second = history('trial-a'), history('trial-b')
    selected = write(invoke('select', '--search', 'trial'))
    later = history('trial-c')
    result = invoke('archive', '--file', selected)
    assert result['counts'] == {'completed': 2, 'failed': 0, 'not_attempted': 0}
    assert all(app.state.store.get('history', record['id'])['visibility'] == 'archived' for record in (first, second))
    assert app.state.store.get('history', later['id'])['visibility'] == 'visible'
    assert len(invoke('remove', '--file', selected)['completed']) == 2
    assert len(invoke('restore', '--file', selected)['completed']) == 2
    assert all(cache(record).exists() and Path(record['source']['path']).exists() for record in (first, second, later))


def test_changed_source_blocks_entire_visibility_batch(batch):
    app, client, invoke, write, history = batch
    first, second = history('a'), history('b')
    selected = write(invoke('select', first['id'], second['id']))
    current = app.state.store.get('history', second['id'])
    current['source'] = {**current['source'], 'path': '/changed'}
    app.state.store.put('history', second['id'], current)
    result = invoke('archive', '--file', selected)
    assert result.exit_code == 4 and result['completed'] == []
    assert result['failed'][0]['id'] == second['id'] and result['not_attempted'] == [first['id'], second['id']]
    assert app.state.store.get('history', first['id'])['visibility'] == 'visible'


def test_preview_and_delete_use_exact_tokens_without_rematching_or_refresh(batch):
    app, client, invoke, write, history = batch
    first, second = history('a'), history('b')
    selection = invoke('select', first['id'], second['id'])
    with pytest.raises(ValueError): invoke('delete', '--file', write(selection), '--yes')
    plan = invoke('delete', '--file', write(selection), '--dry-run', '--scope', 'local')
    assert plan['kind'] == 'history-deletion' and plan['count'] == 2 and plan['total_bytes'] > 0
    assert all(cache(record).exists() for record in (first, second))
    tokens = [item['preview']['confirmation_token'] for item in plan['items']]
    client.calls.clear()
    result = invoke('delete', '--file', write(plan), '--yes')
    assert len(result['deleted']) == 2 and result['failed'] == []
    assert not any(cache(record).exists() for record in (first, second))
    assert all(Path(record['source']['path']).exists() for record in (first, second))
    confirmations = [body['confirmation_token'] for method, path, body in client.calls if path.endswith('/delete-confirm')]
    assert confirmations == tokens
    assert not any(path.endswith('/delete-preview') or path == '/api/history' for method, path, body in client.calls)


def test_any_preview_failure_returns_nonexecutable_report_and_attempts_every_target(batch):
    app, client, invoke, write, history = batch
    records = [history(name) for name in ('a', 'b', 'c')]
    (cache(records[1]) / 'link').symlink_to(Path(records[1]['source']['path']) / 'args.json')
    selection = write(invoke('select', *[record['id'] for record in records]))
    result = invoke('delete', '--file', selection, '--dry-run')
    assert result.exit_code == 4 and result['kind'] == 'history-deletion-preview-failed'
    assert result['deleted'] == [] and result['failed'][0]['id'] == records[1]['id']
    assert len([call for call in client.calls if call[1].endswith('/delete-preview')]) == 3
    assert len(result['items']) == 2 and all('confirmation_token' not in item['preview'] for item in result['items'])
    with pytest.raises(ValueError): invoke('delete', '--file', write(result), '--yes')
    assert all(cache(record).exists() for record in records)


def test_previews_expiring_during_preparation_are_not_executable(batch, monkeypatch):
    app, client, invoke, write, history = batch
    records = [history('a'), history('b')]
    selection = write(invoke('select', *[record['id'] for record in records]))
    clock = {'now': time.time()}
    monkeypatch.setattr('ai_exp_app.cli_batch_history.time', SimpleNamespace(time=lambda: clock['now']))
    original = client.post

    def slow_preview(path, body=None):
        result = original(path, body)
        if path.endswith('/delete-preview'): clock['now'] += 100
        return result

    monkeypatch.setattr(client, 'post', slow_preview)
    result = invoke('delete', '--file', selection, '--dry-run')
    assert result.exit_code == 4 and result['kind'] == 'history-deletion-preview-failed'
    assert all('expired' in error['detail'] for error in result['failed'])
    assert all(cache(record).exists() for record in records)


@pytest.mark.parametrize('change', ['expired', 'source', 'running'])
def test_all_execution_prechecks_happen_before_first_deletion(batch, change):
    app, client, invoke, write, history = batch
    records = [history('a'), history('b')]
    plan = invoke('delete', '--file', write(invoke('select', *[record['id'] for record in records])), '--dry-run')
    if change == 'expired':
        plan['items'][1]['preview']['expires_at'] = time.time() - 1
    elif change == 'source':
        app.state.store.put('history', records[1]['id'], {**records[1], 'source': {'kind': 'local', 'path': '/changed'}})
    else:
        app.state.store.put('runs', records[1]['id'], {'id': records[1]['id'], 'status': 'running'})
    client.calls.clear()
    result = invoke('delete', '--file', write(plan), '--yes')
    assert result.exit_code == 4 and result['stage'] == 'precheck' and result['deleted'] == []
    assert result['failed'][0]['id'] == records[1]['id']
    assert not any(path.endswith('/delete-confirm') for method, path, body in client.calls)
    assert all(cache(record).exists() for record in records)


def test_invalid_manifest_shapes_duplicate_ids_tokens_and_changed_scope_fail_before_mutation(batch):
    app, client, invoke, write, history = batch
    records = [history('a'), history('b')]
    selection = invoke('select', *[record['id'] for record in records])
    duplicate = {**selection, 'items': [selection['items'][0], selection['items'][0]]}
    with pytest.raises(ValueError): invoke('archive', '--file', write(duplicate))
    plan = invoke('delete', '--file', write(selection), '--dry-run')
    with pytest.raises(ValueError): invoke('delete', '--file', write(plan), '--scope', 'remote', '--yes')
    duplicate = json.loads(json.dumps(plan))
    duplicate['items'][1]['preview']['confirmation_token'] = duplicate['items'][0]['preview']['confirmation_token']
    with pytest.raises(ValueError): invoke('delete', '--file', write(duplicate), '--yes')
    invalid = json.loads(json.dumps(plan))
    invalid['items'][0]['preview']['targets'] = []
    with pytest.raises(ValueError): invoke('delete', '--file', write(invalid), '--yes')
    assert all(cache(record).exists() for record in records)


def test_delete_requires_confirmation_and_never_renews_plan(batch, monkeypatch):
    app, client, invoke, write, history = batch
    record = history('a')
    plan = invoke('delete', '--file', write(invoke('select', record['id'])), '--dry-run')
    monkeypatch.setattr('sys.stdin', SimpleNamespace(isatty=lambda: False))
    client.calls.clear()
    with pytest.raises(cli.ConfirmationRequired): invoke('delete', '--file', write(plan))
    assert cache(record).exists()
    assert not any(path.endswith(('/delete-preview', '/delete-confirm')) for method, path, body in client.calls)


def test_backend_fingerprint_guard_stops_partial_batch_and_reports_exact_progress(batch):
    app, client, invoke, write, history = batch
    records = [history(name) for name in ('a', 'b', 'c')]
    plan = invoke('delete', '--file', write(invoke('select', *[record['id'] for record in records])), '--dry-run')
    (cache(records[1]) / 'new-file').write_text('changed after review')
    result = invoke('delete', '--file', write(plan), '--yes')
    assert result.exit_code == 4
    assert [item['id'] for item in result['deleted']] == [records[0]['id']]
    assert result['failed'][0]['id'] == records[1]['id'] and result['failed'][0]['status'] == 409
    assert result['not_attempted'] == [records[2]['id']]
    assert not cache(records[0]).exists() and all(cache(record).exists() for record in records[1:])
    assert all(Path(record['source']['path']).exists() for record in records)


def test_lost_delete_response_is_reported_as_uncertain_and_never_retried(batch, monkeypatch):
    app, client, invoke, write, history = batch
    records = [history('a'), history('b')]
    plan = invoke('delete', '--file', write(invoke('select', *[record['id'] for record in records])), '--dry-run')
    original = client.post

    def disconnected(path, body=None):
        result = original(path, body)
        if path.endswith('/delete-confirm'): raise OSError('response lost')
        return result

    monkeypatch.setattr(client, 'post', disconnected)
    result = invoke('delete', '--file', write(plan), '--yes')
    assert result.exit_code == 4 and result['deleted'] == []
    assert result['failed'][0]['may_have_deleted'] is True and result['not_attempted'] == [records[1]['id']]
    assert not cache(records[0]).exists() and cache(records[1]).exists()
    assert len([call for call in client.calls if call[1].endswith('/delete-confirm')]) == 1


def test_visibility_failure_stops_and_preserves_receipt(batch, monkeypatch):
    app, client, invoke, write, history = batch
    records = [history(name) for name in ('a', 'b', 'c')]
    filename = write(invoke('select', *[record['id'] for record in records]))
    original = client.request

    def fail_second(method, path, body=None):
        if method == 'PATCH' and path.endswith(records[1]['id']): raise APIError(409, 'changed')
        return original(method, path, body)

    monkeypatch.setattr(client, 'request', fail_second)
    result = invoke('archive', '--file', filename)
    assert result.exit_code == 4 and result['completed'][0]['id'] == records[0]['id']
    assert result['failed'][0]['id'] == records[1]['id'] and result['not_attempted'] == [records[2]['id']]
    assert all(cache(record).exists() for record in records)
