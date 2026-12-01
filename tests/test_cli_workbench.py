"""Exercise typed workbench commands against the real local API and storage."""
import io
import json

import pytest
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.app import create_app
from ai_exp_app.cli_workbench import NOT_HANDLED, dispatch_workbench
from ai_exp_app.client import APIError


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(root / 'config.local.json'))
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(root))
    app = create_app(root)
    browser = TestClient(app, base_url='http://127.0.0.1')
    browser.get('/')
    browser.headers['Origin'] = 'http://127.0.0.1'

    class LocalClient:
        def request(self, method, path, body=None):
            response = browser.request(method, path, json=body)
            if response.is_error:
                raise APIError(response.status_code, response.json()['detail'])
            return response.json()

        def get(self, path):
            return self.request('GET', path)

        def post(self, path, body=None):
            return self.request('POST', path, {} if body is None else body)

    client = LocalClient()
    monkeypatch.setattr(cli, 'client_for', lambda *args: client)

    def invoke(*args):
        return dispatch_workbench(cli.parser().parse_args(args), client)

    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def offline(*args, **kwargs):
        raise AssertionError('Cached workbench commands must not access SSH')
    monkeypatch.setattr('ai_exp_app.projects.api.remote', offline)
    monkeypatch.setattr('ai_exp_app.analysis.api.remote', offline)
    return app, client, invoke, write


def test_parameters_validate_real_schema_and_display_roundtrip(workbench):
    app, client, invoke, write = workbench
    store = app.state.store
    store.put('projects', 'p', {'id': 'p', 'name': 'Project', 'ssh_alias': 'gpu', 'remote_path': '/code'})
    store.put('schemas', 'p', {'code': {'kind': 'working_tree', 'ref': None}, 'fields': [
        {'key': 'steps', 'kind': 'integer', 'default': 3, 'has_default': True},
    ]})
    assert invoke('parameters', 'initial', 'p')['training'] == {'steps': 3}
    value = invoke('parameters', 'validate', 'p', '--file', write('valid.json', {'steps': '2K'}))
    assert value['parameters']['training'] == {'steps': 2000}
    assert store.list('runs') == []
    with pytest.raises(APIError) as error:
        invoke('parameters', 'validate', 'p', '--file', write('invalid.json', {'steps': 'abc'}))
    assert error.value.status == 422 and error.value.detail['errors'][0]['field'] == 'steps'
    display = {'aliases': {'steps': 'Steps'}, 'stars': ['steps'], 'tags': {'steps': 'training'}, 'order': ['steps']}
    invoke('parameters', 'display-set', 'p', '--file', write('display.json', display))
    assert invoke('parameters', 'display', 'p') == display
    invoke('parameters', 'display-set', 'p', '--file', write('reset-display.json', {}))
    assert invoke('parameters', 'display', 'p') == {}


def test_template_export_edit_save_drives_table_without_ssh(workbench):
    app, client, invoke, write = workbench
    template = invoke('template', 'show', 'default')
    template['name'] = 'Learning rate'
    template['columns'] = [{'id': 'lr', 'kind': 'parameter', 'field': 'lr', 'title': 'LR'}]
    saved = invoke('template', 'save', '--file', write('template.json', template))
    assert saved['id'] != 'default'
    assert invoke('template', 'show', saved['id'])['columns'][0]['field'] == 'lr'
    invoke('template', 'save', '--id', saved['id'], '--name', 'Renamed', '--file', write('template-update.json', saved))
    assert invoke('template', 'show', saved['id'])['name'] == 'Renamed'
    assert len(invoke('template', 'list')) == 2
    assert invoke('template', 'show', 'default')['name'] != 'Renamed'
    source = app.state.config.data_dir / 'source'
    source.mkdir()
    (source / 'args.json').write_text('{"lr":0.001}')
    history = client.post('/api/history/import', {'source': {'kind': 'local', 'path': str(source)}})
    table = client.post('/api/analysis/table', {'history_ids': [history['id']], 'template_id': saved['id']})
    assert table['headers'] == ['LR'] and table['rows'] == [['1e-3']]
    with pytest.raises(APIError) as error:
        invoke('template', 'show', 'missing')
    assert error.value.status == 404


