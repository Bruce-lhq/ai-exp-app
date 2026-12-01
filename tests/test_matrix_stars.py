from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.analysis.matrix import router
from ai_exp_app.config import Config
from ai_exp_app.db import Store


def workbench(tmp_path):
    app = FastAPI()
    app.include_router(router(Store(tmp_path/'app.sqlite3'), Config(tmp_path,tmp_path/'cache')))
    return TestClient(app)


def data():
    group = dict(task='t',model='a',scale='r8',param='base')
    observed = dict(group,order='one',seed=42,split='dev',metrics={'AA':0},source='run/results')
    catalog = dict(version=1,tasks=[dict(id='t',label='T',orders=['one'])],models=[dict(id='a',label='A')],
                   scales=['r8'],records=[dict(observed,lr=.1),dict(observed,lr=.2)],defaults=[
                       dict(group,lr=.1,selection='closed',candidate_lrs=[.1,.2],source='machine/run/results.json')])
    return group, catalog


def test_replace_star_persist_across_restart_reimport_and_clear(tmp_path):
    group, catalog = data()
    api = workbench(tmp_path)
    api.post('/api/matrix',json=catalog).raise_for_status()
    assert api.put('/api/matrix/stars',json=dict(group,lr=.3)).status_code == 422
    for lr in (.1,.2):
        api.put('/api/matrix/stars',json=dict(group,lr=lr)).raise_for_status()
    api = workbench(tmp_path)
    saved = api.get('/api/matrix').json()
    assert len(saved['stars'])==1 and saved['defaults'][0]['selection']=='manual' and saved['defaults'][0]['lr']==.2
    api.post('/api/matrix',json=saved).raise_for_status()
    assert api.request('DELETE','/api/matrix/stars',json=dict(group,lr=.1)).status_code==409
    api.request('DELETE','/api/matrix/stars',json=dict(group,lr=.2)).raise_for_status()
    after=api.get('/api/matrix').json()
    assert not after.get('stars') and after['defaults']==catalog['defaults']


def test_open_trial_reopens_automatic_selection_and_can_be_starred(tmp_path):
    group,catalog=data()
    catalog['activity']=[dict(group,lr=.3,split='dev',order='one',seed=42,machine='a100',run_id='new')]
    api=workbench(tmp_path)
    api.post('/api/matrix',json=catalog).raise_for_status()
    assert not api.get('/api/matrix').json()['defaults']
    api.put('/api/matrix/stars',json=dict(group,lr=.3)).raise_for_status()
    assert api.get('/api/matrix').json()['defaults'][0]['lr']==.3
    api.request('DELETE','/api/matrix/stars',json=dict(group,lr=.3)).raise_for_status()
    assert not api.get('/api/matrix').json()['defaults']
    catalog['defaults'][0]['selection']='locked'
    api.post('/api/matrix',json=catalog).raise_for_status()
    assert api.get('/api/matrix').json()['defaults']==catalog['defaults']


def test_latest_variant_star_drives_family_and_prior_star_remains(tmp_path):
    group,catalog=data()
    variant=dict(group,param='v2',lr=.2)
    catalog['records'].append({**catalog['records'][1], **variant})
    api=workbench(tmp_path)
    api.post('/api/matrix',json=catalog).raise_for_status()
    first=dict(group,lr=.1)
    for cell in (first,variant):
        api.put('/api/matrix/stars',json=cell).raise_for_status()
    result=api.get('/api/matrix').json()
    assert [r['param'] for r in result['defaults'] if r['preferred']]==['v2']
    api.request('DELETE','/api/matrix/stars',json=variant).raise_for_status()
    assert api.get('/api/matrix').json()['defaults'][0]['preferred']
