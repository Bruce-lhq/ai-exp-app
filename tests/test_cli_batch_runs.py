"""Batch plans freeze reviewed inputs and recover ambiguous submission outcomes."""
import copy
import json
from types import SimpleNamespace

import pytest

from ai_exp_app import cli
from ai_exp_app.cli_batch_runs import checked_plan, dispatch, execute
from ai_exp_app.client import APIError
from ai_exp_app.parameters.validation import validate_parameters


class Workbench:
    def __init__(self):
        self.presets = [{'id': 'preset', 'name': 'Baseline', 'parameters': {
            'training': {'lr': .1, 'seed': 0, 'depth': 2, 'widths': [16, 32], 'workers': 1},
            'runtime': {'gpu_count': 1}}}]
        self.fields = [
            {'key': 'lr', 'kind': 'number', 'default': .1, 'has_default': True, 'constraints': {'min': 0}},
            {'key': 'seed', 'kind': 'integer', 'default': 0, 'has_default': True},
            {'key': 'depth', 'kind': 'integer', 'default': 2, 'has_default': True},
            {'key': 'widths', 'kind': 'number', 'default': [16, 32], 'has_default': True,
             'layerwise': {'element_type': 'integer', 'length_field': 'depth'}},
            {'key': 'workers', 'kind': 'integer', 'default': 1, 'has_default': True}]
        self.calls, self.submitted = [], []
        self.receipts, self.remote_runs, self.local_runs = {}, {}, {}
        self.lose_reply_at, self.connected = None, True

    def request(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if path == '/api/runs/batch':
            result = execute(SimpleNamespace(action='submit'), self, checked_plan(body))
            return {**result, 'exit_code': result.exit_code}
        if path == '/api/projects/project/presets':
            return self.presets  # Deliberately shared: planning must deep-copy this.
        if path == '/api/projects/project/schema':
            return {'fields': self.fields, 'code': body.get('code', {'kind': 'ref', 'ref': 'v1'}),
                    'integration': {'runtime': {'workers_parameter': 'workers'}}}
        if path == '/api/projects/project/parameters/validate':
            return validate_parameters(self.fields, body['parameters'], workers_parameter='workers')
        if path.startswith('/api/requests/'):
            return self.receipts.get(path.rsplit('/', 1)[-1])
        if path == '/api/connection/refresh':
            if self.connected:
                self.local_runs = copy.deepcopy(self.remote_runs)
            return {'connected': self.connected, 'error': None if self.connected else 'offline'}
        if path.startswith('/api/runs/'):
            identity = path.rsplit('/', 1)[-1]
            if identity not in self.local_runs:
                raise APIError(404, 'Not cached')
            return copy.deepcopy(self.local_runs[identity])
        if path == '/api/runs':
            identity = body['request_id']
            assert identity == body['run_id']
            assert identity not in self.remote_runs, 'A known accepted item must not be submitted twice'
            self.submitted.append(copy.deepcopy(body))
            result = {**copy.deepcopy(body), 'id': identity, 'status': 'queued'}
            self.remote_runs[identity] = result
            self.receipts[identity] = {'digest': 'digest', 'result': copy.deepcopy(result)}
            if len(self.submitted) == self.lose_reply_at:
                raise APIError(502, 'Connection dropped after remote acceptance')
            return result
        raise AssertionError((method, path, body))

    def get(self, path): return self.request('GET', path)
    def post(self, path, body=None): return self.request('POST', path, body)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    client = Workbench()
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'workspace'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'workspace' / 'config.local.json'))
    monkeypatch.setattr(cli, 'client_for', lambda *_: client)

    def write(name, value):
        path = tmp_path / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def invoke(*args):
        return dispatch(cli.parser().parse_args(['batch', *args]), client)

    def plan(*args):
        return invoke('plan', 'project', '--preset', 'Baseline', '--output', str(tmp_path / 'plan.json'), *args)
    return client, write, invoke, plan


