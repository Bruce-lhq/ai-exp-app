import json
from pathlib import Path
import pytest
from ai_exp_remote.scheduler import schedule_head
from ai_exp_remote.state import Store, AgentError
from ai_exp_remote.projects import validate_profile


def elastic_run(tmp_path, identity='eval', ids=None):
    folder=tmp_path/identity;folder.mkdir(exist_ok=True)
    return dict(run_id=identity,id=identity,status='running',gpu_count=8,
                gpu_ids=ids or [0],attempt_id='attempt-'+identity,attempt_dir=str(folder),
                schema={'integration':{'runtime':{'gpu_allocation':'elastic'}}})


def test_starts_with_one_or_fragmented_cards(tmp_path):
    run=elastic_run(tmp_path)
    assert schedule_head([run],[1,3,5],False)=={'run_id':'eval','gpu_ids':[1,3,5]}
    assert schedule_head([run],[7],False)=={'run_id':'eval','gpu_ids':[7]}
    assert schedule_head([run],[],False) is None
    assert schedule_head([run],[0],True) is None
    run['gpu_count']=2
    assert schedule_head([run],[1,3,5],False)['gpu_ids']==[1,3]


def test_grow_persists_reservation_before_publishing(tmp_path,monkeypatch):
    from ai_exp_remote import elastic
    store=Store(tmp_path/'state')
    run=elastic_run(tmp_path)
    observed=[];real=elastic.atomic_json
    def record(path,value):
        if str(path).endswith('gpu-allocation.json'):
            persisted=json.loads((store.root/'state.json').read_text())
            assert persisted['runs']['eval']['gpu_ids']==value['gpu_ids']
            observed.append(value)
        real(path,value)
    monkeypatch.setattr(elastic,'atomic_json',record)
    with store.transaction() as state:
        state['runs']['eval']=run
        remaining=elastic.grow(state,store,[2,4,6])
    assert remaining==[]
    assert observed[-1]['gpu_ids']==[0,2,4,6]
    assert observed[-1]['attempt_id']=='attempt-eval'


def test_growth_excludes_stopping_reserved_and_fixed_runs(tmp_path):
    from ai_exp_remote.elastic import grow
    store=Store(tmp_path/'state')
    with store.transaction() as state:
        a=elastic_run(tmp_path,'a',[0]);a['gpu_count']=2
        b=elastic_run(tmp_path,'b',[1]);b['status']='stopping'
        fixed=elastic_run(tmp_path,'fixed',[2]);fixed['schema']={}
        state['runs']={'a':a,'b':b,'fixed':fixed}
        state['reconfigurations']={'move':{'phase':'queued','target_gpu_ids':[4]}}
        left=grow(state,store,[0,1,2,3,4,5])
        assert a['gpu_ids']==[0,3]
        assert b['gpu_ids']==[1]
        assert fixed['gpu_ids']==[2]
        assert left==[5]


def test_pause_keeps_existing_allocation(tmp_path):
    from ai_exp_remote.elastic import grow
    store=Store(tmp_path/'state')
    with store.transaction() as state:
        run=elastic_run(tmp_path);state['runs']['eval']=run;state['paused']=True
        grow(state,store,[1,2])
        assert run['gpu_ids']==[0]


def test_profile_rejects_invalid_or_distributed_elastic_setting():
    with pytest.raises(AgentError):validate_profile({'runtime':{'gpu_allocation':'typo'}})
    with pytest.raises(AgentError):validate_profile({'runtime':{'gpu_allocation':'elastic','workers_parameter':'world_size'}})
    assert validate_profile({'runtime':{'gpu_allocation':'elastic'}})['runtime']['gpu_allocation']=='elastic'


def test_immediate_elastic_start_uses_idle_scattered_cards(monkeypatch):
    from ai_exp_remote.rpc import check_start
    monkeypatch.setattr('ai_exp_remote.rpc.gpu_status',lambda:[dict(index=i,available=True) for i in [0,2]])
    check_start(dict(paused=False,queue=[],runs={}), 'start', 8, elastic=True)


def test_real_scheduler_launch_and_later_expansion(tmp_path,monkeypatch):
    import sys
    from ai_exp_remote.rpc import handle
    from ai_exp_remote import runtime
    source=tmp_path/'project';source.mkdir()
    (source/'eval.py').write_text('print("fixture")')
    (source/'workbench.project.json').write_text(json.dumps({'entrypoint':'eval.py','parameters':[],
        'parameter_style':'json','command':['{python}','eval.py','--parameter-file','{parameter_file}'],
        'runtime':{'gpu_allocation':'elastic'}}))
    payload=dict(run_id='elastic',project_id='p',display_name='Elastic',mode='queue',
                 project=dict(path=str(source),python=sys.executable,runs_root=str(tmp_path/'runs')),
                 parameters={'training':{},'runtime':{'gpu_count':8}})
    root=tmp_path/'state'
    handle({'version':1,'request_id':'submit','operation':'submit','payload':payload},root,False)
    free=[0,2,4]
    monkeypatch.setattr(runtime,'gpu_status',lambda:[dict(index=g,available=True) for g in free])
    monkeypatch.setattr(runtime,'register_manifest',lambda run:None)
    launches=[]
    def launch(argv,**kwargs):
        state=json.loads((root/'state.json').read_text())
        assert state['runs']['elastic']['gpu_ids']==[0,2,4]
        launches.append(argv)
    monkeypatch.setattr(runtime.subprocess,'Popen',launch)
    store=Store(root);runtime.tick(store)
    with store.transaction(write=False) as state:
        run=state['runs']['elastic'];folder=Path(run['attempt_dir'])
        assert run['gpu_count']==8
        spec=json.loads((folder/'spec.json').read_text())
        assert spec['env']['CUDA_VISIBLE_DEVICES']=='0,2,4'
        assert spec['env']['AI_EXP_GPU_LIMIT']=='8'
        attempt=run['attempt_id']
    free.extend([6,7])
    runtime.tick(store)
    with store.transaction(write=False) as state:
        run=state['runs']['elastic']
        assert run['gpu_ids']==[0,2,4,6,7]
        assert run['attempt_id']==attempt
        assert json.loads((folder/'gpu-allocation.json').read_text())['gpu_ids']==run['gpu_ids']
    assert len(launches)==1
