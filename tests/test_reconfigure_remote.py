import copy
import json
import signal
import sys
from pathlib import Path

import pytest

from ai_exp_remote import reconfigure
from ai_exp_remote.projects import validate_profile
from ai_exp_remote.scheduler import schedule_head
from ai_exp_remote.snapshot import create_snapshot
from ai_exp_remote.state import AgentError, Store


@pytest.fixture
def relocation(tmp_path, monkeypatch):
    project = tmp_path / 'project'; project.mkdir()
    script = '''import json,sys
from pathlib import Path
request=json.loads(Path(sys.argv[1]).read_text())
assert request['phase'] in ('preview','validate')
assert Path(request['snapshot']['path']).is_dir()
print(json.dumps(dict(compatible=True,preserves_progress=True,mode='restart',progress=dict(completed_samples=3))))
'''
    (project / 'verify.py').write_text(script)
    profile = dict(version=1, command=['{python}', '-c', 'pass'], parameters=[],
        reconfigure=dict(restart=True, validator=['{python}', '{project_dir}/verify.py', '{request}']))
    (project / 'workbench.project.json').write_text(json.dumps(profile))
    snapshot = create_snapshot(project, tmp_path / 'snapshot', {'kind': 'working_tree'}, [])
    output = tmp_path / 'run'; output.mkdir()
    (output / 'metrics.jsonl').write_text('{"step":1,"elapsed_s":7}\n')
    identity = dict(pid=123, pgid=123, start_ticks='45', boot_id='test')
    run = dict(id='run',run_id='run',project_id='project',display_name='Trial',status='running',gpu_count=1,gpu_ids=[4],
        project=dict(path=str(project),python=sys.executable,runs_root=str(tmp_path / 'runs')),
        snapshot=snapshot,schema=dict(integration=profile,fields=[]),parameters={'training':{},'runtime':{'gpu_count':1}},
        code={'kind':'working_tree'},remote_path=str(output),identity=identity,attempt_id='old',attempt_started_at=0,
        attempts=[dict(attempt_id='old',source_index=0)],created_at=1)
    store=Store(tmp_path / 'state')
    state=dict(runs={'run':run},queue=['large'],requests={},events=[],revision=0,seq=0,paused=False)
    state['runs']['large']=dict(run_id='large',status='queued',gpu_count=4,gpu_ids=[])
    monkeypatch.setattr('ai_exp_remote.scheduler.gpu_status',lambda:[dict(index=i,available=i!=4) for i in range(8)])
    monkeypatch.setattr('ai_exp_remote.runner.alive',lambda _:True)
    payload=dict(run_id='run',gpu_ids=[3],confirmed=True)
    return state,store,run,payload


def test_preview_is_read_only_and_project_agnostic(relocation):
    state,store,run,payload=relocation
    before=copy.deepcopy(state)
    result=reconfigure.preview(state,payload,store.root)[0]
    assert result['target_gpu_ids']==[3]
    assert result['recovery_mode']=='restart'
    assert result['progress']=={'completed_samples':3}
    assert state==before


def test_busy_target_rejected_before_stop(relocation,monkeypatch):
    state,store,run,payload=relocation
    monkeypatch.setattr('ai_exp_remote.scheduler.gpu_status',lambda:[dict(index=3,available=False),dict(index=4,available=False)])
    with pytest.raises(AgentError,match='不可用'):
        reconfigure.start(state,payload,store.root,'migration')
    assert run['status']=='running'
    assert 'reconfigure_operation_id' not in run


def test_changed_count_rejected(relocation):
    state,store,run,payload=relocation
    with pytest.raises(AgentError,match='保持卡数'):
        reconfigure.preview(state,dict(payload,gpu_ids=[2,3]),store.root)


def test_missing_recovery_rejected_before_stop(relocation):
    state,store,run,payload=relocation
    run['schema']['integration'].pop('reconfigure')
    with pytest.raises(AgentError,match='恢复方式'):
        reconfigure.start(state,payload,store.root,'migration')
    assert run['status']=='running'


