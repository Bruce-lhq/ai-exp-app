"""Agent-facing CLI operations retain the workbench's validation and safety rules."""
import copy
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.client import APIError
from ai_exp_app.db import Store
from ai_exp_app.history.api import create_router as history_router
from ai_exp_app.projects.api import create_router as projects_router
from ai_exp_app.runs.service import RunService
from ai_exp_remote.queue_edit import change
from ai_exp_remote.state import AgentError


class APIClient:
    def __init__(self, app):
        self.client = TestClient(app)

    def request(self, method, path, body=None):
        response = self.client.request(method, path, json=body)
        if response.status_code >= 400:
            raise APIError(response.status_code, response.json()['detail'])
        return response.json() if 'application/json' in response.headers.get('content-type', '') else response.content

    def get(self, path):
        return self.request('GET', path)

    def post(self, path, body=None):
        return self.request('POST', path, body)


@pytest.fixture
def invoke(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'workspace'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.local.json'))

    def run(*arguments):
        code = cli.main(list(arguments))
        result = capsys.readouterr()
        try:
            value = json.loads(result.out)
        except ValueError:
            value = result.out
        return code, value, result.err
    return run


@pytest.fixture
def history(tmp_path, monkeypatch):
    store = Store(tmp_path / 'history.sqlite')
    app = FastAPI()
    app.include_router(history_router(store, tmp_path / 'cache'))
    client = APIClient(app)
    monkeypatch.setattr(cli, 'client_for', lambda *_: client)
    rows = []
    for name in ('Alpha', 'Beta'):
        source = tmp_path / name
        source.mkdir()
        (source / 'args.json').write_text('{"learning_rate":0.01}')
        (source / 'metrics.jsonl').write_text('{"step":1,"loss":2}\n')
        rows.append(client.post('/api/history/import', {'source': {'kind': 'local', 'path': str(source)}, 'name': name}))
    return store, rows


def test_targeted_sync_show_summary_and_export_preserve_other_history(history, invoke, tmp_path):
    _, rows = history
    first, second = rows
    for row in rows:
        source = Path(row['source']['path'])
        (source / 'args.json').write_text('{"learning_rate":0.02}')
        (source / 'metrics.jsonl').write_text('{"step":1,"loss":2}\n{"step":2,"loss":1}\n')
    code, result, _ = invoke('history', 'sync', first['id'])
    assert code == 0 and result[0]['parameters']['learning_rate'] == .02
    assert invoke('history', 'show', second['id'])[1]['parameters']['learning_rate'] == .01
    summary = invoke('history', 'metrics', first['id'], '--metric', 'loss', '--summary')[1]
    assert summary['record_count'] == 2 and 'records' not in summary
    limited = invoke('history', 'metrics', first['id'], '--metric', 'loss', '--limit', '1')[1]
    assert limited['record_count'] == 2 and len(limited['records']) == 1
    assert limited['records'][0]['value'] == 1
    archive = tmp_path / 'selected.zip'
    assert invoke('history', 'export', first['id'], second['id'], '--output', str(archive))[0] == 0
    with zipfile.ZipFile(archive) as exported:
        assert json.loads(exported.read('Alpha/args.json'))['learning_rate'] == .02
        assert json.loads(exported.read('Beta/args.json'))['learning_rate'] == .01
    assert invoke('history', 'sync')[0] == 0
    assert invoke('history', 'show', second['id'])[1]['parameters']['learning_rate'] == .02


def test_history_filters_order_annotations_and_dry_run_keep_sources(history, invoke):
    _, rows = history
    first, second = rows
    assert invoke('history', 'order', second['id'], first['id'])[0] == 0
    assert invoke('history', 'list', '--compact', '--limit', '1')[1][0]['id'] == second['id']
    assert invoke('history', 'annotate', first['id'], 'seed', '7')[0] == 0
    assert invoke('history', 'annotate', first['id'], 'learning_rate', '9')[0] == 4
    assert invoke('history', 'show', first['id'])[1]['parameters']['learning_rate'] == .01
    code, preview, _ = invoke('history', 'delete', first['id'], '--scope', 'local', '--dry-run')
    assert code == 0 and preview['targets'] == [first['cache_dir']]
    assert Path(first['cache_dir']).exists() and Path(first['source']['path']).exists()
    assert invoke('history', 'remove', first['id'])[0] == 0
    assert len(invoke('history', 'list')[1]) == 1
    rows = invoke('history', 'list', '--all', '--visibility', 'removed', '--search', 'alpha', '--compact')[1]
    assert [row['id'] for row in rows] == [first['id']]
    assert 'parameters' not in rows[0] and 'original_parameters' not in rows[0]
    assert Path(first['cache_dir']).exists() and Path(first['source']['path']).exists()
    assert invoke('history', 'restore', first['id'])[0] == 0
    assert len(invoke('history', 'list')[1]) == 2


def test_missing_history_and_deleted_remote_sync_fail_without_touching_cache(history, invoke):
    store, rows = history
    row = rows[0]
    assert invoke('history', 'show', 'missing')[0] == 4
    store.put('history', row['id'], {**row, 'remote_deleted': True})
    assert invoke('history', 'sync', row['id'])[0] == 4
    assert Path(row['cache_dir'], 'args.json').read_text() == '{"learning_rate":0.01}'


@pytest.fixture
def project_client(tmp_path, monkeypatch):
    store = Store(tmp_path / 'projects.sqlite')
    store.put('projects', 'p', {'id': 'p', 'name': 'Test project', 'remote_path': '/code', 'ssh_alias': 'gpu'})
    store.put('presets', 'preset', {'id': 'preset', 'name': 'Baseline', 'project_id': 'p',
        'parameters': {'training': {'lr': .1}, 'runtime': {'gpu_count': 1}}})
    requested = []

    def schema(store, identity, code=None, refresh=False):
        requested.append(code)
        return {'fields': [{'key': 'lr', 'kind': 'number', 'has_default': True, 'default': .1}]}
    monkeypatch.setattr('ai_exp_app.projects.api.schema_for', schema)
    app = FastAPI()
    app.include_router(projects_router(store))
    client = APIClient(app)
    monkeypatch.setattr(cli, 'client_for', lambda *_: client)
    return client, requested


def test_validation_uses_selected_code_and_same_preset_overrides_without_submission(project_client, invoke):
    _, requested = project_client
    code, result, _ = invoke('run', 'validate', 'p', '--preset', 'Baseline', '--set', 'lr=0.3', '--gpu-count', '2', '--ref', 'v1')
    assert code == 0 and result['parameters'] == {'training': {'lr': .3}, 'runtime': {'gpu_count': 2}}
    assert requested[-1] == {'kind': 'ref', 'ref': 'v1'}
    assert 'schema' not in result
    code, _, error = invoke('run', 'validate', 'p', '--preset', 'Baseline', '--set', 'lr=wrong')
    assert code == 4 and 'lr' in error
    assert invoke('preset', 'show', 'p', 'preset')[1]['parameters']['training']['lr'] == .1
    assert invoke('preset', 'rename', 'p', 'preset', 'Changed')[0] == 0
    assert invoke('preset', 'list', 'p', '--search', 'changed', '--compact')[1] == [{'id': 'preset', 'name': 'Changed', 'project_id': 'p'}]


def test_gpu_override_updates_mapped_worker_for_selected_code_only_when_requested(project_client, invoke, monkeypatch):
    requests = []

    def schema(store, identity, code=None, refresh=False):
        requests.append((code, refresh))
        return {'fields': [
            {'key': 'lr', 'kind': 'number', 'has_default': True, 'default': .1},
            {'key': 'workers', 'kind': 'integer', 'has_default': True, 'default': 1}],
            'integration': {'runtime': {'workers_parameter': 'workers'}}}
    monkeypatch.setattr('ai_exp_app.projects.api.schema_for', schema)
    code, result, _ = invoke('run', 'validate', 'p', '--preset', 'Baseline', '--set', 'workers=3', '--gpu-count', '2', '--ref', 'release')
    assert code == 0 and result['parameters']['training']['workers'] == 2
    assert result['parameters']['runtime']['gpu_count'] == 2
    assert requests == [({'kind': 'ref', 'ref': 'release'}, False)] * 2
    requests.clear()
    code, result, _ = invoke('run', 'validate', 'p', '--preset', 'Baseline', '--set', 'workers=3')
    assert code == 0 and result['parameters']['runtime']['gpu_count'] == 3
    assert requests == [(None, False)]  # Only validation reads schema; the CLI adds no request.


def test_submission_prints_request_id_before_failure_and_preserves_it_on_retry(tmp_path, monkeypatch, invoke):
    parameters = tmp_path / 'parameters.json'
    parameters.write_text('{"training":{"lr":0.1},"runtime":{"gpu_count":1}}')
    calls = []

    class Client:
        def request(self, method, path, body=None):
            calls.append((method, path, copy.deepcopy(body)))
            if path.startswith('/api/requests/'):
                return {'found': True, 'result': {'run_id': path.rsplit('/', 1)[-1]}}
            if len(calls) == 1:
                raise APIError(502, 'reply lost after remote accepted request')
            return {'id': body['request_id']}
        def post(self, path, body=None): return self.request('POST', path, body)
        def get(self, path): return self.request('GET', path)
    monkeypatch.setattr(cli, 'client_for', lambda *_: Client())
    code, _, error = invoke('run', 'queue', 'p', '--parameters', str(parameters))
    request_id = calls[0][2]['request_id']
    assert code == 4 and request_id in error
    assert error.index(request_id) < error.index('API 502')
    assert invoke('run', 'request', request_id)[1]['found'] is True
    code, result, _ = invoke('run', 'queue', 'p', '--parameters', str(parameters), '--request-id', request_id)
    assert code == 0 and result['request_id'] == request_id
    assert calls[0][2] == calls[-1][2]


def test_run_log_tail_is_bounded_and_json_preserves_cursor(monkeypatch, invoke):
    class Client:
        request = None
        def get(self, path):
            assert path == '/api/runs/r/log?offset=0&limit=4096&tail=true'
            return {'text': 'latest\n', 'next_offset': 20000, 'total_size': 20000}
    monkeypatch.setattr(cli, 'client_for', lambda *_: Client())
    code, result, _ = invoke('run', 'log', 'r', '--tail', '--limit', '4096', '--json')
    assert code == 0 and result['next_offset'] == 20000
    assert invoke('run', 'log', 'r', '--tail', '--limit', '4096')[1] == 'latest\n'


def test_doctor_reports_failed_remote_connection_but_local_check_stays_offline(monkeypatch, invoke):
    calls = []
    class Client:
        request = None
        def get(self, path):
            calls.append(path)
            return {'configured': True}
        def post(self, path):
            calls.append(path)
            return {'connected': False, 'error': 'offline'}
    monkeypatch.setattr(cli, 'client_for', lambda *_: Client())
    assert invoke('doctor')[0] == 0
    assert calls == ['/api/health', '/api/settings/local']
    code, _, error = invoke('doctor', '--remote')
    assert code == 4 and 'offline' in error
    assert calls[-1] == '/api/connection/probe'


def test_failed_doctor_preserves_shared_monitor_state(tmp_path, monkeypatch, invoke):
    store = Store(tmp_path / 'doctor.sqlite')
    store.put('projects', 'p', {'id': 'p', 'ssh_alias': 'gpu'})
    service = RunService(store)
    app = FastAPI()
    app.include_router(service.create_router())
    client = APIClient(app)

    @app.get('/api/health')
    @app.get('/api/settings/local')
    def local_health():
        return {'configured': True}

    monkeypatch.setattr(cli, 'client_for', lambda *_: client)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *_: {
        'runs': [{'id': 'r', 'project_id': 'p', 'status': 'running'}],
        'gpus': [], 'queue': [], 'events': [],
    })
    with client.client:
        before = client.post('/api/monitor/snapshot')
        assert before['complete']
        connection = client.get('/api/connection')
        inventory = store.list('runs')

        def unavailable(alias, operation, payload):
            assert (alias, operation, payload) == ('gpu', 'status', {'include_gpus': False})
            raise HTTPException(502, 'remote check timed out')

        monkeypatch.setattr('ai_exp_app.runs.service.remote', unavailable)
        code, _, error = invoke('doctor', '--remote')
        assert code == 4 and 'remote check timed out' in error
        assert client.get('/api/connection') == connection
        assert client.get('/api/monitor/snapshot')['collected_at'] == before['collected_at']
        assert store.list('runs') == inventory

        with service._refresh_lock:
            probe = client.post('/api/connection/probe')
        assert not probe['connected'] and probe['last_checked'] is None
        assert '未发起' in probe['error']
        assert client.get('/api/connection') == connection

        failed = client.post('/api/monitor/snapshot')
        assert not failed['complete'] and failed['stale']
        assert not failed['connection']['connected']
        assert failed['collected_at'] == before['collected_at']


