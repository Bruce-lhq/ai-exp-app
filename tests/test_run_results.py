import hashlib
import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService
from ai_exp_remote.run_results import read_results
from ai_exp_remote import run_results
from ai_exp_remote.rpc import handle
from ai_exp_remote.state import AgentError


@pytest.fixture
def result_files(tmp_path):
    tasks = {'flat': {'acc': .8}, 'math0': {'gsm8k': {'acc': .7}},
             'copa': {'copa/validation': {'acc': .9, 'n': 100}},
             'lb_x': {'score': 83, 'n_fit': 200}}
    (tmp_path / 'results.json').write_text(json.dumps({'tasks': tasks, 'version': 2}))
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps({'step': i}) + '\n' for i in range(120)))
    (tmp_path / 'run.json').write_text('{"status": "completed"}')
    return tmp_path, tasks


def test_results_preserve_project_shapes_and_verifiable_tail(result_files):
    root, tasks = result_files
    result = read_results({'path': str(root)})['files']
    full = result['results.json']
    assert full['data'] == {'tasks': tasks, 'version': 2}
    raw = (root / 'results.json').read_bytes()
    assert full['sha256'] == hashlib.sha256(raw).hexdigest()
    assert full['size_bytes'] == full['returned_bytes'] == len(raw)
    assert not full['truncated'] and not full['changed_during_read']
    tail = result['metrics.jsonl']
    source = (root / 'metrics.jsonl').read_bytes()
    assert [r['step'] for r in tail['data']] == list(range(70, 120))
    assert tail['size_bytes'] == len(source) and tail['truncated']
    assert tail['sha256'] == hashlib.sha256(source[tail['offset_bytes']:]).hexdigest()
    assert tail['sha256_scope'] == 'returned_bytes'


def test_running_learning_order_and_matrices(tmp_path):
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps({'tasks':['b','a'],'parameters':{'other':1}}))
    matrix = {'1':{'b':{'primary':0}}}
    (tmp_path / 'learning-matrix.json').write_text(json.dumps(matrix))
    read = lambda: read_results({'path':str(tmp_path)})
    assert read()['learning'] == {'order':['b','a'],'matrix':matrix}
    (tmp_path / 'progress.json').write_text(json.dumps({'order':['a'],'eval':{'1':{'a':{'correct':1,'n':2}}},'train':{}}))
    assert read()['learning'] == {'order':['a'],'eval':{'1':{'a':{'correct':1,'n':2}}}}
    (tmp_path / 'results.json').write_text('{"complete":true}')
    assert 'learning' not in read()


def test_task_selection_and_raw_are_explicit(result_files):
    root, tasks = result_files
    for name, value in tasks.items():
        result = read_results({'path': str(root), 'task': name})['files']
        assert list(result) == ['results.json']
        assert result['results.json']['data'] == {'tasks': {name: value}}
    result = read_results({'path': str(root), 'raw': True})['files']
    for name, entry in result.items():
        assert 'data' not in entry
        assert entry['text'] == (root / name).read_text()[entry['offset_bytes']:]
    missing = read_results({'path': str(root), 'task': 'absent'})['files']['results.json']
    assert missing['status'] == 'missing' and missing['reason'] == 'task_missing'
    with pytest.raises(AgentError, match='cannot be combined'):
        read_results({'path': str(root), 'task': 'flat', 'raw': True})


def test_unready_malformed_oversized_and_special_files(tmp_path, monkeypatch):
    assert all(f['status'] == 'missing' for f in read_results({'path': str(tmp_path)})['files'].values())
    (tmp_path / 'results.json').symlink_to('/dev/zero')
    os.mkfifo(tmp_path / 'run.json')
    (tmp_path / 'metrics.jsonl').write_text('{"step": 1}\nbroken\n{"step":')
    result = read_results({'path': str(tmp_path)})['files']
    assert result['results.json']['status'] == result['run.json']['status'] == 'error'
    assert result['metrics.jsonl']['data'] == [{'step': 1}]
    assert result['metrics.jsonl']['invalid_lines'] == [2, 3]
    (tmp_path / 'results.json').unlink()
    (tmp_path / 'results.json').write_text('broken')
    assert read_results({'path': str(tmp_path)})['files']['results.json']['status'] == 'error'
    monkeypatch.setattr(run_results, 'MAX_JSON_BYTES', 2)
    assert 'exceeds' in read_results({'path': str(tmp_path)})['files']['results.json']['error']


def test_rpc_does_not_start_scheduler_or_write_state(result_files, monkeypatch):
    root, _ = result_files
    monkeypatch.setattr('ai_exp_remote.rpc.ensure_daemon', lambda *_: pytest.fail('Started scheduler'))
    state = root / 'state'
    response = handle({'version': 1, 'operation': 'run_results', 'payload': {'path': str(root)}}, state)
    assert response['files']['run.json']['data']['status'] == 'completed'
    assert not state.exists()


@pytest.mark.parametrize('content', [b'{"score": NaN}', b'{"score": Infinity}', b'{"score": 1e999}', b'{"name":"\xff"}'])
def test_invalid_values_are_not_silently_rewritten(tmp_path, content):
    (tmp_path / 'results.json').write_bytes(content)
    result = read_results({'path': str(tmp_path)})['files']['results.json']
    assert result['status'] == 'error' and 'data' not in result
    raw = read_results({'path': str(tmp_path), 'raw': True})['files']['results.json']
    assert raw['sha256'] == hashlib.sha256(content).hexdigest()
    assert raw['text'] == content.decode('utf-8', errors='replace')


def test_unknown_task_does_not_echo_whole_results(result_files):
    root, _ = result_files
    result = read_results({'path': str(root), 'task': 'typo'})['files']['results.json']
    assert 'data' not in result
    assert result['available_tasks'] == ['flat', 'math0', 'copa', 'lb_x']


def test_cli_api_routes_results_and_stable_run_identity(result_files, monkeypatch):
    root, _ = result_files
    store = Store(root / 'local.sqlite')
    store.put('runs', 'r', {'id': 'r', 'status': 'completed', 'remote_path': str(root), 'ssh_alias': 'test-host'})
    app = FastAPI(); app.include_router(RunService(store).create_router())
    browser = TestClient(app)
    calls = []
    def remote(alias, op, payload):
        calls.append((alias, op, payload))
        return read_results(payload)
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    class Client:
        def request(self, method, path, body=None):
            assert method == 'GET'
            return self.get(path)
        def get(self, path):
            response = browser.get(path)
            assert response.is_success, response.text
            return response.json()
    monkeypatch.setattr(cli, 'client_for', lambda *_: Client())
    result = cli.dispatch(cli.parser().parse_args(['run', 'results', 'r', '--task', 'copa', '--json']))
    assert result['run_id'] == 'r'
    assert result['files']['results.json']['data']['tasks']['copa']['copa/validation']['n'] == 100
    assert len(calls) == 1 and calls[0][:2] == ('test-host', 'run_results')
    rows = cli.dispatch(cli.parser().parse_args(['run', 'list', '--compact']))
    assert rows[0]['run_id'] == rows[0]['id'] == 'r'
    shown = cli.dispatch(cli.parser().parse_args(['run', 'show', 'r', '--compact']))
    assert shown['run_id'] == 'r' and shown['training']['eta_seconds'] is None
    assert browser.get('/api/runs/missing/results').status_code == 404
    assert browser.get('/api/runs/r/results?task=x&raw=true').status_code == 422