def test_refresh_code_retains_original_snapshot(relocation):
    state,store,run,payload=relocation
    original=copy.deepcopy(run['snapshot'])
    (Path(run['project']['path'])/'new.py').write_text('x=1\n')
    result=reconfigure.start(state,dict(payload,refresh_code=True),store.root,'migration')
    operation=state['reconfigurations']['migration']
    assert result['refresh_code'] is True
    assert operation['candidate']['snapshot']['id']!=original['id']
    assert run['snapshot']==original
    assert operation['source_snapshot']==original


def test_same_request_id_is_idempotent_and_conflicting_payload_rejected(relocation):
    state,store,run,payload=relocation
    one=reconfigure.start(state,payload,store.root,'migration')
    assert reconfigure.start(state,payload,store.root,'migration')==one
    with pytest.raises(AgentError,match='内容不同'):
        reconfigure.start(state,dict(payload,gpu_ids=[2]),store.root,'migration')
    assert len(state['reconfigurations'])==1


def test_one_signal_then_resume_same_run_ahead_of_large_queue(relocation,monkeypatch):
    state,store,run,payload=relocation
    signals=[]
    monkeypatch.setattr('ai_exp_remote.runner.stop_attempt',lambda ident:signals.append(ident))
    monkeypatch.setattr(reconfigure,'group_alive',lambda _:False)
    original_metrics=(Path(run['remote_path'])/'metrics.jsonl').read_bytes()
    reconfigure.start(state,payload,store.root,'migration')
    reconfigure.advance(state,store)
    reconfigure.advance(state,store)
    assert len(signals)==1
    assert run['status']=='stopping'
    run.update(status='stopped',exit={'exit_code':-signal.SIGTERM})
    reconfigure.advance(state,store)
    assert state['queue']==['run','large']
    assert run['status']=='queued'
    assert run['requested_gpu_ids']==[3]
    assert run['parameters']['runtime']['gpu_count']==1
    assert (Path(run['remote_path'])/'metrics.jsonl').read_bytes()==original_metrics
    assert state['reconfigurations']['migration']['phase']=='queued'
    run.update(attempt_id='new',status='running',gpu_ids=[3],identity={'pid':456})
    reconfigure.advance(state,store)
    result=reconfigure.status(state,'migration')
    assert result['phase']=='ready' and result['target_attempt_id']=='new'
    assert 'reconfigure_operation_id' not in run


def test_waits_for_all_process_group_members(relocation,monkeypatch):
    state,store,run,payload=relocation
    monkeypatch.setattr('ai_exp_remote.runner.stop_attempt',lambda _:None)
    monkeypatch.setattr(reconfigure,'group_alive',lambda _:True)
    reconfigure.start(state,payload,store.root,'migration')
    reconfigure.advance(state,store)
    run.update(status='stopped',exit={'exit_code':0})
    reconfigure.advance(state,store)
    assert state['reconfigurations']['migration']['phase']=='stopping'
    assert state['queue']==['large']


def test_completion_before_signal_does_not_restart(relocation,monkeypatch):
    state,store,run,payload=relocation
    signals=[]
    monkeypatch.setattr('ai_exp_remote.runner.stop_attempt',lambda _:signals.append(True))
    reconfigure.start(state,payload,store.root,'migration')
    run['status']='completed'
    reconfigure.advance(state,store)
    assert reconfigure.status(state,'migration')['phase']=='source_completed'
    assert not signals


def test_stop_timeout_never_escalates_to_kill(relocation,monkeypatch):
    state,store,run,payload=relocation
    signals=[]
    monkeypatch.setattr('ai_exp_remote.runner.stop_attempt',lambda _:signals.append(True))
    reconfigure.start(state,payload,store.root,'migration')
    reconfigure.advance(state,store)
    state['reconfigurations']['migration']['signal_at']-=901
    reconfigure.advance(state,store)
    assert reconfigure.status(state,'migration')['phase']=='failed'
    assert len(signals)==1
    assert run['reconfigure_operation_id']=='migration'
    assert state['queue']==['large']


def test_explicit_gpu_ids_use_requested_order_and_never_fall_back():
    run=dict(run_id='r',gpu_count=2,requested_gpu_ids=[5,3])
    assert schedule_head([run],[2,3,4,5],False)==dict(run_id='r',gpu_ids=[5,3])
    assert schedule_head([run],[0,1,2,3,4],False) is None


def test_invalid_recovery_declaration_rejected():
    with pytest.raises(AgentError):
        validate_profile(dict(command=['python','train.py'],reconfigure={'restart':True,'validator':['{unknown}']}))