def test_table_differences_preserves_metrics_deltas_and_template(history, invoke, tmp_path):
    store, rows = history
    columns = [{'id': 'name', 'kind': 'name', 'title': 'Name'},
        {'id': 'same', 'kind': 'parameter', 'field': 'same', 'title': 'Same'},
        {'id': 'lr', 'kind': 'parameter', 'field': 'lr', 'title': 'Rate'},
        {'id': 'gpu', 'kind': 'parameter', 'field': 'gpu_count', 'title': 'GPUs'},
        {'id': 'loss', 'kind': 'metric', 'field': 'loss', 'title': 'Loss'},
        {'id': 'delta', 'kind': 'metric_delta', 'parent_id': 'loss', 'title': 'Delta'}]
    store.put('templates', 'comparison', {'id': 'comparison', 'name': 'Comparison', 'columns': columns})
    for index, row in enumerate(rows):
        parameters = {'same': 7, 'training': {'lr': .1}, 'runtime': {'gpu_count': index + 1}}
        # A flat annotation shadows the underlying training value, as in render_table.
        if index: parameters['lr'] = .2
        Path(row['cache_dir'], 'args.json').write_text(json.dumps(parameters))
    code, result, _ = invoke('table', *(row['id'] for row in rows), '--template', 'comparison',
                             '--baseline', rows[0]['id'], '--differences', '--json')
    assert code == 0 and result['headers'] == ['Name', 'Rate', 'GPUs', 'Loss', 'Delta']
    assert result['rows'][0][-1] == '-'
    assert store.get('templates', 'comparison')['columns'] == columns
    plain = invoke('table', *(row['id'] for row in rows), '--template', 'comparison', '--json')[1]
    assert plain['headers'] == ['Name', 'Same', 'Rate', 'GPUs', 'Loss', 'Delta']


