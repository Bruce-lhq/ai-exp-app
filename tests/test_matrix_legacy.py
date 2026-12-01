import json
from unittest.mock import Mock

import pytest

from ai_exp_app.analysis import matrix_legacy as legacy
from ai_exp_app.analysis.matrix_legacy_data import check_extension, project
from ai_exp_app.config import Config
from ai_exp_app.db import Store

ROW = dict(task='task', model='model', scale='r8', param='默认配置', split='dev', seed=42, order='forward', machine='gpu',run_id='group')
SOURCE = dict(machine='gpu',project_id='project',run_id='group',format='posttrain-v2-sweep')
BASE = dict(version=1,tasks=[dict(id='task', label='Task',orders=['forward'])],models=[dict(id='model',label='Model')],
            scales=['r8'],records=[],defaults=[],activity=[ROW])


def test_incremental_reads_persist_and_validate_against_registration(tmp_path,monkeypatch):
    cfg = Config(tmp_path,tmp_path/'cache')
    store = Store(tmp_path/'app.sqlite3')
    store.put('matrix','catalog',BASE)
    (tmp_path/'matrix-sources.json').write_text(json.dumps(dict(version=1,sources=[SOURCE])))
    hb = dict(checked_at=1000,connected=True)
    states = {'group':dict(status='running',attempt_id='one')}
    monkeypatch.setattr(legacy,'machine_samples',lambda *_:{'gpu':(cfg,'bound-host',hb,states)})
    raw = dict(benchmark='task',method='model',scale='r8',closed=False,points=[[.1,.2]],next_lr=[.05])
    def response(status, **data):
        return [dict(run_id='group',name='results.json',status=status,**data)]
    read = Mock(return_value=response('ok',stamp='1:1000000000000:42',data=raw))
    def snapshot():
        warnings, scored = [],{}
        [(source, result)] = list(legacy.catalogs(Store(store.path),cfg,BASE,warnings,scored))
        return result, warnings, scored
    assert legacy.sync_once(store,cfg,1000,read)==[]
    result,warnings,scored = snapshot()
    assert result['records'][0]['metrics']=={'AA':20} and result['activity'][0]['observed_at']==1000
    assert not warnings and len(scored)==1
    legacy.sync_once(store,cfg,1010,read)
    assert read.call_count==1
    read.return_value = response('unchanged',stamp='1:1000000000000:42')
    legacy.sync_once(store,cfg,1026,read)
    assert read.call_args.args[1][0]['known']=='1:1000000000000:42' and snapshot()[0]==result
    read.return_value = response('ok',stamp='1:1052000000000:42',data={**raw,'method':'unexpected'})
    legacy.sync_once(store,cfg,1052,read)
    assert snapshot()[0]==result and snapshot()[1]
    read.return_value = response('ok',stamp='1:1078000000000:42',data={**raw,'closed':True,'points':[[.05,.19],[.1,.2],[.2,.1]],'next_lr':[]})
    legacy.sync_once(store,cfg,1078,read)
    assert read.call_args.args[1][0]['known']=='1:1000000000000:42'
    result = snapshot()[0]
    assert len(result['records'])==3 and result['defaults'][0]['lr']==.1 and not result['activity']
    read.return_value = response('ok',stamp='1:1104000000000:42',data=raw)
    legacy.sync_once(store,cfg,1104,read)
    assert snapshot()[0]==result and snapshot()[1]
    hb['connected']=False
    read.reset_mock()
    legacy.sync_once(store,cfg,1200,read)
    assert not read.called and snapshot()[0]==result


