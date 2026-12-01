import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.analysis import matrix_trials
from ai_exp_app.analysis.matrix import router as matrix_router
from ai_exp_app.config import Config
from ai_exp_app.db import Store


def setup(tmp_path):
    store = Store(tmp_path / 'app.sqlite3')
    config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'config.json')
    queue = matrix_trials.TrialQueue(store, config)
    store.put('projects', 'p', {'id':'p'})
    app = FastAPI()
    app.include_router(matrix_trials.router(queue))
    app.include_router(matrix_router(store, config))
    client = TestClient(app)
    row = dict(task='trace', model='seq', scale='r8', param='base', split='dev', orders=['native'], seeds=[42])
    spec = dict(project_id='p', rows=[row], code={'kind':'working_tree','ref':None})
    assert client.put('/api/matrix/targets/gpu', json=spec).status_code == 200
    cell = dict(task='trace', model='seq', scale='r8', param='base', split='dev', order='native', seed=42, lr=.001)
    return client, store, config, dict(cell, machine='gpu', request_id='request-one')


def wait_status(client, wanted):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        job = client.get('/api/matrix/trials/request-one').json()
        if job['status'] == wanted:
            return job
        time.sleep(.01)
    raise AssertionError(job)


def test_request_returns_while_connection_is_blocked_and_reuses_saved_id(tmp_path, monkeypatch):
    client, store, _, body = setup(tmp_path)
    called, release = threading.Event(), threading.Event()
    plans = []
    def deliver(profile, plan):
        plans.append(plan)
        called.set()
        assert release.wait(4)
        return {'status':'submitted','run_id':'request-one','run_status':'queued'}
    monkeypatch.setattr(matrix_trials, 'deliver', deliver)
    response = client.post('/api/matrix/trials', json=body)
    assert response.status_code == 202 and called.wait(2)
    assert client.get('/api/matrix/trials/request-one').json()['status'] == 'submitting'
    assert client.get('/api/matrix').json()['activity'][0]['status'] == 'submitting'
    assert client.post('/api/matrix/trials', json=body).status_code == 202
    assert client.post('/api/matrix/trials', json={**body,'lr':.004}).status_code == 409
    release.set()
    assert wait_status(client, 'submitted')['run_id'] == 'request-one'
    assert len(plans) == 1 and plans[0]['mode'] == 'queue'
    assert plans[0]['items'][0]['parameters'] == {'runtime':{'gpu_count':1}, 'training':dict(
        benchmark='trace', method='seq', scale='r8', param='base', order='native', split='dev', seed=42, lr=.001)}
    assert client.get('/api/matrix').json()['activity'][0]['status'] == 'queued'


def test_capabilities_reject_unsupported_requests_and_observe_normal_runs(tmp_path):
    client, store, _, body = setup(tmp_path)
    assert client.get('/api/matrix/targets?task=trace&order=native&seed=42').json()['targets'][0]['available']
    for change in ({'order':'other'}, {'lr':0}, {'split':'test'}, {'machine':'another'}, {'param':'absent'}):
        assert client.post('/api/matrix/trials', json={**body, **change}).status_code == 422
    training = {k:body[k] for k in ('scale','param','split','order','seed','lr')}
    matrix_trials.observe_run(store, dict(project_id='p',id='ordinary-cli',parameters={'training':dict(training,method='seq',benchmark='trace')}))
    rows = client.get('/api/matrix').json()['activity']
    assert [(row['machine'],row['run_id'],row['lr']) for row in rows] == [('gpu','ordinary-cli',.001)]
    assert store.list('matrix_trial') == []


def test_request_recovery_and_retry_use_identical_frozen_plan(tmp_path, monkeypatch):
    client, store, config, body = setup(tmp_path)
    def uncertain(profile, plan):
        raise OSError('connection interrupted')
    monkeypatch.setattr(matrix_trials, 'deliver', uncertain)
    client.post('/api/matrix/trials', json=body)
    assert wait_status(client, 'unknown')['error'] == 'connection interrupted'
    calls = []
    def success(profile, plan):
        calls.append(plan)
        return {'status':'submitted','run_id':'request-one'}
    monkeypatch.setattr(matrix_trials, 'deliver', success)
    client.post('/api/matrix/trials', json=body)
    wait_status(client, 'submitted')
    saved = store.get('matrix_trial','request-one')
    store.put('matrix_trial','request-one',{**saved,'status':'submitting'})
    restarted = matrix_trials.TrialQueue(store, config)
    restarted.recover()
    wait_status(client, 'submitted')
    assert calls == [saved['plan'],saved['plan']]


def test_replacing_target_keeps_current_coordinates_of_older_runs(tmp_path):
    client, store, _, body = setup(tmp_path)
    training = {k:body[k] for k in ('scale','param','split','order','seed')}
    for project in ('p','unrelated'):
        matrix_trials.observe_run(store, dict(project_id=project,id=project,parameters={'training':dict(
            training,method='seq',benchmark='trace',lr=.003)}))
    store.put('projects','new',{'id':'new'})
    spec = store.get('matrix_target','gpu')
    assert client.put('/api/matrix/targets/gpu',json={k:v for k,v in (spec | {'project_id':'new'}).items()
                                                        if k in ('project_id','rows','code')}).is_success
    assert [(r['run_id'],r['lr']) for r in client.get('/api/matrix').json()['activity']] == [('p',.003)]