def test_matrix_plan_is_cartesian_normalized_and_does_not_mutate_presets(batch):
    client, write, invoke, plan = batch
    before = copy.deepcopy(client.presets)
    matrix = write('matrix.json', {'lr': [.01, .02], 'widths': [[8, 16], [32, 64]]})
    result = plan('--matrix', matrix, '--set', 'seed=7', '--gpu-count', '2', '--ref', 'release', '--name', 'Sweep')
    assert len(result['items']) == 4
    assert len({item['request_id'] for item in result['items']}) == 4
    assert result['code'] == {'kind': 'ref', 'ref': 'release'} and result['mode'] == 'queue'
    assert result['items'][0]['display_name'] == 'Sweep · 001'
    combinations = [(row['parameters']['training']['lr'], row['parameters']['training']['widths']) for row in result['items']]
    assert combinations == [(.01, [8, 16]), (.01, [32, 64]), (.02, [8, 16]), (.02, [32, 64])]
    assert all(item['parameters']['training']['seed'] == 7 for item in result['items'])
    assert all(item['parameters']['training']['workers'] == item['parameters']['runtime']['gpu_count'] == 2 for item in result['items'])
    assert client.presets == before and client.submitted == []
    result['items'][0]['parameters']['training']['widths'][0] = 999
    assert result['items'][2]['parameters']['training']['widths'] == [8, 16]
    assert client.presets == before
    assert sum(path.endswith('/parameters/validate') for _, path, _ in client.calls) == 4


def test_explicit_cases_freeze_name_and_runtime_overrides(batch):
    client, write, invoke, plan = batch
    cases = write('cases.json', [{'name': 'base', 'set': {'seed': 1}},
                               {'name': 'wide', 'set': {'widths': [64, 64]}, 'gpu_count': 3}])
    result = plan('--cases', cases, '--gpu-count', '2', '--mode', 'start', '--working-tree')
    assert result['mode'] == 'start' and result['code'] == {'kind': 'working_tree', 'ref': None}
    assert [item['display_name'] for item in result['items']] == ['Baseline · base', 'Baseline · wide']
    assert [item['parameters']['runtime']['gpu_count'] for item in result['items']] == [2, 3]
    assert result['items'][1]['parameters']['training']['workers'] == 3
    source = write('parameters.json', client.presets[0])
    result = invoke('plan', 'project', '--parameters', source, '--output', 'unused.json')
    assert len(result['items']) == 1 and result['items'][0]['parameters'] == client.presets[0]['parameters']


def test_initial_parameter_export_roundtrip_and_plan_validation_warnings(batch):
    client, write, invoke, plan = batch
    exported = {**copy.deepcopy(client.presets[0]['parameters']), 'source': 'last_run', 'warnings': [], 'errors': []}
    exported['training']['unrecognized_override'] = 7
    filename = write('initial.json', exported)
    result = invoke('plan', 'project', '--parameters', filename, '--output', 'unused.json')
    assert result['items'][0]['parameters'] == client.presets[0]['parameters']
    warning = result['validation_warnings'][0]
    assert warning['request_id'] == result['items'][0]['request_id']
    assert warning['warnings'][0]['field'] == 'unrecognized_override'
    assert 'review warnings' in result['summary']
    assert client.submitted == []


def test_ambiguous_preset_name_refused_but_exact_id_works(batch):
    client, write, invoke, plan = batch
    client.presets.append({**copy.deepcopy(client.presets[0]), 'id': 'another'})
    with pytest.raises(ValueError, match='unique name'):
        plan()
    assert client.submitted == []
    result = invoke('plan', 'project', '--preset', 'preset', '--output', 'unused.json')
    assert len(result['items']) == 1


def test_invalid_case_validates_all_and_writes_no_plan_or_submission(batch, tmp_path, capsys):
    client, write, invoke, plan = batch
    matrix = write('invalid-matrix.json', {'lr': [.1, -1, .3]})
    destination = tmp_path / 'invalid-plan.json'
    code = cli.main(['batch', 'plan', 'project', '--preset', 'Baseline', '--matrix', matrix, '--output', str(destination)])
    assert code == 4 and 'validation_errors' in capsys.readouterr().err
    assert not destination.exists() and client.submitted == []
    assert sum(path.endswith('/parameters/validate') for _, path, _ in client.calls) == 3


@pytest.mark.parametrize('kind,value', [
    ('matrix', {}), ('matrix', {'lr': []}), ('matrix', {'lr': [.1, .1]}),
    ('matrix', {'lr': list(range(1001))}), ('cases', []), ('cases', [{}]),
    ('cases', [{'set': {}, 'gpu_count': True}]), ('cases', [{'set': {}, 'unexpected': 1}]),
])
def test_invalid_or_excessive_expansion_rejected_before_validation(batch, kind, value):
    client, write, invoke, plan = batch
    with pytest.raises(ValueError):
        plan('--' + kind, write('input.json', value))
    assert client.submitted == []
    assert not any(path.endswith('/parameters/validate') for _, path, _ in client.calls)