def test_next_lr_does_not_cross_attempts(tmp_path,monkeypatch):
    cfg = Config(tmp_path,tmp_path/'cache')
    store = Store(tmp_path/'app.sqlite3')
    store.put('matrix','catalog',BASE)
    (tmp_path/'matrix-sources.json').write_text(json.dumps(dict(version=1,sources=[SOURCE])))
    parent = {'status':'running','attempt_id':'first'}
    monkeypatch.setattr(legacy,'machine_samples',lambda *_:{'gpu':(cfg,'host',{'checked_at':100,'connected':True},{'group':parent})})
    raw = dict(benchmark='task',method='model',scale='r8',closed=False,points=[[.1,.2]],next_lr=[.2])
    read = Mock(return_value=[dict(run_id='group',name='results.json',status='ok',data=raw,stamp='1:1000000000000:42')])
    legacy.sync_once(store,cfg,100,read)
    parent.update(attempt_id='second', started_at=1001)
    read.return_value=[dict(run_id='group',name='results.json',status='missing')]
    legacy.sync_once(store,cfg,101,read)
    assert read.call_args.args[1][0]['known'] is None
    scored={}
    result = list(legacy.catalogs(store,cfg,BASE,[],scored))[0][1]
    assert len(result['records'])==1 and not result['activity'] and not scored
    # The previous attempt's unchanged results.json may still physically exist in the run directory.
    read.return_value=[dict(run_id='group',name='results.json',status='ok',data=raw,stamp='1:1000000000000:42')]
    legacy.sync_once(store,cfg,130,read)
    assert not list(legacy.catalogs(store,cfg,BASE,[],{}))[0][1]['activity']


def test_lane_prefix_scores_group_completion_ties_and_binding_checks():
    source = {**SOURCE,'format':'posttrain-v2-lanes'}
    rates = [.1,.2,.4]
    rows = [{**ROW,'lr':lr,'position':i,'lane':'3','marker':f'GPU 3 task-model-r8-{i}'} for i,lr in enumerate(rates)]
    raw = [dict(benchmark='task',method='model',scale='r8',order='forward',gpu=3,candidate=i,lr=lr,dev_AA=.2,trajectory=f'point-{i}') for i,lr in enumerate(rates)]
    def read(points):
        return project(source,rows,{'gpu-3.json':{'data':points,'seen':123}})
    part,all_points = read(raw[:1]), read(raw)
    assert len(part['records'])==1 and not part['defaults'] and not all_points['defaults']
    check_extension(part,all_points)
    with pytest.raises(ValueError):
        check_extension(all_points,part)
    for change in [dict(candidate=7),dict(order='reverse'),dict(gpu=2),dict(lr=.03),dict(dev_AA=float('nan'))]:
        with pytest.raises(ValueError):
            read([{**raw[0],**change}])


def test_sweep_requires_interior_closed_peak_and_ties_follow_smallest_rate():
    raw = dict(benchmark='task',method='model',scale='r8',points=[[.1,.2],[.2,.3],[.4,.3],[.8,.21]],closed=True)
    def parse(data):
        return project(SOURCE,[ROW],{'results.json':{'data':data,'seen':100}})
    assert parse(raw)['defaults'][0]['lr']==.2
    for change in [dict(points=[[.1,.5],[.2,.4],[.4,.3]]), dict(points=[[.2,.1],[.2,.2]]),dict(closed=False,next_lr=[.2])]:
        with pytest.raises(ValueError):
            parse({**raw,**change})


def test_measured_same_attempt_overrides_even_a_newer_cached_initial_slot(tmp_path):
    from ai_exp_app.analysis.matrix_activity import imported_scores, last_status, score_key
    cfg=Config(tmp_path,tmp_path/'cache')
    store=Store(tmp_path/'app.sqlite3')
    alias=cfg.local_settings['ssh_alias']
    binding={**ROW,'lr':.1}
    point={**binding,'metrics':{'AA':20},'source':'gpu/group/results.json (lr=0.1)'}
    doc={**BASE,'activity':[binding],'records':[point]}
    store.put('runs','group',dict(ssh_alias=alias,attempt_id='one',attempts=[dict(id='one')]))
    parent=dict(status='running',attempt_id='one')
    samples={'gpu':(cfg,None,{'checked_at':99},{'group':parent})}
    scored={}
    imported_scores(doc,samples,scored)
    assert scored[score_key(binding,'gpu','group')]=='one'
    previous=dict(status='running',attempt='one',checked_at=102,sample_at=102)
    assert last_status(binding,parent,99,False,'scored',previous,110)[0]=={**previous,'status':'completed'}
    assert last_status(binding,parent,99,False,'scored',{**previous,'attempt':'two'},110)[0]['status']=='running'
    store.put('runs','group',dict(ssh_alias=alias,attempt_id='two',attempts=[dict(id='one'),dict(id='two')]))
    parent['attempt_id']='two'
    scored={}
    imported_scores(doc,samples,scored)
    assert not scored