def test_queue_edit_cli_preserves_ownership_revision_and_original_task(tmp_path, monkeypatch, invoke):
    store = Store(tmp_path / 'queue.sqlite')
    original = {'id': 'r', 'run_id': 'r', 'display_name': 'original', 'status': 'queued',
        'project_id': 'p', 'project': {'path': '/code'}, 'ssh_alias': 'gpu', 'remote_path': '/runs/r',
        'snapshot': {'id': 'frozen'}, 'parameters': {'training': {'lr': .1}, 'runtime': {'gpu_count': 1}},
        'schema': {'fields': [{'key': 'lr', 'kind': 'number', 'has_default': True, 'default': .1}]}}
    state = {'runs': {'r': copy.deepcopy(original)}, 'queue': ['r'], 'seq': 0, 'events': []}
    store.put('runs', 'r', original)

    def remote(alias, operation, payload):
        try:
            return copy.deepcopy(change(state, operation, payload, lambda run: run['parameters']['training']))
        except AgentError as exc:
            raise HTTPException(409, str(exc)) from exc
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    service = RunService(store)
    monkeypatch.setattr(service, 'refresh', lambda **_: None)
    app = FastAPI()
    app.include_router(service.create_router())
    monkeypatch.setattr(cli, 'client_for', lambda *_: APIClient(app))
    code, run, _ = invoke('queue', 'edit-begin', 'r', '--owner', 'agent')
    assert code == 0
    token = run['edit']['token']
    assert invoke('queue', 'edit-begin', 'r', '--owner', 'other')[0] == 4
    draft = tmp_path / 'draft.json'
    draft.write_text(json.dumps({'display_name': 'updated', 'parameters': {'training': {'lr': .4}, 'runtime': {'gpu_count': 2}}}))
    flags = ('r', '--owner', 'agent', '--token', token, '--file', str(draft))
    assert invoke('queue', 'edit-update', *flags, '--revision', '0')[1]['revision'] == 1
    assert state['runs']['r']['parameters'] == original['parameters']
    assert invoke('queue', 'edit-save', *flags, '--revision', '0')[0] == 4
    code, saved, _ = invoke('queue', 'edit-save', *flags, '--revision', '1')
    assert code == 0 and saved['parameters']['training']['lr'] == .4
    assert saved['snapshot'] == original['snapshot'] and state['queue'] == ['r']
    assert invoke('queue', 'edit-begin', 'r', '--owner', 'agent')[0] == 0
    assert invoke('queue', 'edit-cancel', 'r', '--owner', 'other')[0] == 4
    assert invoke('queue', 'edit-cancel', 'r', '--owner', 'other', '--yes')[0] == 0
    assert 'edit' not in state['runs']['r']