def test_wait_returns_persisted_terminal_result_without_mutation(relocation):
    state,store,run,payload=relocation
    reconfigure.start(state,payload,store.root,'migration')
    state['reconfigurations']['migration']['phase']='ready'
    with store.transaction() as saved:
        saved.update(state)
    before=(store.root/'state.json').read_bytes()
    assert reconfigure.wait(store.root,{'operation_id':'migration','timeout_s':.01})['phase']=='ready'
    assert (store.root/'state.json').read_bytes()==before


def test_refresh_code_failed_preflight_can_retry_same_request(relocation,monkeypatch):
    state,store,run,payload=relocation
    original=reconfigure._verify
    monkeypatch.setattr(reconfigure,'_verify',lambda *a,**k: (_ for _ in ()).throw(AgentError('TEST','invalid')))
    with pytest.raises(AgentError):
        reconfigure.start(state,dict(payload,refresh_code=True),store.root,'migration')
    assert not (store.root.parent/'reconfigurations'/'migration'/'code').exists()
    monkeypatch.setattr(reconfigure,'_verify',original)
    assert reconfigure.start(state,dict(payload,refresh_code=True),store.root,'migration')['phase']=='stopping'


def test_crash_after_snapshot_before_state_can_reuse_frozen_snapshot(relocation):
    state,store,run,payload=relocation
    request=dict(payload,refresh_code=True)
    result,candidate,*_=reconfigure.preview(state,request,store.root,'migration')
    frozen=candidate['snapshot']['id']
    (Path(run['project']['path'])/'later.py').write_text('changed=1\n')
    reconfigure.start(state,request,store.root,'migration')
    assert state['reconfigurations']['migration']['candidate']['snapshot']['id']==frozen


def test_json_validation_never_writes_active_attempt(relocation):
    state,store,run,payload=relocation
    attempt=store.root/'attempts'/'old';attempt.mkdir(parents=True)
    (attempt/'parameters.json').write_text('original-active-config')
    run['attempt_dir']=str(attempt)
    run['schema']['integration'].update(parameter_style='json',command=['{python}','-c','pass','{parameter_file}'])
    reconfigure.preview(state,payload,store.root)
    assert (attempt/'parameters.json').read_text()=='original-active-config'


def test_custom_recovery_code_is_frozen(relocation):
    state,store,run,payload=relocation
    request=dict(payload,recovery=run['schema']['integration']['reconfigure'],recovery_project=run['project'])
    reconfigure.start(state,request,store.root,'migration')
    operation=state['reconfigurations']['migration']
    path=Path(operation['recovery_project']['path'])
    assert path!=Path(run['project']['path'])
    (Path(run['project']['path'])/'verify.py').write_text('raise RuntimeError("changed")')
    assert reconfigure._verify(operation['candidate'],operation['recovery'],operation['recovery_project'],'validate')['compatible']


def test_strict_checkpoint_pinned_before_any_stop(relocation,monkeypatch):
    from ai_exp_remote import resume
    state,store,run,payload=relocation
    run['schema']['integration'].pop('reconfigure')
    run['schema']['integration']['resume']={'flag':'--resume','validator':['python','verify.py'],'checkpoint':'latest.pt'}
    source=Path(run['remote_path'])/'latest.pt';source.write_bytes(b'complete-state')
    def verified(candidate,checkpoint_path=None):
        path=Path(checkpoint_path) if checkpoint_path else source
        return dict(path=str(path),identity=resume.checkpoint_identity(path),compatible=True,step=3,tokens_seen=300,
                    training={},runtime={'gpu_count':1})
    monkeypatch.setattr(resume,'validate',verified)
    result=reconfigure.start(state,payload,store.root,'migration')
    assert Path(result['fallback_checkpoint']).read_bytes()==b'complete-state'
    assert run['status']=='running'
    assert state['reconfigurations']['migration']['signal_sent'] is False