def test_submit_prevalidates_every_saved_item_before_any_new_submission(batch):
    client, write, invoke, plan = batch
    saved = plan('--matrix', write('matrix.json', {'seed': [0, 1, 2]}))
    saved['items'][1]['parameters']['training']['lr'] = -1
    client.calls.clear()
    result = invoke('submit', '--file', write('plan.json', saved))
    assert result.exit_code == 4 and result['counts']['not_attempted'] == 3
    assert result['validation_errors'][0]['index'] == 2
    assert client.submitted == []
    assert sum(path.endswith('/parameters/validate') for _, path, _ in client.calls) == 3


def test_partial_failure_reports_unknown_and_retry_recovers_fixed_ids(batch):
    client, write, invoke, plan = batch
    saved = plan('--matrix', write('matrix.json', {'seed': [0, 1, 2]}))
    path = write('plan.json', saved)
    client.lose_reply_at = 2
    first = invoke('submit', '--file', path)
    assert first.exit_code != 0
    assert [item['state'] for item in first['items']] == ['submitted', 'unknown', 'not_attempted']
    assert len(client.submitted) == 2
    # The old preset changes after planning; retry still uses the reviewed plan.
    client.presets[0]['parameters']['training']['lr'] = .9
    client.calls.clear()
    retried = invoke('submit', '--file', path)
    assert retried.exit_code == 0 and retried['counts']['submitted'] == 3
    assert [item['recovered'] for item in retried['items']] == [True, True, False]
    assert retried['items'][0]['receipt_status'] == 'queued' and 'run_status' not in retried['items'][0]
    assert len(client.submitted) == 3
    assert [item['request_id'] for item in client.submitted] == [item['request_id'] for item in saved['items']]
    assert all(item['parameters']['training']['lr'] == .1 for item in client.submitted)
    assert not any(path.endswith('/presets') for _, path, _ in client.calls)
    first_submission = next(i for i, (_, path, _) in enumerate(client.calls) if path == '/api/runs')
    assert sum(path.endswith('/parameters/validate') for _, path, _ in client.calls[:first_submission]) == 3


def test_expired_request_receipts_reconcile_remote_run_inventory_without_resubmit(batch):
    client, write, invoke, plan = batch
    path = write('plan.json', plan())
    assert invoke('submit', '--file', path).exit_code == 0
    client.receipts.clear()
    client.local_runs.clear()
    before = len(client.submitted)
    result = invoke('submit', '--file', path)
    assert result.exit_code == 0 and result['items'][0]['recovered'] is True
    assert len(client.submitted) == before


def test_modified_plan_cannot_claim_existing_request_with_other_inputs(batch):
    client, write, invoke, plan = batch
    saved = plan()
    assert invoke('submit', '--file', write('plan.json', saved)).exit_code == 0
    saved['items'][0]['parameters']['training']['lr'] = .9
    result = invoke('submit', '--file', write('modified.json', saved))
    assert result.exit_code != 0 and result['items'][0]['state'] == 'unknown'
    assert 'different saved inputs' in result['items'][0]['error']
    assert len(client.submitted) == 1


def test_schema_drift_does_not_silently_change_a_saved_plan(batch):
    client, write, invoke, plan = batch
    path = write('plan.json', plan())
    client.fields.append({'key': 'new_field', 'kind': 'integer', 'default': 5, 'has_default': True})
    result = invoke('submit', '--file', path)
    assert result.exit_code != 0 and result['counts']['not_attempted'] == 1
    assert 'change saved parameters' in result['validation_errors'][0]['error']
    assert client.submitted == []


def test_submit_refreshes_cached_schema_before_all_validation(batch, monkeypatch):
    client, write, invoke, plan = batch
    path = write('plan.json', plan())
    original = client.request
    refreshed = False

    def request(method, path, body=None):
        nonlocal refreshed
        if path.endswith('/schema') and body.get('refresh') is True:
            refreshed = True
            client.fields.append({'key': 'new_default', 'kind': 'integer', 'default': 9, 'has_default': True})
        if path.endswith('/parameters/validate'):
            assert refreshed, 'Parameter validation alone can use an obsolete cached schema'
        return original(method, path, body)
    monkeypatch.setattr(client, 'request', request)
    result = invoke('submit', '--file', path)
    assert result.exit_code != 0 and result['counts']['not_attempted'] == 1
    assert client.submitted == []


def test_server_response_drift_is_not_reported_as_matching_saved_plan(batch, monkeypatch):
    client, write, invoke, plan = batch
    path = write('plan.json', plan())
    original = client.request

    def request(method, path, body=None):
        result = original(method, path, body)
        if path == '/api/runs':
            result['parameters']['training']['lr'] = .9
        return result
    monkeypatch.setattr(client, 'request', request)
    result = invoke('submit', '--file', path)
    assert result.exit_code != 0 and result['counts']['unknown'] == 1
    assert len(client.submitted) == 1


