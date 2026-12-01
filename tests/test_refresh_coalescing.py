import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from ai_exp_app.analysis import api as analysis
from ai_exp_app.db import Store
from ai_exp_app.runs.service import RunService


def test_polling_list_is_small_but_details_preserve_edit_metadata(tmp_path):
    store = Store(tmp_path / 'db')
    record = {'id': 'a', 'display_name': 'experiment', 'status': 'queued',
              'parameters': {'training': {'lr': .001}}, 'schema': {'fields': ['lr']},
              'resolved_parameters': {'lr': .001},
              'snapshot': {'id': 'snapshot', 'path': '/snapshot/a', 'manifest': {'train.py': 'hash'}}}
    store.put('runs', 'a', record)
    app = FastAPI()
    app.include_router(RunService(store).create_router())
    with TestClient(app) as client:
        summary = client.get('/api/runs').json()[0]
        detail = client.get('/api/runs/a').json()
    assert 'schema' not in summary and 'resolved_parameters' not in summary
    assert summary['snapshot'] == {'id': 'snapshot', 'path': '/snapshot/a'}
    assert summary['parameters'] == record['parameters']
    assert {key: detail[key] for key in record} == record
    assert detail['run_id'] == record['id']
    assert all(value is None for value in detail['training'].values())
    assert store.get('runs', 'a') == record


def overlapping_requests(first_call, second_call, entered, duplicate, release):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_call)
        assert entered.wait(2), 'The first remote read did not start'
        second = pool.submit(second_call)
        try:
            assert not duplicate.wait(0.15), 'The same remote read started twice'
        finally:
            release.set()
        return first.result(timeout=2), second.result(timeout=2)


def test_run_refresh_reuses_an_inflight_read_and_recovers_after_failure(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db')
    store.put('projects', 'p', {'id': 'p', 'ssh_alias': 'gpu'})
    service = RunService(store)
    entered, duplicate, release = (threading.Event() for _ in range(3))
    calls = []

    def remote(*args):
        calls.append(args)
        (entered if len(calls) == 1 else duplicate).set()
        assert release.wait(2)
        raise HTTPException(502, 'temporarily offline')

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    overlapping_requests(service.refresh, service.refresh, entered, duplicate, release)
    assert len(calls) == 1
    assert not service.connection['connected']
    monkeypatch.setattr('ai_exp_app.runs.service.remote', lambda *args: {'runs': [], 'events': []})
    service.refresh()
    assert service.connection['connected']


def test_stop_refresh_reads_again_after_an_older_refresh_finishes(tmp_path, monkeypatch):
    store = Store(tmp_path / 'db')
    store.put('projects', 'p', {'id': 'p', 'ssh_alias': 'gpu'})
    store.put('runs', 'a', {'id': 'a', 'status': 'running', 'project_id': 'p'})
    service = RunService(store)
    entered, mutated, reread, release = (threading.Event() for _ in range(4))
    state = {'status': 'running', 'reads': 0}

    def remote(alias, operation, payload, *args):
        if operation == 'stop':
            state['status'] = 'stopping'
            mutated.set()
            return {'status': 'stopping'}
        assert operation == 'status'
        state['reads'] += 1
        result = {'runs': [{'id': 'a', 'status': state['status'], 'project_id': 'p'}], 'events': []}
        if state['reads'] == 1:
            entered.set()
            assert release.wait(2)
        else:
            reread.set()
        return result

    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    app = FastAPI()
    app.include_router(service.create_router())
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.refresh)
        assert entered.wait(2)
        stop = pool.submit(client.post, '/api/runs/a/stop', json={'confirmed': True})
        try:
            assert mutated.wait(2)
            assert not reread.wait(0.15)
        finally:
            release.set()
        first.result(timeout=2)
        assert stop.result(timeout=2).status_code == 200
    assert state['reads'] == 2
    assert store.get('runs', 'a')['status'] == 'stopping'


@pytest.mark.parametrize('offline', [False, True])
def test_live_series_shares_inflight_cache_misses(tmp_path, monkeypatch, offline):
    analysis._external_cache.clear()
    store = Store(tmp_path / 'db')
    store.put('runs', 'a', {'id': 'a', 'remote_path': '/runs/a'})
    key = ('gpu', 'val_ppl', 'tokens', '[{"id": "a", "path": "/runs/a"}]')
    points = {'a': {'points': [{'x': 1, 'y': 42}], 'metrics': ['val_ppl'], 'warnings': []}}
    if offline:
        analysis._external_cache[key] = (0, points)
    entered, duplicate, release = (threading.Event() for _ in range(3))
    calls = []

    def remote(*args):
        calls.append(args)
        (entered if len(calls) == 1 else duplicate).set()
        assert release.wait(2)
        if offline:
            raise HTTPException(502, 'temporarily offline')
        return points

    monkeypatch.setattr(analysis, 'remote', remote)
    app = FastAPI()
    app.include_router(analysis.create_router(store))
    body = {'history_ids': ['a'], 'live_ids': ['a']}
    with TestClient(app) as client:
        request = lambda: client.post('/api/analysis/series', json=body)
        first, second = overlapping_requests(request, request, entered, duplicate, release)
    assert len(calls) == 1
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()['series'][0]['points'] == points['a']['points']
    assert bool(first.json()['warnings']) is offline
    assert not analysis._external_requests
    analysis._external_cache.clear()


def test_different_live_metrics_do_not_wait_for_each_other(tmp_path, monkeypatch):
    analysis._external_cache.clear()
    store = Store(tmp_path / 'db')
    store.put('runs', 'a', {'id': 'a', 'remote_path': '/runs/a'})
    together = threading.Barrier(2)

    def remote(alias, operation, payload):
        together.wait(timeout=2)
        return {'a': {'points': [{'x': 1, 'y': 42}], 'metrics': [payload['metric']], 'warnings': []}}

    monkeypatch.setattr(analysis, 'remote', remote)
    app = FastAPI()
    app.include_router(analysis.create_router(store))
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        def request(metric):
            return client.post('/api/analysis/series', json={
                'history_ids': ['a'], 'live_ids': ['a'], 'metric': metric})
        responses = list(pool.map(request, ['val_ppl', 'train_ppl']))
    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()['metrics'] for response in responses] == [['val_ppl'], ['train_ppl']]
    assert not analysis._external_requests
    analysis._external_cache.clear()
