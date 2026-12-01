from threading import Event, Thread

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.analysis import matrix_sources
from ai_exp_app.analysis.matrix import router
from ai_exp_app.config import Config
from ai_exp_app.db import Store


def client(path):
    api = FastAPI()
    api.include_router(router(Store(path/'app.sqlite3'), Config(path, path/'cache')))
    return TestClient(api)


def catalog():
    group = dict(task='trace', model='seqca', scale='r138', param='base')
    trial = dict(group, lr=.001, split='dev', order='forward', seed=42)
    return dict(version=1, tasks=[dict(id='trace', label='TRACE', orders=['forward'])],
                models=[dict(id='seqca', label='SeqCA')], scales=['r138'], defaults=[],
                records=[dict(trial, metrics={'AA': 0}, source='record/trace')],
                activity=[dict(trial, machine='a100', run_id='lane')])


def test_local_snapshot_survives_failure_restart_and_star_changes(tmp_path, monkeypatch):
    api = client(tmp_path)
    assert api.get('/api/matrix/cache').json() == {'catalog':None, 'saved_at':None}
    published = catalog()
    api.post('/api/matrix', json=published).raise_for_status()
    assert api.get('/api/matrix/cache').json()['catalog']['records'] == published['records']

    def live(base, *_):
        base['activity'][0].update(status='running', checked_at=1234.)
        return base

    monkeypatch.setattr(matrix_sources, 'with_history', live)
    confirmed = api.get('/api/matrix').json()
    api = client(tmp_path)

    def offline(*_):
        raise OSError('offline')

    monkeypatch.setattr(matrix_sources, 'with_history', offline)
    backup = api.get('/api/matrix/cache').json()
    assert backup['catalog'] == confirmed and backup['saved_at'] > 0
    fallback = api.get('/api/matrix').json()
    assert fallback['cache_info'] == {'stale':True, 'saved_at':backup['saved_at']}
    assert fallback['records'] == published['records']
    assert (fallback['activity'][0]['status'], fallback['activity'][0]['checked_at']) == ('running',1234.)
    star = {k:published['records'][0][k] for k in ('task','model','scale','param','lr')}
    api.put('/api/matrix/stars', json=star).raise_for_status()
    assert api.get('/api/matrix/cache').json()['catalog']['defaults'][0]['selection'] == 'manual'
    api.request('DELETE','/api/matrix/stars',json=star).raise_for_status()
    assert api.get('/api/matrix/cache').json() == backup


def test_slow_refresh_cannot_replace_a_newer_empty_snapshot(tmp_path, monkeypatch):
    api = client(tmp_path)
    api.post('/api/matrix', json=catalog()).raise_for_status()
    entered, release = Event(), Event()

    def slow_first(base, *_):
        if base['tasks']:
            entered.set()
            assert release.wait(4)
        return base

    monkeypatch.setattr(matrix_sources, 'with_history', slow_first)
    results = []
    thread = Thread(target=lambda:results.append(api.get('/api/matrix').json()))
    thread.start()
    try:
        assert entered.wait(2)
        assert api.get('/api/matrix/cache').json()['catalog']['records']
        empty = dict(version=1, tasks=[], models=[], scales=[], records=[], defaults=[])
        api.post('/api/matrix', json=empty).raise_for_status()
        assert api.get('/api/matrix').json() == empty
    finally:
        release.set()
        thread.join(4)
    assert results == [empty]
    assert client(tmp_path).get('/api/matrix/cache').json()['catalog'] == empty
