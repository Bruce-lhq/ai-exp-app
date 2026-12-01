import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.db import Store
from ai_exp_app.history.api import create_router


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db.sqlite')
    cache = tmp_path / 'cache'
    for identity, status in [('source', 'completed'), ('target', 'running')]:
        folder = cache / identity
        folder.mkdir(parents=True)
        store.put('history', identity, {'id': identity, 'run_id': identity, 'name': identity,
            'cache_dir': str(folder), 'sync_status': 'synced', 'source': {
                'kind': 'remote', 'path': '/runs/' + identity, 'ssh_alias': 'gpu'}})
        store.put('runs', identity, {'id': identity, 'run_id': identity, 'status': status,
            'remote_path': '/runs/' + identity, 'ssh_alias': 'gpu'})
    calls = []
    def remote(alias, operation, payload, request_id):
        calls.append((alias, operation, payload, request_id))
        return {'attached': True, 'reused': False, 'history': {'source_run_id': 'source'}}
    monkeypatch.setattr('ai_exp_app.projects.api.remote', remote)
    monkeypatch.setattr('ai_exp_app.history.api.sync_history', lambda record, root: {'sync_status': 'synced'})
    app = FastAPI()
    app.include_router(create_router(store, cache))
    return store, TestClient(app), calls


def test_attach_routes_managed_source_and_syncs_without_stopping_or_deleting(setup):
    store, client, calls = setup
    response = client.post('/api/history/target/attach-metrics', json={'source_id': 'source', 'request_id': 'stable'})
    assert response.status_code == 200
    assert response.json()['sync_status'] == 'synced'
    assert calls == [('gpu', 'attach_metric_history', {'source_run_id': 'source', 'target_run_id': 'target'}, 'stable')]
    assert store.get('runs', 'target')['status'] == 'running'
    assert store.get('history', 'source') is not None


@pytest.mark.parametrize('change', ['same', 'different_host', 'local', 'deleted', 'mismatched_run'])
def test_attach_rejects_ambiguous_sources_without_remote_mutation(setup, change):
    store, client, calls = setup
    source = store.get('history', 'source')
    body = {'source_id': 'source'}
    if change == 'same': body['source_id'] = 'target'
    if change == 'different_host': source['source']['ssh_alias'] = 'another'
    if change == 'local': source['source']['kind'] = 'local'
    if change == 'deleted': source['remote_deleted'] = True
    if change == 'mismatched_run': source['source']['path'] = '/runs/unrelated'
    store.put('history', 'source', source)
    assert client.post('/api/history/target/attach-metrics', json=body).status_code in (409, 422)
    assert not calls


def test_attach_retry_keeps_source_when_remote_succeeded_but_sync_failed(setup, monkeypatch):
    store, client, calls = setup
    def fail(*args): raise RuntimeError('offline')
    monkeypatch.setattr('ai_exp_app.history.api.sync_history', fail)
    response = client.post('/api/history/target/attach-metrics', json={'source_id': 'source'})
    assert response.status_code == 502 and '已接续' in response.json()['detail']
    assert len(calls) == 1 and store.get('history', 'source') is not None


def test_cli_attach_passes_the_exact_source_target_and_request_id(setup, monkeypatch, capsys):
    _, client, calls = setup
    class Adapter:
        def request(self, method, path, body=None):
            response = client.request(method, path, json=body)
            response.raise_for_status()
            return response.json()
        def post(self, path, body=None):
            response = client.post(path, json=body)
            response.raise_for_status()
            return response.json()
    monkeypatch.setattr(cli, 'client_for', lambda *_: Adapter())
    assert cli.main(['history', 'attach-metrics', 'source', 'target', '--request-id', 'stable', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['attached']
    assert calls[-1][-1] == 'stable'


def test_replacement_name_does_not_reuse_deleted_source_cache_path(setup):
    import shutil
    store, client, _ = setup
    source = store.get('history', 'source')
    old_cache = Path(source['cache_dir'])
    shutil.rmtree(old_cache)
    store.put('history', 'source', {**source, 'visibility': 'removed', 'sync_status': 'deleted'})
    response = client.patch('/api/history/target', json={'name': 'source'})
    assert response.status_code == 200
    target = response.json()
    assert target['name'] == 'source'
    assert Path(target['cache_dir']) != old_cache
    assert Path(target['cache_dir']).is_dir() and not old_cache.exists()