def test_status_reports_absence_as_uncertain_and_never_submits(batch):
    client, write, invoke, plan = batch
    saved = plan('--matrix', write('matrix.json', {'seed': [0, 1]}))
    path = write('plan.json', saved)
    result = invoke('status', '--file', path)
    assert result.exit_code != 0 and result['counts']['not_observed'] == 2
    assert 'does not prove' in result['summary'] and client.submitted == []
    client.connected = False
    result = invoke('submit', '--file', path)
    assert result.exit_code != 0
    assert [item['state'] for item in result['items']] == ['unknown', 'not_attempted']
    assert client.submitted == []


def test_status_refreshes_once_and_reports_current_state_not_submission_receipt(batch):
    client, write, invoke, plan = batch
    saved = plan('--matrix', write('matrix.json', {'seed': [0, 1]}))
    filename = write('plan.json', saved)
    assert invoke('submit', '--file', filename).exit_code == 0
    for item, status in zip(saved['items'], ('completed', 'failed')):
        run = client.remote_runs[item['request_id']]
        run.update(status=status, display_name='Renamed after submission')
        run['parameters']['training']['seed'] = 99
        assert client.receipts[item['request_id']]['result']['status'] == 'queued'
    client.calls.clear()
    result = invoke('status', '--file', filename)
    assert result.exit_code == 0 and result['counts']['submitted'] == 2
    assert [row['run_status'] for row in result['items']] == ['completed', 'failed']
    assert all(row['receipt_status'] == 'queued' for row in result['items'])
    assert sum(path == '/api/connection/refresh' for _, path, _ in client.calls) == 1
    assert len(client.submitted) == 2


def test_status_refresh_failure_preserves_receipt_but_reports_current_state_unknown(batch):
    client, write, invoke, plan = batch
    filename = write('plan.json', plan('--matrix', write('matrix.json', {'seed': [0, 1]})))
    assert invoke('submit', '--file', filename).exit_code == 0
    client.connected = False
    client.calls.clear()
    result = invoke('status', '--file', filename)
    assert result.exit_code != 0 and result['counts']['unknown'] == 2
    assert all(row['submission_confirmed'] and row['receipt_status'] == 'queued' for row in result['items'])
    assert all('run_status' not in row for row in result['items'])
    assert sum(path == '/api/connection/refresh' for _, path, _ in client.calls) == 1


@pytest.mark.parametrize('corrupt', [
    lambda p: p.update(version=True), lambda p: p.update(mode=['queue']),
    lambda p: p.update(code={'kind': 'shell', 'ref': 'anything'}),
    lambda p: p['items'].append(copy.deepcopy(p['items'][0])),
    lambda p: p['items'][0].update(request_id='../bad'),
    lambda p: p['items'][0].update(parameters=1),
    lambda p: p['items'][0]['parameters']['runtime'].update(gpu_count=True),
    lambda p: p['items'][0].update(display_name=''),
])
def test_plan_schema_rejects_invalid_and_duplicate_ids_without_network(batch, corrupt):
    client, write, invoke, plan = batch
    saved = plan()
    corrupt(saved)
    client.calls.clear()
    with pytest.raises(ValueError):
        invoke('submit', '--file', write('bad-plan.json', saved))
    assert client.calls == []


def test_main_saves_plan_summary_and_propagates_partial_exit_status(batch, tmp_path, capsys):
    client, write, invoke, plan = batch
    matrix = write('matrix.json', {'seed': [0, 1]})
    target = tmp_path / 'plan.json'
    assert cli.main(['batch', 'plan', 'project', '--preset', 'Baseline', '--matrix', matrix, '--output', str(target)]) == 0
    assert json.loads(target.read_text())['kind'] == 'run-batch'
    assert json.loads(capsys.readouterr().out)['output'] == str(target)
    client.lose_reply_at = 1
    assert cli.main(['batch', 'submit', '--file', str(target), '--json']) != 0
    result = json.loads(capsys.readouterr().out)
    assert result['counts']['unknown'] == 1 and result['counts']['not_attempted'] == 1
    receipt = tmp_path / 'receipt.json'
    assert cli.main(['batch', 'submit', '--file', str(target), '--output', str(receipt)]) == 0
    assert json.loads(receipt.read_text())['counts']['submitted'] == 2
    status = tmp_path / 'status.json'
    assert cli.main(['batch', 'status', '--file', str(target), '--output', str(status)]) == 0
    assert json.loads(status.read_text())['counts']['submitted'] == 2
