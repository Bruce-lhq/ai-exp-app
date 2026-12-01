from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_exp_app.cli_batch_runs import dispatch
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService


def test_batch_submits_in_order_in_one_scope_and_keeps_partial_receipts(tmp_path, monkeypatch):
    from ai_exp_app.runs import service
    from ai_exp_app.transport import ssh
    store = Store(tmp_path / 'db')
    store.put('projects', 'p', {'id': 'p', 'name': 'p', 'ssh_alias': 'gpu', 'remote_path': '/p'})
    calls, remote_runs = [], {}
    active = False
    fail = True

    @contextmanager
    def stream(alias):
        nonlocal active
        assert alias == 'gpu' and not active
        calls.append('open')
        active = True
        try:
            yield
        finally:
            active = False
            calls.append('close')

    def remote(alias, operation, payload, request_id=None):
        assert alias == 'gpu' and active
        if operation == 'request_status':
            found = remote_runs.get(payload['request_id'])
            return {'result': found} if found else None
        if operation == 'status':
            return {'runs': remote_runs}
        assert operation == 'submit' and request_id == payload['run_id']
        calls.append(request_id)
        run = remote_runs[request_id] = {**payload, 'id': request_id, 'status': 'queued'}
        if fail and request_id == 'exp2':
            raise HTTPException(502, 'reply lost after acceptance')
        return run

    monkeypatch.setattr(ssh, 'rpc_stream', stream)
    monkeypatch.setattr(service, 'schema_for', lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, 'validate_schema', lambda _schema, value, **_kwargs:
                        {'errors': [], 'warnings': [], 'parameters': value})
    monkeypatch.setattr(service, 'remote', remote)
    app = FastAPI()
    app.include_router(RunService(store).create_router())
    plan = {'kind': 'run-batch', 'version': 1, 'batch_id': 'batch', 'project_id': 'p',
            'mode': 'queue', 'code': {'kind': 'working_tree', 'ref': None},
            'items': [{'request_id': ident, 'display_name': ident,
                       'parameters': {'training': {}, 'runtime': {'gpu_count': 1}}}
                      for ident in ('exp1', 'exp2', 'exp3')]}
    with TestClient(app) as client:
        first = client.post('/api/runs/batch', json=plan)
        assert first.status_code == 200
        assert [row['state'] for row in first.json()['items']] == ['submitted', 'unknown', 'not_attempted']
        assert calls == ['open', 'exp1', 'exp2', 'close']
        fail = False
        retried = client.post('/api/runs/batch', json=plan).json()
    assert retried['exit_code'] == 0
    assert [row['recovered'] for row in retried['items']] == [True, True, False]
    assert calls == ['open', 'exp1', 'exp2', 'close', 'open', 'exp3', 'close']

    import json
    path = tmp_path / 'plan.json'
    path.write_text(json.dumps(plan))

    def post(path, payload):
        assert path == '/api/runs/batch' and payload['items'] == plan['items']
        return {'exit_code': 4, 'counts': {'unknown': 1}}

    result = dispatch(SimpleNamespace(action='submit', file=str(path)), SimpleNamespace(post=post))
    assert result.exit_code == 4 and result['counts'] == {'unknown': 1}
