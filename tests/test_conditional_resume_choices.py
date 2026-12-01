import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from ai_exp_app.db import Store
from ai_exp_app.projects.api import create_router
from ai_exp_app.parameters.validation import validate_parameters
from ai_exp_remote.launcher import build_launch
from ai_exp_remote.state import AgentError

FIELDS = [
    dict(key='position',kind='string',choices=['outer','inner'],default='outer',has_default=True,flags=['--position']),
    dict(key='function',kind='string',choices=['simple','complex'],default='simple',has_default=True,flags=['--function'],
         choices_when=dict(field='position',cases={'inner':['simple']},allow_on_resume=True)),
]
PARAMETERS = dict(training=dict(position='inner',function='complex'),runtime={'gpu_count':1})


def test_only_explicit_resume_exception_relaxes_conditional_not_base_choices():
    assert validate_parameters(FIELDS,PARAMETERS)['errors']
    assert not validate_parameters(FIELDS,PARAMETERS,is_resume=True)['errors']
    assert validate_parameters(FIELDS,dict(training=dict(position='inner',function='unknown')),is_resume=True)['errors']
    fields=[dict(f) for f in FIELDS]
    fields[1]={**fields[1],'choices_when':{'field':'position','cases':{'inner':['simple']}}}
    assert validate_parameters(fields,PARAMETERS,is_resume=True)['errors']


def test_validation_requires_server_resume_ticket(tmp_path):
    store=Store(tmp_path/'db.sqlite')
    store.put('projects','p',dict(id='p',ssh_alias='gpu',name='project'))
    store.put('schemas','p',dict(fields=FIELDS,code={'kind':'working_tree','ref':None}))
    store.put('resume_drafts','valid',dict(id='valid',ssh_alias='gpu',path='/runs/old/checkpoint'))
    store.put('resume_drafts','other-host',dict(id='other-host',ssh_alias='other',path='/runs/old/checkpoint'))
    app=FastAPI();app.include_router(create_router(store));client=TestClient(app)
    endpoint='/api/projects/p/parameters/validate'
    assert client.post(endpoint,json={'parameters':PARAMETERS,'is_resume':True}).json()['errors']
    for ticket in ('missing','other-host'):
        assert client.post(endpoint,json={'parameters':PARAMETERS,'resume_ticket':ticket}).status_code==422
    result=client.post(endpoint,json={'parameters':PARAMETERS,'resume_ticket':'valid'})
    assert result.status_code==200 and not result.json()['errors']


def test_remote_launch_rejects_new_combination_but_preserves_pinned_resume(tmp_path):
    profile=dict(version=1,entrypoint='train.py',command=['{python}','train.py'],
                 resume=dict(flag='--resume',validator=['{python}','verify.py']))
    project=dict(integration=profile,python='python3')
    run=dict(run_id='r',snapshot={'path':str(tmp_path)},schema={'fields':FIELDS},
             remote_path=str(tmp_path/'run'),parameters=PARAMETERS)
    with pytest.raises(AgentError,match='允许选项'):build_launch(project,run,[0])
    argv=build_launch(project,{**run,'resume_path':'/pinned/checkpoint'},[0])['argv']
    assert argv[-2:]==['--resume','/pinned/checkpoint']
    allowed=dict(run,parameters=dict(training={'position':'inner','function':'simple'},runtime={'gpu_count':1}))
    assert '--function' in build_launch(project,allowed,[0])['argv']


def test_resume_project_matches_actual_code_path_across_device_ids(tmp_path,monkeypatch):
    from ai_exp_app.history.api import create_router as history_router
    store=Store(tmp_path/'history.sqlite')
    store.put('projects','default',dict(id='default',ssh_alias='gpu',remote_path='/projects/base',is_default=True))
    store.put('projects','phone-beta',dict(id='phone-beta',ssh_alias='gpu',remote_path='/projects/beta/'))
    store.put('runs','run',dict(id='run',remote_path='/runs/old',project_id='mac-beta',project={'path':'/projects/beta'}))
    store.put('history','h',dict(id='h',name='old',source=dict(kind='remote',path='/runs/old')))
    def preview(alias,op,payload):
        assert payload['project']['path']=='/projects/beta/'
        return dict(path='/runs/old/latest.pt',identity={'size':1},training={'function':'complex'},runtime={'gpu_count':2})
    monkeypatch.setattr('ai_exp_app.projects.api.remote',preview)
    app=FastAPI();app.include_router(history_router(store,tmp_path/'cache'))
    response=TestClient(app).post('/api/history/h/resume-editor',json={})
    assert response.status_code==200,response.text
    assert response.json()['project_id']=='phone-beta'


def test_numeric_conditional_accepts_layerwise_counts_but_insertion_restricts_each_element():
    fields=[dict(key='position',kind='string',default='outer',has_default=True),
            dict(key='layers',kind='integer',default=2,has_default=True),
            dict(key='count',kind='integer',default=1,has_default=True,
                 constraints={'min':1},layerwise={'length_field':'layers','element_type':'integer'},
                 choices_when={'field':'position','cases':{'inner':[1]}})]
    def result(position,count):
        return validate_parameters(fields,{'training':{'position':position,'count':count}})
    assert not result('outer',[2,3])['errors']
    assert not result('inner',[1,1])['errors']
    assert result('inner',[1,2])['errors']
    assert result('outer',0)['errors']


def test_remote_numeric_conditional_checks_every_layer(tmp_path):
    fields = [dict(key='position', kind='string', flags=['--position']),
              dict(key='count', kind='integer', flags=['--count'],
                   layerwise={'length_field':'layers','element_type':'integer'},
                   choices_when={'field':'position','cases':{'inner':[1]}})]
    run = dict(run_id='r', snapshot={'path':str(tmp_path)}, remote_path=str(tmp_path/'run'),
               schema={'fields':fields}, parameters={'training':{'position':'inner','count':[1,1]}})
    result = build_launch({'python':'python3'}, run, [0])
    assert '[1, 1]' in result['parameter_argv']
    run['parameters']['training']['count'] = [1,2]
    with pytest.raises(AgentError, match='允许选项'):
        build_launch({'python':'python3'}, run, [0])
