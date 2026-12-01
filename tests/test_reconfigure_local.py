import copy
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.client import APIError
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db.sqlite')
    store.put('projects', 'project', {'id': 'project', 'ssh_alias': 'gpu', 'remote_path': '/code',
        'config': {'python': '/python', 'integration': {'reconfigure': {
            'validator': ['{python}', 'check.py'], 'restart': True}}}})
    store.put('runs', 'source', {'id': 'source', 'project_id': 'project', 'ssh_alias': 'gpu',
        'remote_path': '/runs/source', 'gpu_count': 1, 'gpu_ids': [4], 'status': 'running',
        'project': {'path': '/code'}, 'parameters': {'training': {'batch_size': 1}}})
    calls = []
    phase = {'value': 'stopping'}
    def remote(alias, operation, payload, request_id=None):
        calls.append((alias, operation, copy.deepcopy(payload), request_id))
        if operation == 'reconfigure_preview':
            return {'supported': True, 'run_id': payload['run_id'], 'target_gpu_ids': payload['gpu_ids']}
        if operation == 'read_schema':
            return {'integration': {'reconfigure': {'restart': True, 'validator': ['check.py']}}}
        return {'operation_id': request_id if operation == 'run_reconfigure' else payload['operation_id'],
                'run_id': 'source', 'phase': 'ready' if operation == 'reconfigure_wait' else phase['value']}
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    app = FastAPI()
    app.include_router(RunService(store).create_router())
    client = TestClient(app)
    class Adapter:
        timeout = 180
        def request(self, method, path, body=None):
            response = client.request(method, path, json=body)
            if response.status_code >= 400:
                raise APIError(response.status_code, response.json()['detail'])
            return response.json()
        def post(self, path, body=None): return self.request('POST', path, body)
        def get(self, path): return self.request('GET', path)
    adapter = Adapter()
    monkeypatch.setattr(cli, 'client_for', lambda *_: adapter)
    return store, client, calls, phase, adapter


def test_preview_does_not_create_operation_or_change_run(setup):
    store, client, calls, _, _ = setup
    old = store.get('runs', 'source')
    response = client.post('/api/runs/source/reconfigure', json={'gpu_ids': [3], 'dry_run': True})
    assert response.status_code == 200 and response.json()['supported']
    assert not store.list('reconfigurations') and store.get('runs', 'source') == old
    assert calls[-1][1] == 'reconfigure_preview'
    assert calls[-1][2]['recovery_project']['path'] == '/code'
    assert calls[-1][2]['recovery']['restart'] is True


@pytest.mark.parametrize('body', [
    {'gpu_ids': [3]}, {'gpu_ids': [3], 'confirmed': True, 'recovery': {'validator': ['evil']}},
    {'gpu_ids': [3, 3], 'confirmed': True}, {'gpu_ids': [True], 'confirmed': True},
    {'gpu_ids': [-1], 'confirmed': True}, {'gpu_ids': [3], 'confirmed': True, 'refresh_code': 1},
])
def test_invalid_or_unconfirmed_requests_never_reach_cloud(setup, body):
    _, client, calls, _, _ = setup
    assert client.post('/api/runs/source/reconfigure', json=body).status_code in {409, 422}
    assert not calls


def test_retry_reuses_frozen_project_contract_and_conflicts_on_new_placement(setup):
    store, client, calls, _, _ = setup
    body = {'gpu_ids': [3], 'confirmed': True, 'request_id': 'same', 'refresh_code': True}
    assert client.post('/api/runs/source/reconfigure', json=body).status_code == 200
    original = calls[-1]
    project = store.get('projects', 'project')
    project['config']['integration']['reconfigure']['validator'] = ['changed.py']
    store.put('projects', 'project', project)
    assert client.post('/api/runs/source/reconfigure', json=body).status_code == 200
    assert calls[-1] == original
    for changed in ({'gpu_ids': [2]}, {'refresh_code': False}):
        assert client.post('/api/runs/source/reconfigure', json={**body, **changed}).status_code == 409
    assert len(calls) == 2
    assert store.get('runs', 'source')['gpu_ids'] == [4]


def test_status_and_wait_bind_to_saved_cloud_operation(setup):
    store, client, calls, _, _ = setup
    client.post('/api/runs/source/reconfigure', json={'gpu_ids': [3], 'confirmed': True, 'request_id': 'move'})
    assert client.get('/api/reconfigurations/move').json()['phase'] == 'stopping'
    assert client.post('/api/reconfigurations/move/wait', json={'timeout_s': 17}).json()['phase'] == 'ready'
    assert calls[-1][1:3] == ('reconfigure_wait', {'operation_id': 'move', 'timeout_s': 17})
    assert store.get('reconfigurations', 'move')['operation']['phase'] == 'ready'
    assert client.get('/api/reconfigurations/missing').status_code == 404


def test_cli_preview_no_confirmation_and_default_wait_is_one_cloud_wait(setup, capsys):
    _, _, calls, _, adapter = setup
    assert cli.main(['run', 'reconfigure', 'source', '--gpu-ids', '3', '--dry-run', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['supported']
    assert cli.main(['run', 'reconfigure', 'source', '--gpu-ids', '3', '--yes', '--refresh-code',
                     '--request-id', 'move', '--wait-timeout', '300', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['phase'] == 'ready'
    assert [c[1] for c in calls] == ['reconfigure_preview', 'run_reconfigure', 'reconfigure_wait']
    assert calls[1][2]['refresh_code'] is True and adapter.timeout == 180


def test_cli_background_status_failed_exit_and_wait_resume(setup, capsys):
    _, _, calls, phase, _ = setup
    assert cli.main(['run', 'reconfigure', 'source', '--gpu-ids', '3', '--yes', '--background',
                     '--request-id', 'move', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['phase'] == 'stopping'
    assert len(calls) == 1
    phase['value'] = 'failed'
    assert cli.main(['run', 'reconfigure-status', 'move', '--json']) == 6
    assert json.loads(capsys.readouterr().out)['phase'] == 'failed'
    assert cli.main(['run', 'reconfigure-wait', 'move', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['phase'] == 'ready'


def test_cli_wait_timeout_and_interrupt_leave_operation_running(monkeypatch):
    from ai_exp_app.cli_reconfigure import wait_for
    class TimedOut:
        timeout = 180
        def post(self, path, body):
            return {'operation_id': 'move', 'phase': 'starting', 'wait_timed_out': True}
    client = TimedOut()
    result = wait_for(client, 'move', 600)
    assert result.exit_code == 3 and client.timeout == 180
    def interrupt(*_): raise KeyboardInterrupt()
    monkeypatch.setattr(client, 'post', interrupt)
    result = wait_for(client, 'move', 600)
    assert result.exit_code == 130 and client.timeout == 180


def test_remote_wait_uses_one_long_cloud_request(monkeypatch):
    from ai_exp_app.projects.api import remote
    calls = []
    def call(alias, request, timeout_s):
        calls.append((alias, request, timeout_s))
        return {'phase': 'ready'}
    monkeypatch.setattr('ai_exp_app.transport.ssh.call_remote', call)
    assert remote('gpu', 'reconfigure_wait', {'operation_id': 'move', 'timeout_s': 300}) == {'phase': 'ready'}
    assert len(calls) == 1 and calls[0][2] == 315
    assert calls[0][1]['payload']['operation_id'] == 'move'