def test_registered_project_finds_future_queued_run_from_frozen_plan_before_any_scores(tmp_path,monkeypatch):
    from ai_exp_app.analysis import matrix_groups
    from ai_exp_app.analysis.matrix_trials import observe_run
    cfg=Config(tmp_path,tmp_path/'cache',config_file=tmp_path/'settings')
    store=Store(tmp_path/'app.sqlite3')
    store.put('matrix','catalog',{**BASE,'activity':[]})
    publication=dict(format='posttrain-v2-lanes',lane='4',param='默认配置')
    (tmp_path/'matrix-sources.json').write_text(json.dumps(dict(version=1,sources=[],projects=[
        dict(machine='gpu',project_id='future',**publication)])))
    for r in ('new','again'):
        observe_run(store,dict(id=r,project_id='future',parameters={'training':{}},snapshot={'id':'frozen'+r}))
    unrelated=dict(id='unrelated',project_id='other',parameters={'training':{}},snapshot={'id':'ignored'})
    observe_run(store,unrelated)
    queued={r:{'status':'queued'} for r in ('new','again')}
    sample={'gpu':(cfg,'host',dict(checked_at=100,connected=True),queued)}
    monkeypatch.setattr(legacy,'machine_samples',lambda *_:sample)
    monkeypatch.setattr(matrix_groups,'machine_samples',lambda *_:sample)
    plan=[dict(benchmark='task',method='model',scale='r8',order='forward',candidate=0,lr=.001)]
    def read(_,files):
        assert {f['run_id'] for f in files}=={'new','again'} and all(f['name']=='trials.json' for f in files)
        return [{**f,'status':'ok','data':plan} for f in files]
    assert not legacy.sync_once(store,cfg,100,read)
    results=list(legacy.catalogs(Store(store.path),cfg,BASE,[],{}))
    assert len(results)==2
    assert {v['activity'][0]['run_id'] for _,v in results}=={'new','again'}
    assert all(v['activity'][0]['marker']=='GPU 4 task-model-r8-0' for _,v in results)
    assert not legacy.sync_once(store,cfg,102,lambda *_:pytest.fail('Frozen queue reread'))
    # An independent new project may opt in directly in its own workbench.project.json.
    (tmp_path/'matrix-sources.json').unlink()
    observe_run(store,{**unrelated,'project':{'integration':{'matrix':publication}}})
    queued['unrelated']={'status':'queued'}
    assert not legacy.sync_once(store,cfg,105,lambda _,files:[{**f,'status':'ok','data':plan} for f in files])
    assert list(legacy.catalogs(store,cfg,BASE,[],{}))[0][1]['activity'][0]['run_id']=='unrelated'


def test_group_rejects_duplicate_markers_or_unregistered_dimensions():
    from ai_exp_app.analysis.matrix_groups import queue_rows
    source={**SOURCE,'format':'posttrain-v2-lanes'}
    spec={'lane':'4','param':'默认配置'}
    point=dict(benchmark='task',method='model',scale='r8',order='forward',candidate=0,lr=.001)
    for values in [[point,{**point,'lr':.003}],[{**point,'benchmark':'unknown'}],[{**point,'candidate':True}]]:
        with pytest.raises(ValueError):
            queue_rows(BASE,source,spec,values)


def test_slow_machine_collection_does_not_delay_second_machine(tmp_path,monkeypatch):
    import asyncio
    import threading
    cfg=Config(tmp_path,tmp_path/'cache')
    store=Store(tmp_path/'app.sqlite3')
    (tmp_path/'machines.json').write_text(json.dumps({name:dict(data_dir=str(tmp_path/name),
       cache_root=str(tmp_path/name/'cache'),config_file=str(tmp_path/name/'settings'),port=8767+i)
       for i,name in enumerate(('slow','healthy'))}))
    blocked,healthy,release=threading.Event(),threading.Event(),threading.Event()
    def tick(*args,only_machine):
        if only_machine=='slow':
            blocked.set()
            release.wait(3)
        else:
            healthy.set()
        return []
    monkeypatch.setattr(legacy,'sync_once',tick)
    async def check():
        task=asyncio.create_task(legacy.worker(store,cfg))
        try:
            assert await asyncio.to_thread(blocked.wait,1)
            assert await asyncio.to_thread(healthy.wait,1)
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    asyncio.run(check())
