from fastapi import FastAPI
from fastapi.testclient import TestClient
from ai_exp_app.db import Store
from ai_exp_app.history.api import create_router
from ai_exp_app.history.repository import ordered_history
from ai_exp_app.workspace_sync import SyncEngine


def add(store, identity, visibility='visible'):
    store.put('history', identity, {'id':identity, 'name':identity, 'visibility':visibility,
        'source':{'kind':'remote','path':'/runs/'+identity},'cache_dir':'/nonexistent/'+identity})


def test_reverse_once_new_entries_prepend_and_manual_order_survives_reopen(tmp_path):
    path = tmp_path/'db.sqlite'
    store = Store(path)
    for identity in ['old', 'middle', 'new']:add(store, identity)
    ids = lambda: [r['id'] for r in ordered_history(store)]
    assert ids() == ['new', 'middle', 'old']
    app = FastAPI(); app.include_router(create_router(store, tmp_path/'cache'))
    client = TestClient(app)
    assert client.post('/api/history/order', json={'ids':['middle','old','new']}).status_code == 200
    assert [r['id'] for r in ordered_history(Store(path))] == ['middle','old','new']
    add(store, 'latest')
    assert ids() == ['latest','middle','old','new']
    assert client.post('/api/history/order', json={'ids':['middle','old','new']}).status_code == 409
    assert ids() == ['latest','middle','old','new']
    add(store, 'old', 'removed')
    assert ids() == ['latest','middle','new']
    add(store, 'old')
    assert ids() == ['old','latest','middle','new']


def test_order_sync_uses_source_paths_across_different_device_ids(tmp_path):
    a, b = Store(tmp_path/'a.sqlite'), Store(tmp_path/'b.sqlite')
    for identity in ['one','two']:add(a, identity)
    for identity, source in [('different-1','one'),('different-2','two')]:
        b.put('history',identity,{'id':identity,'name':source,'source':{'kind':'remote','path':'/runs/'+source},'cache_dir':'/cache/'+identity})
    first = SyncEngine(a); second = SyncEngine(b)
    ordered_history(a)
    assert not second.reconcile(first.exchange)['conflicts']
    assert [r['id'] for r in ordered_history(b)] == ['different-2','different-1']
    b.put('preferences','history_order',{'keys':['remote:/runs/one','remote:/runs/two']})
    assert not second.reconcile(first.exchange)['conflicts']
    assert [r['id'] for r in ordered_history(a)] == ['one','two']


def test_migrated_local_copy_can_keep_its_original_order_identity(tmp_path):
    store = Store(tmp_path/'local.sqlite')
    store.put('history','copy',{'id':'copy','order_id':'original','source':{'kind':'local'}})
    store.put('preferences','history_order',{'keys':['local:original']})
    assert ordered_history(store)[0]['id'] == 'copy'
    assert store.get('preferences','history_order')['keys'] == ['local:original']
