from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.db import Store
from ai_exp_app.history.api import create_router
from ai_exp_app.history.importer import import_history
from ai_exp_remote import deletion
from ai_exp_remote.state import AgentError


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db.sqlite')
    cache = tmp_path / 'cache'
    root = tmp_path / 'runs'
    source = root / 'experiment'
    source.mkdir(parents=True)
    (source / 'args.json').write_text('{"lr":0.001}')
    (source / 'metrics.jsonl').write_text('{"tokens_seen":100,"perplexity":42}\n')
    record = import_history(store, {'kind': 'local', 'path': str(source)}, cache)
    monkeypatch.setattr(deletion, 'settings', lambda: {'remote_runs_root': str(root)})
    monkeypatch.setattr(deletion, 'live_run_paths', lambda: [])
    state = {'runs': {}}
    def rpc(alias, operation, payload):
        return {'delete_preview': deletion.preview, 'delete_confirm': deletion.confirm}[operation](payload, state)
    monkeypatch.setattr('ai_exp_app.history.api.rpc', rpc)
    monkeypatch.setattr('ai_exp_app.history.api.sync_history', lambda record, *a, **kw: dict(record, sync_status='synced'))
    app = FastAPI()
    app.include_router(create_router(store, cache))
    return store, source, record, TestClient(app)


def test_local_import_has_no_cloud_deletion(workspace):
    store, source, record, client = workspace
    url = f"/api/history/{record['id']}"
    assert client.post(url + '/delete-preview', json={'scope': 'remote'}).status_code == 422
    preview = client.post(url + '/delete-preview', json={'scope': 'local'}).json()
    assert client.post(url + '/delete-confirm', json=preview).status_code == 200
    assert source.exists()
    assert not Path(record['cache_dir']).exists()


def test_cloud_deletion_keeps_cache_and_history(workspace):
    store, source, record, client = workspace
    record['source']['kind'] = 'remote'
    store.put('history', record['id'], record)
    url = f"/api/history/{record['id']}"
    preview = client.post(url + '/delete-preview', json={'scope': 'remote'})
    assert preview.status_code == 200
    assert preview.json()['targets'] == [str(source)]
    assert source.exists()
    assert client.post(url + '/delete-confirm', json=preview.json()).status_code == 200
    assert not source.exists()
    assert (Path(record['cache_dir']) / 'metrics.jsonl').exists()
    saved = store.get('history', record['id'])
    assert saved['remote_deleted'] is True
    assert saved['visibility'] != 'removed'
    assert client.post(url + '/delete-preview', json={'scope': 'remote'}).status_code == 422


@pytest.mark.parametrize('scope', ['local', 'remote'])
def test_active_history_cannot_be_deleted(workspace, scope):
    store, source, record, client = workspace
    url = f"/api/history/{record['id']}"
    preview = client.post(url + '/delete-preview', json={'scope': 'local'}).json()
    record['status'] = 'external_running'
    store.put('history', record['id'], record)
    assert client.post(url + '/delete-preview', json={'scope': scope}).status_code == 409
    assert client.post(url + '/delete-confirm', json=preview).status_code == 409
    assert source.exists() and Path(record['cache_dir']).exists()


def test_unregistered_live_process_protects_cloud_directory(workspace, monkeypatch):
    _, source, _, _ = workspace
    monkeypatch.setattr(deletion, 'live_run_paths', lambda: [source])
    with pytest.raises(AgentError, match='正在运行'):
        deletion.preview({'path': str(source)}, {'runs': {}})
