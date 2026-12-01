from fastapi import HTTPException
from test_monitor_snapshot import service,response


def monitor_rows(service):
    endpoint=next(r.endpoint for r in service.create_router().routes if r.path=='/api/runs' and 'GET' in r.methods)
    return endpoint()


def test_old_active_cache_is_not_a_live_run_in_new_inventory(service,monkeypatch):
    service.store.put('runs','old-active',{'id':'old-active','status':'running','remote_path':'/old/runs/old-active'})
    service.store.put('runs','old-finished',{'id':'old-finished','status':'completed','remote_path':'/old/runs/old-finished'})
    monkeypatch.setattr('ai_exp_app.runs.service.remote',lambda *_:response())
    service.monitor_snapshot()
    ids={r['id'] for r in monitor_rows(service)}
    assert 'active' in ids and 'queued' in ids and 'old-finished' in ids
    assert 'old-active' not in ids
    assert service.store.get('runs','old-active')['status']=='running'

    def offline(*_):raise HTTPException(502,'offline')
    monkeypatch.setattr('ai_exp_app.runs.service.remote',offline)
    service.refresh(force=True)
    assert {r['id'] for r in monitor_rows(service)}==ids
    from ai_exp_app.runs.service import RunService
    restarted=RunService(service.store)
    assert {r['id'] for r in monitor_rows(restarted)}==ids


def test_unverified_inventory_does_not_hide_cached_runs(service):
    service.store.put('runs','cached',{'id':'cached','status':'running'})
    assert [r['id'] for r in monitor_rows(service)]==['cached']