def test_scheduler_reserves_relocation_target_and_prioritizes_recovery(relocation,monkeypatch):
    from ai_exp_remote import runtime
    state,store,run,payload=relocation
    reconfigure.start(state,payload,store.root,'migration')
    operation=state['reconfigurations']['migration']
    operation['phase']='queued'
    run.update(status='queued',requested_gpu_ids=[3])
    large=copy.deepcopy(run)
    large.update(id='large',run_id='large',gpu_count=4,gpu_ids=[],remote_path=str(store.root.parent/'large'))
    large.pop('reconfigure_operation_id');large.pop('requested_gpu_ids')
    state['runs']['large']=large
    state['queue']=['large','run']
    with store.transaction() as saved:saved.update(state)
    monkeypatch.setattr(reconfigure,'advance',lambda *_:None)
    monkeypatch.setattr(runtime,'gpu_status',lambda:[dict(index=i,available=True) for i in [3,4,5,6,7]])
    monkeypatch.setattr(runtime,'build_launch',lambda *_:{'argv':['true'],'env':{},'cwd':'/tmp'})
    monkeypatch.setattr(runtime,'register_manifest',lambda *_:None)
    monkeypatch.setattr(runtime.subprocess,'Popen',lambda *_a,**_k:None)
    runtime.tick(store)
    with store.transaction(write=False) as saved:
        assert saved['runs']['run']['gpu_ids']==[3]
        assert saved['runs']['large']['gpu_ids']==[4,5,6,7]
        assert saved['queue']==[]
        assert saved['runs']['run']['status']=='starting'


def test_removed_recovery_queue_fails_instead_of_hanging(relocation):
    state,store,run,payload=relocation
    reconfigure.start(state,payload,store.root,'migration')
    state['reconfigurations']['migration']['phase']='queued'
    run['status']='stopped'
    reconfigure.advance(state,store)
    assert reconfigure.status(state,'migration')['phase']=='failed'


def test_rpc_retry_returns_current_reconfiguration_without_restarting(relocation):
    from ai_exp_remote.rpc import handle
    state,store,run,payload=relocation
    with store.transaction() as saved:
        saved.update(state)
    request=dict(version=1,request_id='migration',operation='run_reconfigure',payload=payload)
    assert handle(request,store.root,start_daemon=False)['phase']=='stopping'
    with store.transaction() as saved:
        saved['reconfigurations']['migration'].update(phase='ready',target_attempt_id='new')
        saved['runs']['run']['attempt_id']='new'
        saved['runs']['run']['attempts'].append(dict(attempt_id='new',source_index=1))
    result=handle(request,store.root,start_daemon=False)
    assert result['phase']=='ready' and result['target_attempt_id']=='new'
    with store.transaction(write=False) as saved:
        assert len(saved['runs']['run']['attempts'])==2
        assert len(saved['reconfigurations'])==1


@pytest.mark.parametrize('status',['starting','running','stopping'])
def test_active_relocated_run_log_uses_current_attempt_by_default(relocation,status):
    from ai_exp_remote.rpc import handle
    state,store,run,payload=relocation
    output=Path(run['remote_path'])
    (output/'train.log').write_text('old attempt output\n')
    attempt=store.root/'attempts'/'new';attempt.mkdir(parents=True)
    (attempt/'launch.log').write_text('new attempt output\n')
    run.update(status=status,attempt_id='new',attempt_dir=str(attempt))
    run['attempts'].append(dict(attempt_id='new',source_index=1))
    with store.transaction() as saved:saved.update(state)
    request=dict(version=1,request_id='read',operation='read_log',payload={'run_id':'run'})
    assert handle(request,store.root,start_daemon=False)['content']=='new attempt output\n'
    request['payload']['name']='train.log'
    assert handle(request,store.root,start_daemon=False)['content']=='old attempt output\n'


@pytest.mark.parametrize('status',['completed','stopped','paused'])
def test_terminal_relocated_run_log_keeps_existing_selection(relocation,status):
    from ai_exp_remote.rpc import handle
    state,store,run,payload=relocation
    (Path(run['remote_path'])/'train.log').write_text('saved terminal output\n')
    attempt=store.root/'attempts'/'new';attempt.mkdir(parents=True)
    (attempt/'launch.log').write_text('attempt output\n')
    run.update(status=status,attempt_id='new',attempt_dir=str(attempt))
    run['attempts'].append(dict(attempt_id='new',source_index=1))
    with store.transaction() as saved:saved.update(state)
    request=dict(version=1,request_id='read',operation='read_log',payload={'run_id':'run'})
    assert handle(request,store.root,start_daemon=False)['content']=='saved terminal output\n'
