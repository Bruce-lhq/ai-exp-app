import pytest
from ai_exp_remote.scheduler import schedule_head,choose_gpus

def test_fifo_blocks_small_follower():
    assert schedule_head([dict(run_id='a',gpu_count=4),dict(run_id='b',gpu_count=2)],[0,1],False) is None

def test_lowest_free_devices():
    assert schedule_head([dict(run_id='a',gpu_count=2)],[4,1,3],False)==dict(run_id='a',gpu_ids=[3,4])
    assert schedule_head([dict(run_id='a',gpu_count=2)],[1,2],True) is None

@pytest.mark.parametrize('count,available,expected',[
    (2,[0,2],None),
    (2,[4,7],None),
    (4,[0,1,3,4,6,7],None),
    (4,[7,4,6,5],[4,5,6,7]),
    (2,[7,6,3,2],[2,3]),
    (2,[2,2,0],None),
    (1,[7,2,4],[2]),
])
def test_requires_contiguous_devices(count,available,expected):
    assert choose_gpus(count,available)==expected

def test_fragmented_devices_keep_head_and_follower_waiting():
    queue=[dict(run_id='a',gpu_count=2),dict(run_id='b',gpu_count=1)]
    assert schedule_head(queue,[0,2],False) is None
    assert schedule_head(queue,[0,1,2],False)==dict(run_id='a',gpu_ids=[0,1])

def test_immediate_start_rejects_fragmented_devices(monkeypatch):
    from ai_exp_remote.rpc import check_start
    from ai_exp_remote.state import AgentError
    monkeypatch.setattr('ai_exp_remote.rpc.gpu_status',lambda:[dict(index=i,available=True) for i in [0,2]])
    with pytest.raises(AgentError) as exc:
        check_start(dict(paused=False,queue=[],runs={}), 'start', 2)
    assert exc.value.code=='RESOURCE_UNAVAILABLE'

def test_invalid_count():
    with pytest.raises(ValueError):choose_gpus(0,[1])
