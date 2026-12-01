import json
import os
from unittest.mock import patch
from subprocess import CompletedProcess

from fastapi.testclient import TestClient

from ai_exp_app import machines
from ai_exp_app.app import create_app
from ai_exp_app.config import Config


def test_machine_target_and_smi(tmp_path, monkeypatch):
    cfg = Config(tmp_path, tmp_path / 'cache')
    second = tmp_path / 'second'
    row = dict(data_dir=str(second), port=18766, cache_root=str(second/'cache'), config_file=str(second/'config.json'))
    (tmp_path/'machines.json').write_text(json.dumps({'second': row}))
    with patch.dict(os.environ):
        machines.select_cli(cfg, 'second')
        active = Config.load()
    assert active.data_dir == second and active.port == row['port']
    active.save_local_settings({'ssh_alias': 'second'})
    def fake(argv, **kwargs):
        assert argv[1:] == ['second','-o','ConnectTimeout=8','nvidia-smi']
        return CompletedProcess(argv, 0, 'GPU table', '')
    monkeypatch.setattr(machines.subprocess, 'run', fake)
    assert machines.smi(active)['output'] == 'GPU table'


def test_routing(tmp_path, monkeypatch):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path))
    cfg = Config.load()
    row = dict(data_dir=str(tmp_path/'secondary'), port=18766, cache_root=str(tmp_path/'cache'), config_file=str(tmp_path/'alt.json'))
    (tmp_path/'machines.json').write_text(json.dumps({'second': row}))
    client = TestClient(create_app(tmp_path))
    client.get('/')
    seen = []
    def fake(selected, method, path, body):
        seen.append((selected.port, method, path, body))
        return {'ok':True}
    monkeypatch.setattr(machines, 'forward', fake)
    hdr = {'origin':'http://testserver'}
    assert client.post('/api/machines/second/api/monitor/smi?x=1',json={},headers=hdr).status_code == 200
    assert seen == [(18766, 'POST', '/api/monitor/smi?x=1', b'{}')]
    assert client.post('/api/machines/second/api/desktop/shutdown',json={},headers=hdr).status_code == 404
    assert client.get('/api/machines/unknown/api/projects').status_code == 422


def test_dynamic_machine_crud_mode_and_cross_machine_views(tmp_path, monkeypatch):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path))
    cfg = Config.load()
    cfg.save_local_settings({'ssh_alias': 'gpu-main', 'remote_runs_root': '/data/runs'})
    app = create_app(tmp_path)
    client = TestClient(app)
    client.get('/')
    hdr = {'origin': 'http://testserver'}

    # Initially single implicit workspace; adding a new server auto-registers primary + new machine.
    initial = client.get('/api/machines').json()
    assert initial['names'] == []
    assert len(initial['items']) == 1 and initial['items'][0]['is_primary']

    created = client.put('/api/machines/gpu-b', json={
        'label': 'Cluster B',
        'note': '/nvme/work only',
        'local_settings': {'ssh_alias': 'gpu-b', 'remote_runs_root': '/nvme/work/runs'},
    }, headers=hdr)
    assert created.status_code == 200
    detail = created.json()
    assert detail['name'] == 'gpu-b' and detail['configured'] is True
    assert detail['port'] == cfg.port + 1
    assert detail['note'] == '/nvme/work only'

    listed = client.get('/api/machines').json()
    assert listed['names'] == ['gpu-main', 'gpu-b']
    assert listed['primary'] == 'gpu-main'

    # Primary workspace cannot be deleted; secondary can be removed safely while keeping files.
    assert client.request('DELETE', '/api/machines/gpu-main', json={}, headers=hdr).status_code == 409

    # Cross-machine history comparison & fleet notifications work offline from local SQLite stores.
    from ai_exp_app.db import Store
    from ai_exp_app.history.importer import import_history
    sec_dir = tmp_path / 'machines' / 'gpu-b'
    sec_store = Store(sec_dir / 'app.sqlite3')
    run_src = tmp_path / 'sample-run'
    run_src.mkdir()
    (run_src / 'metrics.jsonl').write_text('{"tokens": 1000, "val_ppl": 12.5}\n{"tokens": 2000, "val_ppl": 10.0}\n')
    h = import_history(sec_store, {'kind': 'local', 'path': str(run_src)}, sec_dir / 'gpu_downloads', name='ExpB')
    sec_store.put('notifications', 'n1', {'id': 'n1', 'title': '完成', 'body': 'ExpB done', 'read': False, 'created_at': 10})

    fleet_hist = client.get('/api/fleet/history').json()
    assert any(item['id'] == f"gpu-b:{h['id']}" and item['machine'] == 'gpu-b' for item in fleet_hist)

    series = client.post('/api/analysis/series', json={
        'history_ids': [f"gpu-b:{h['id']}"],
        'metric': 'val_ppl',
        'x_axis': 'tokens',
    }, headers=hdr).json()
    assert len(series['series']) == 1
    assert series['series'][0]['name'] == '[gpu-b] ExpB'

    notices = client.get('/api/fleet/notifications').json()
    assert len(notices) == 1 and notices[0]['machine'] == 'gpu-b'
    assert client.post('/api/fleet/notifications/read', json={'id': 'gpu-b:n1'}, headers=hdr).status_code == 200
    assert client.get('/api/fleet/notifications').json()[0]['read'] is True

    # Mode switching persists across reads.
    mode_resp = client.put('/api/workbench/mode', json={'current': 'pretrain'}, headers=hdr)
    assert mode_resp.status_code == 200 and mode_resp.json()['current'] == 'pretrain'
    assert client.get('/api/workbench/mode').json()['current'] == 'pretrain'

    # Batch cleanup of finished monitor runs keeps active runs untouched.
    main_store = app.state.store
    main_store.put('runs', 'r-done', {'id': 'r-done', 'display_name': 'done', 'status': 'completed'})
    main_store.put('runs', 'r-live', {'id': 'r-live', 'display_name': 'live', 'status': 'running'})
    cleared = client.post('/api/runs/remove-finished', json={'confirmed': True}, headers=hdr).json()
    assert cleared['removed_ids'] == ['r-done']
    assert main_store.get('runs', 'r-done')['monitor_hidden'] is True
    assert not main_store.get('runs', 'r-live').get('monitor_hidden')

    removed = client.request('DELETE', '/api/machines/gpu-b', json={}, headers=hdr)
    assert removed.status_code == 200 and removed.json()['names'] == ['gpu-main']
    assert (sec_dir / 'app.sqlite3').exists()