def test_parameter_preview_uses_validated_values_without_rewriting_intent(workbench):
    app, client, invoke, write = workbench
    app.state.store.put('projects', 'p', {'id': 'p', 'name': 'Project', 'ssh_alias': 'gpu', 'remote_path': '/code'})
    schema = {'code': {'kind': 'working_tree', 'ref': None}, 'fields': [
        {'key': 'width', 'kind': 'integer', 'default': 0, 'has_default': True},
    ], 'preview': {'version': 1, 'parameter_count': ['*', ['param', 'width'], 10],
                  'trainable_parameter_count': 8,
                  'automatic': {'width': {'sentinel': 0, 'value': 4}},
                  'derived': {'width': {'when': True, 'layers': 1, 'value': ['param', 'width']}}}}
    app.state.store.put('schemas', 'p', schema)
    filename = write('preview.json', {'training': {'width': 0}, 'runtime': {'gpu_count': 1}})
    result = invoke('parameters', 'preview', 'p', '--file', filename)
    assert result['parameter_count'] == 40 and result['trainable_parameter_count'] == 8
    assert result['resolved_training']['width'] == 4 and result['derived']['width'] == 4
    with open(filename) as stream:
        assert json.load(stream)['training']['width'] == 0
    assert app.state.store.list('runs') == []
    with pytest.raises(APIError) as error:
        invoke('parameters', 'preview', 'p', '--file', write('invalid-preview.json', {'width': 'bad'}))
    assert error.value.status == 422


def test_series_keeps_exact_samples_with_bounded_output(workbench, tmp_path):
    app, client, invoke, write = workbench
    source = tmp_path / 'run'
    source.mkdir()
    (source / 'args.json').write_text('{}')
    (source / 'metrics.jsonl').write_text(''.join(json.dumps({'step': i, 'loss': 300-i}) + '\n' for i in range(250)))
    history = client.post('/api/history/import', {'source': {'kind': 'local', 'path': str(source)}})
    args = ('analysis', 'series', history['id'], '--metric', 'loss', '--axis', 'step')
    result = invoke(*args)
    series = result['series'][0]
    assert len(series['points']) == 200 and series['total_points'] == 250
    assert series['points'][0] == {'x': 0, 'y': 300}
    tail = invoke(*args, '--offset', '200', '--limit', '10')['series'][0]['points']
    assert len(tail) == 10 and tail[0] == {'x': 200, 'y': 100}
    file = write('series.json', {'history_ids': [history['id']], 'metric': 'loss', 'x_axis': 'step'})
    assert len(invoke('analysis', 'series', '--file', file, '--limit', '0')['series'][0]['points']) == 250
    for extra in [('--offset', '-1'), ('--limit', '-1')]:
        with pytest.raises(ValueError): invoke(*args, *extra)
    with pytest.raises(ValueError): invoke('analysis', 'series')
    with pytest.raises(ValueError):
        invoke('analysis', 'series', '--file', write('bad-live.json', {'history_ids': [history['id']], 'live_ids': ['other']}))
    with pytest.raises(ValueError):
        invoke('analysis', 'series', '--file', write('bad-ids.json', {'history_ids': 'text'}), '--live', 'run')


def test_live_series_uses_explicit_run_ids_and_layer_axis(workbench, monkeypatch):
    app, client, invoke, write = workbench
    app.state.store.put('runs', 'live', {'id': 'live', 'ssh_alias': 'gpu', 'remote_path': '/runs/live', 'display_name': 'Live'})
    requests = []

    def remote(alias, operation, payload):
        requests.append((alias, operation, payload))
        return {'live': {'points': [{'x': 1, 'y': 0.5, 'label': 'L1'}], 'metrics': ['R_mean'], 'axes': ['layer']}}

    monkeypatch.setattr('ai_exp_app.analysis.api.remote', remote)
    result = invoke('analysis', 'series', '--live', 'live', '--metric', 'R_mean', '--axis', 'layer')
    assert result['series'][0]['points'] == [{'x': 1, 'y': 0.5, 'label': 'L1'}]
    assert requests[0][2]['runs'] == [{'id': 'live', 'path': '/runs/live'}]
    assert requests[0][2]['axis'] == 'layer'


def test_monitor_notifications_and_failed_refresh(workbench, monkeypatch):
    app, client, invoke, write = workbench
    app.state.store.put('notifications', 'notice', {'id': 'notice', 'read': False, 'run_id': 'r'})
    assert invoke('monitor', 'status')['connected'] is False
    assert invoke('monitor', 'gpus') == []
    assert invoke('monitor', 'notifications', '--unread')[0]['id'] == 'notice'
    invoke('monitor', 'read', 'notice')
    assert invoke('monitor', 'notifications', '--unread') == []
    assert invoke('monitor', 'notifications')[0]['read'] is True
    monkeypatch.setattr(app.state.runs, 'refresh', lambda: None)
    with pytest.raises(APIError) as error: invoke('monitor', 'refresh')
    assert error.value.status == 502
    app.state.runs.connection = {'connected': True, 'error': None}
    assert invoke('monitor', 'refresh')['connected'] is True


