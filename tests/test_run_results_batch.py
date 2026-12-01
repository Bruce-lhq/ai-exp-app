import json
import subprocess
import sys

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.client import APIError
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService
from ai_exp_remote.rpc import handle
from ai_exp_remote import run_results_batch


@pytest.fixture
def batch_client(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path / 'local.sqlite')
    for i in range(12):
        root = tmp_path / str(i); root.mkdir()
        (root / 'results.json').write_text(json.dumps({'tasks': {'math': {'acc': i / 12, 'n_fit': i}}}))
        store.put('runs', str(i), {'id': str(i), 'remote_path': str(root), 'ssh_alias': 'one' if i < 10 else 'two'})
    store.put('runs', 'queued', {'id': 'queued', 'ssh_alias': 'one'})
    app = FastAPI(); app.include_router(RunService(store).create_router())
    browser = TestClient(app)
    calls = []
    def remote(alias, op, body):
        calls.append((alias, op, body))
        return handle({'version': 1, 'operation': op, 'payload': body})
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    class Client:
        def request(self, method, path, body=None):
            response = browser.request(method, path, json=body)
            if response.is_error: raise APIError(response.status_code, response.json()['detail'])
            return response.json()
        def get(self, path): return self.request('GET', path)
        def post(self, path, body=None): return self.request('POST', path, body)
    monkeypatch.setattr(cli, 'client_for', lambda *_: Client())
    def invoke(*args):
        code = cli.main(['run', 'results', *args, '--json'])
        capture = capsys.readouterr()
        return code, json.loads(capture.out) if capture.out else None, capture.err
    return invoke, calls, browser


def test_twelve_runs_grouped_once_per_host_preserve_order_and_single_shape(batch_client):
    invoke, calls, _ = batch_client
    ids = [str(i) for i in reversed(range(12))]
    code, result, error = invoke(*ids, '2', '--task', 'math')
    assert code == 0 and not error and result['complete'] and result['error_count'] == 0
    assert [item['run_id'] for item in result['items']] == ids
    assert [call[:2] for call in calls] == [('two', 'run_results_batch'), ('one', 'run_results_batch')]
    assert result['items'][0]['files']['results.json']['data']['tasks']['math']['n_fit'] == 11
    calls.clear()
    code, single, _ = invoke('0', '--task', 'math')
    assert code == 0 and single['run_id'] == '0' and 'items' not in single
    assert len(calls) == 1 and calls[0][1] == 'run_results'


def test_missing_data_are_normal_but_unknown_ids_are_input_errors(batch_client):
    invoke, calls, _ = batch_client
    code, missing, error = invoke('0', '--task', 'absent')
    assert code == 0 and error == ''
    assert missing['files']['results.json']['reason'] == 'task_missing'
    assert invoke('queued', '--task', 'math')[1]['files']['results.json']['status'] == 'missing'
    assert invoke('absent')[0] == 2
    code, result, _ = invoke('0', 'absent', 'queued')
    assert code == 2 and not result['complete'] and result['error_count'] == 1
    assert result['items'][0]['files']['results.json']['status'] == 'ok'
    assert result['items'][1]['error']['code'] == 'RUN_NOT_FOUND'
    assert result['items'][2]['files']['results.json']['reason'] == 'run_directory_unavailable'


def test_host_failure_keeps_other_results_and_exit_is_nonzero(batch_client, monkeypatch):
    invoke, _, _ = batch_client
    def remote(alias, op, body):
        if alias == 'two': raise HTTPException(502, 'connection unavailable')
        return handle({'version': 1, 'operation': op, 'payload': body})
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    code, result, _ = invoke('0', '11')
    assert code == 3 and not result['complete']
    assert result['items'][0]['files']['results.json']['status'] == 'ok'
    assert result['items'][1]['error']['code'] == 'API_502'
    assert invoke('11')[0] == 3


def test_api_validates_batch_before_remote_and_checks_response_ids(batch_client, monkeypatch):
    _, calls, browser = batch_client
    for body in ({}, {'run_ids': []}, {'run_ids': ['0'] * 101}, {'run_ids': ['0'], 'task': 'x', 'raw': True}):
        assert browser.post('/api/runs/results', json=body).status_code == 422
    assert not calls
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *args: {'items': [{'run_id': 'different'}]})
    result = browser.post('/api/runs/results', json={'run_ids': ['0', '1']}).json()
    assert result['error_count'] == 2 and all(item['error']['code'] == 'API_502' for item in result['items'])


def test_batch_response_budget_is_explicit_and_read_loop_stops(tmp_path, monkeypatch):
    calls = []
    def read(payload):
        calls.append(payload['path'])
        return {'files': {'results.json': {'data': 'x' * 900}}}
    monkeypatch.setattr(run_results_batch, 'read_results', read)
    monkeypatch.setattr(run_results_batch, 'MAX_RESPONSE_BYTES', 1600)
    result = run_results_batch.read_batch({'runs': [{'run_id': str(i), 'path': '/' + str(i)} for i in range(4)]})
    assert len(calls) == 2 and len(result['items']) == 4
    assert 'files' in result['items'][0]
    assert all(item['error']['code'] == 'RESULT_BATCH_LIMIT' for item in result['items'][1:])
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 1600


@pytest.mark.parametrize('status,expected', [(404, 2), (422, 2), (502, 3)])
def test_actual_module_process_propagates_error_exit(status, expected):
    code = f'''from ai_exp_app import cli
from ai_exp_app.client import APIError
def fail(*args): raise APIError({status}, 'controlled failure')
cli.dispatch = fail
raise SystemExit(cli.main(['run', 'results', 'r']))
'''
    result = subprocess.run([sys.executable, '-c', code], text=True, capture_output=True)
    assert result.returncode == expected and ('API ' + str(status)) in result.stderr
    assert not result.stdout
