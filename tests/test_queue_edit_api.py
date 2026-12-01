"""Local API must edit the frozen task, independent of current project schema."""
import copy
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from ai_exp_app.app import create_app
from ai_exp_remote.state import AgentError
from test_queue_edit import queue, request


def test_queue_api_uses_pinned_schema_and_preserves_identity(queue, tmp_path, monkeypatch):
    root, source = queue
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path/'config.local.json'))
    app = create_app(tmp_path/'workspace')
    app.state.store.put('projects', 'local-project', dict(id='local-project', name='local name', remote_path=str(source), ssh_alias='gpu'))
    def remote(alias, operation, payload):
        try:
            return request(root, operation, **payload)
        except AgentError as exc:
            raise HTTPException(409, str(exc))
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    app.state.runs.refresh()
    client = TestClient(app, base_url='http://127.0.0.1')
    client.get('/'); client.headers['Origin'] = 'http://127.0.0.1'
    begin = client.post('/api/queue/b/edit', json={'owner':'mac'})
    assert begin.status_code == 200, begin.text
    run = begin.json()
    assert run['project_id'] == 'local-project' and run['project_name'] == 'local name'
    before = copy.deepcopy(run)
    # Current working source no longer even parses. Only the frozen schema may be read.
    (source/'train.py').write_text('not Python!')
    edit = {'owner':'mac', 'token':run['edit']['token'], 'revision':0}
    draft = dict(display_name='new queued name', parameters={'training':{'lr':'bad'}, 'runtime':{'gpu_count':2}})
    assert client.post('/api/queue/b/edit/save', json={**edit,'draft':draft}).status_code == 422
    assert client.post('/api/queue/b/edit', json={'owner':'phone'}).status_code == 409
    draft['parameters']['training']['lr'] = .9
    patched = client.patch('/api/queue/b/edit', json={**edit, 'draft':draft})
    assert patched.json()['revision'] == 1
    assert client.post('/api/queue/b/edit/save', json={**edit,'draft':draft}).status_code == 409
    observed = []
    monkeypatch.setattr('ai_exp_app.analysis.matrix_trials.observe_run',
                        lambda store, run: observed.append((run['id'], run['parameters'])))
    saved = client.post('/api/queue/b/edit/save', json={**edit,'revision':1,'draft':draft})
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert ('b', row['parameters']) in observed
    assert row['parameters']['training']['lr'] == .9
    assert row['snapshot'] == before['snapshot'] and row['remote_path'] == before['remote_path']
    queued = client.get('/api/queue').json()['runs']
    assert [r['id'] for r in queued] == ['a','b','c']
    assert queued[1]['display_name'] == 'new queued name' and queued[1]['gpu_count'] == 2

    app.state.runs.refresh()
    assert 'edit' not in client.get('/api/queue').json()['runs'][1]