def test_monitor_snapshot_json_and_failure_exit_code(workbench, monkeypatch, capsys):
    app, client, invoke, write = workbench
    calls = []

    def remote(*args):
        calls.append(args)
        return {'runs': [], 'external_runs': [], 'gpus': [{'index': 0, 'available': True}], 'queue': [], 'events': []}

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    assert cli.main(['monitor', 'snapshot', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['complete'] and result['gpus'][0]['available']
    assert len(calls) == 1
    assert cli.main(['monitor', 'snapshot', '--cached', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['snapshot_at'] == result['snapshot_at']
    assert len(calls) == 1

    def unavailable(*args):
        raise APIError(502, 'offline')

    monkeypatch.setattr('ai_exp_app.runs.service.remote', unavailable)
    assert cli.main(['monitor', 'snapshot', '--json']) == 3
    failed = json.loads(capsys.readouterr().out)
    assert failed['stale'] and not failed['complete'] and failed['gpus'] == result['gpus']


def test_shared_view_export_from_main_and_stdin_replacement(workbench, tmp_path, monkeypatch, capsys):
    app, client, invoke, write = workbench
    view = {'settings': {'metric': 'loss', 'title': 'Loss'}, 'appearance': {'r': {'name': 'Baseline', 'color': '#123456'}}}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(view)))
    assert invoke('view', 'save', '--file', '-') == view
    target = tmp_path / 'view.json'
    assert cli.main(['view', 'show', '--output', str(target)]) == 0
    assert json.loads(target.read_text()) == view
    assert json.loads(capsys.readouterr().out)['output'] == str(target)
    with pytest.raises(APIError) as error:
        invoke('view', 'save', '--file', write('selection.json', {'history_ids': ['r']}))
    assert error.value.status == 422
    assert invoke('view', 'show') == view


def test_workspace_config_preserves_port_backup_and_reports_offline(workbench, monkeypatch):
    app, client, invoke, write = workbench
    assert invoke('workspace', 'status')['mode'] == 'off'
    configured = invoke('workspace', 'configure', '--mode', 'hub', '--port', '9876')
    assert configured['mode'] == 'hub' and configured['port'] == 9876
    assert list((app.state.config.data_dir / 'backups').glob('*/app.sqlite3'))
    assert invoke('workspace', 'sync')['state'] == 'idle'
    assert invoke('workspace', 'configure', '--mode', 'client')['port'] == 9876

    def disconnected(request): raise RuntimeError('SSH unavailable')
    monkeypatch.setattr(app.state.workspace_sync, 'forward', disconnected)
    with pytest.raises(APIError) as error: invoke('workspace', 'sync')
    assert error.value.status == 502 and error.value.detail['state'] == 'offline'
    assert invoke('workspace', 'status')['state'] == 'offline'
    with pytest.raises(ValueError): invoke('workspace', 'configure', '--mode', 'off', '--port', '0')
    assert invoke('workspace', 'status')['mode'] == 'client'
    with pytest.raises(APIError) as error:
        invoke('workspace', 'resolve', 'missing', '--choice', 'remote')
    assert error.value.status == 409


def test_directory_browsing_and_unknown_group_delegation(workbench, tmp_path, monkeypatch):
    app, client, invoke, write = workbench
    (tmp_path / 'visible').mkdir()
    (tmp_path / '.hidden').mkdir()
    local = invoke('browse', 'local', '--path', str(tmp_path))
    assert any(item['name'] == 'visible' for item in local['entries'])
    assert all(item['name'] != '.hidden' for item in local['entries'])
    requests = []

    def remote(alias, operation, payload):
        requests.append((alias, operation, payload))
        return {'path': payload['path'], 'entries': []}

    monkeypatch.setattr('ai_exp_app.projects.api.remote', remote)
    assert invoke('browse', 'remote', '--alias', 'other', '--path', '/project with spaces')['entries'] == []
    assert requests == [('other', 'list_directory', {'path': '/project with spaces'})]
    assert invoke('run', 'list') is NOT_HANDLED


def test_invalid_documents_and_validation_exit_status(workbench, capsys):
    app, client, invoke, write = workbench
    with pytest.raises(ValueError): invoke('view', 'save', '--file', write('list.json', []))
    with pytest.raises(ValueError):
        invoke('parameters', 'validate', 'p', '--file', write('bad-params.json', {'parameters': []}))
    assert cli.main(['template', 'show', 'missing']) == 4
    assert 'API 404' in capsys.readouterr().err
