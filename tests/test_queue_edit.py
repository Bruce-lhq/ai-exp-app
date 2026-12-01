import copy
import sys
import uuid
import pytest
from ai_exp_remote.rpc import handle
from ai_exp_remote.state import AgentError, Store
from ai_exp_remote.scheduler import schedule_head


def request(root, operation, **payload):
    return handle(dict(version=1,request_id=uuid.uuid4().hex,operation=operation,payload=payload),root,False)


@pytest.fixture
def queue(tmp_path):
    source=tmp_path/'source';source.mkdir()
    (source/'train.py').write_text('import argparse\ndef build_parser():\n p=argparse.ArgumentParser()\n p.add_argument("--lr",type=float,default=.1)\n p.add_argument("--run-dir")\n p.add_argument("--data-root")\n return p\n')
    root=tmp_path/'state'
    for identity in ('a','b','c'):
        request(root,'submit',run_id=identity,project_id='p',display_name=identity,mode='queue',
            project=dict(path=str(source),python=sys.executable,runs_root=str(tmp_path/'runs'),data_root='.'),
            parameters=dict(training={'lr':.2},runtime={'gpu_count':1}))
    return root,source


def test_edit_blocks_only_at_head_and_keeps_snapshot_identity_and_order(queue):
    root,source=queue
    before=copy.deepcopy(request(root,'queue_edit_begin',run_id='b',owner='mac'))
    rows=Store(root)
    with rows.transaction() as state:
        assert schedule_head([state['runs'][k] for k in state['queue']],[0,1],False)['run_id']=='a'
        assert schedule_head([state['runs']['b'],state['runs']['c']],[0,1],False) is None
    (source/'train.py').write_text('changed source, must not be read')
    edit=before['edit'];draft=dict(display_name='  new name  ',parameters=dict(training={'lr':.7},runtime={'gpu_count':2}))
    saved=request(root,'queue_edit_save',run_id='b',owner='mac',token=edit['token'],revision=0,draft=draft)
    assert saved['display_name']=='new name' and saved['resolved_parameters']['lr']==.7 and saved['gpu_count']==2
    assert saved['snapshot']==before['snapshot'] and saved['remote_path']==before['remote_path'] and 'edit' not in saved
    with rows.transaction() as state:
        assert state['queue']==['a','b','c']
        assert schedule_head([state['runs']['b']],[0,1],False)['gpu_ids']==[0,1]


def test_persist_draft_conflicts_and_cancel_restore_original(queue):
    root,_=queue;run=request(root,'queue_edit_begin',run_id='a',owner='mac');edit=run['edit']
    with pytest.raises(AgentError,match='另一设备'):request(root,'queue_edit_begin',run_id='a',owner='phone')
    draft=dict(display_name='draft',parameters=dict(training={'lr':.4},runtime={'gpu_count':2}),inputs={'lr':'invalid'})
    result=request(root,'queue_edit_draft',run_id='a',owner='mac',token=edit['token'],revision=0,draft=draft)
    assert result['revision']==1
    restored=request(root,'queue_edit_begin',run_id='a',owner='mac')
    assert restored['edit']['draft']==draft and restored['parameters']==run['parameters']
    with pytest.raises(AgentError,match='草稿已更新'):request(root,'queue_edit_save',run_id='a',owner='mac',token=edit['token'],revision=0,draft=draft)
    with pytest.raises(AgentError,match='需要确认'):request(root,'queue_edit_cancel',run_id='a',owner='phone')
    cancelled=request(root,'queue_edit_cancel',run_id='a',owner='phone',confirmed=True)
    assert 'edit' not in cancelled and cancelled['parameters']==run['parameters'] and cancelled['display_name']=='a'
    with pytest.raises(AgentError,match='编辑已被取消'):request(root,'queue_edit_draft',run_id='a',owner='mac',token=edit['token'],revision=1,draft=draft)


def test_failed_validation_and_started_race_leave_original_unchanged(queue):
    root,_=queue;run=request(root,'queue_edit_begin',run_id='a',owner='mac');edit=run['edit']
    bad=dict(display_name='new',parameters=dict(training={'lr':'wrong'},runtime={'gpu_count':1}))
    with pytest.raises(AgentError):request(root,'queue_edit_save',run_id='a',owner='mac',token=edit['token'],revision=0,draft=bad)
    with Store(root).transaction() as state:
        assert state['runs']['a']['parameters']==run['parameters'] and state['runs']['a']['edit']['revision']==0
        state['runs']['a'].pop('edit');state['runs']['a']['status']='starting';state['queue'].remove('a')
    with pytest.raises(AgentError,match='已启动'):request(root,'queue_edit_begin',run_id='a',owner='mac')


def test_edit_rechecks_strict_resume(queue,monkeypatch):
    root,_=queue
    with Store(root).transaction() as state:state['runs']['a']['resume_path']='pinned.pt'
    run=request(root,'queue_edit_begin',run_id='a',owner='mac');edit=run['edit']
    def reject(*args):raise AgentError('CHECKPOINT_INVALID','strict rejected')
    monkeypatch.setattr('ai_exp_remote.rpc.validate_checkpoint',reject)
    with pytest.raises(AgentError,match='strict rejected'):
        request(root,'queue_edit_save',run_id='a',owner='mac',token=edit['token'],revision=0,draft=edit['draft'])
    with Store(root).transaction() as state:assert 'edit' in state['runs']['a']


def test_runtime_launches_preceding_task_then_waits_at_edit_hold(queue, monkeypatch):
    from ai_exp_remote import runtime
    root,_=queue
    request(root,'queue_edit_begin',run_id='b',owner='mac')
    launched=[]
    monkeypatch.setattr(runtime,'gpu_status',lambda:[{'index':i,'available':True} for i in range(4)])
    monkeypatch.setattr(runtime.subprocess,'Popen',lambda argv,**kw:launched.append(argv))
    monkeypatch.setattr(runtime,'register_manifest',lambda run:None)
    runtime.tick(Store(root))
    with Store(root).transaction() as state:
        assert state['queue']==['b','c']
        assert state['runs']['a']['status']=='starting'
        assert state['runs']['b']['status']==state['runs']['c']['status']=='queued'
    runtime.tick(Store(root))
    assert len(launched)==1
