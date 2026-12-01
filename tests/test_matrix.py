import copy
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app import cli
from ai_exp_app.analysis.matrix import router
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.history.importer import import_history


@pytest.fixture
def matrix(tmp_path):
    app = FastAPI()
    app.include_router(router(Store(tmp_path / 'app.sqlite3'), Config(tmp_path, tmp_path / 'cache')))
    dimensions = dict(task='task', model='model', scale='r8', param='base', lr=0.001)
    catalog = {
        'version': 1, 'tasks': [{'id': 'task', 'label': 'Task', 'orders': ['forward', 'reverse']}],
        'models': [{'id': 'model', 'label': 'Model'}], 'scales': ['r8'],
        'records': [{**dimensions, 'split': 'test', 'order': 'forward', 'seed': 42,
                     'metrics': {'AA': 0, 'BWT': -1.25}, 'source': 'run-42/results-test.json'}],
        'defaults': [{**dimensions, 'preferred': True}],
        'metric_notes': {'BWT': 'Backward transfer'},
    }
    return TestClient(app), catalog


def test_cli_import_and_show_same_snapshot(matrix, monkeypatch, tmp_path, capsys):
    client, catalog = matrix

    class LocalClient:
        def post(self, path, body):
            return client.post(path, json=body).json()

        def get(self, path):
            return client.get(path).json()

    monkeypatch.setattr(cli, 'client_for', lambda *_: LocalClient())
    assert client.get('/api/matrix').json()['records'] == []
    source = tmp_path / 'snapshot.json'
    source.write_text(json.dumps(catalog))
    assert cli.main(['matrix', 'import', str(source)]) == 0
    assert json.loads(capsys.readouterr().out) == {'records': 1, 'defaults': 1}
    assert cli.main(['matrix', 'show']) == 0
    assert json.loads(capsys.readouterr().out) == catalog
    monkeypatch.setattr('ai_exp_app.machines.target', lambda config, name: config)
    assert cli.main(['--machine', 'a100', 'matrix', 'show']) == 0
    assert json.loads(capsys.readouterr().out) == catalog


@pytest.mark.parametrize('change', [
    lambda d: d['records'].append({**d['records'][0], 'source': 'second-run'}),
    lambda d: d['records'][0].update(order='order-3'),
    lambda d: d['records'][0].update(model='unknown'),
    lambda d: d['records'][0].update(seed=42.1),
    lambda d: d['records'][0].update(metrics={'AA': True}),
    lambda d: d['records'][0].update(lr=0),
    lambda d: d['models'].append(d['models'][0]),
    lambda d: d['defaults'].append({**d['defaults'][0], 'lr': 0.02}),
    lambda d: d['defaults'].append({**d['defaults'][0], 'param': 'second'}),
    lambda d: d['defaults'][0].update(scale='unknown'),
])
def test_invalid_import_preserves_previous_catalog(matrix, change):
    client, catalog = matrix
    assert client.post('/api/matrix', json=catalog).status_code == 200
    invalid = copy.deepcopy(catalog)
    change(invalid)
    assert client.post('/api/matrix', json=invalid).status_code == 422
    assert client.get('/api/matrix').json() == catalog


def test_history_matrix_from_another_workspace_is_cached_and_conflicts_stay_empty(matrix, tmp_path):
    client, catalog = matrix
    catalog['records'][0]['metrics']['FT'] = 78.2
    client.post('/api/matrix', json=catalog).raise_for_status()
    machine = tmp_path / 'gpu2'
    cache = machine / 'cache'
    store = Store(machine / 'app.sqlite3')
    (tmp_path / 'machines.json').write_text(json.dumps({'gpu2': {
        'data_dir': str(machine), 'cache_root': str(cache), 'port': 8766,
        'config_file': str(machine / 'config.json')}}))
    source = tmp_path / 'source'
    source.mkdir()
    second = copy.deepcopy(catalog)
    second['records'][0].update(source='gpu2/retry', lr=0.0010000000000000002,
                                metrics={'AA': 10, 'BWT': -1.25, 'FT': 78.19999999999999})
    second['defaults'][0]['lr'] = 0.0010000000000000002
    second['records'].append({**second['records'][0], 'seed': 43})
    file = source / 'matrix.json'
    file.write_text(json.dumps(second))
    history = import_history(store, {'kind': 'local', 'path': str(source)}, cache)
    file.unlink()
    merged = client.get('/api/matrix').json()
    assert 'matrix.json' in history['files']
    assert merged['records'][0]['metrics'] == {'BWT': -1.25, 'FT': 78.2}
    assert merged['records'][1]['metrics'] == second['records'][1]['metrics']
    assert len(merged['records']) == 2
    assert len(merged['defaults']) == 1
    assert '分数冲突' in merged['warnings'][0]
    store.put('history', history['id'], {**history, 'visibility': 'removed'})
    assert client.get('/api/matrix').json() == catalog


@pytest.mark.parametrize('kind', ['local', 'remote'])
def test_invalid_and_oversize_history_sources_do_not_replace_valid_scores(matrix, tmp_path, monkeypatch, kind):
    from ai_exp_app.history import sync
    from ai_exp_remote import files
    monkeypatch.setattr(sync, 'rpc', lambda alias, operation, payload: files.sync_files(payload))
    client, catalog = matrix
    client.post('/api/matrix', json=catalog).raise_for_status()
    store = Store(tmp_path / 'app.sqlite3')
    source = tmp_path / 'source'
    source.mkdir()
    file = source / 'matrix.json'
    file.write_text('{"version":')
    history = import_history(store, {'kind': kind, 'path': str(source)}, tmp_path / 'cache')
    merged = client.get('/api/matrix').json()
    assert merged['records'] == catalog['records']
    assert history['id'] in merged['warnings'][0]
    file.write_bytes(b'x' * (2 * 1024 * 1024 + 1))
    history = import_history(store, {'kind': kind, 'path': str(source)}, tmp_path / 'cache')
    assert 'matrix.json' not in history['files']
    assert any('2 MiB' in note for note in history['warnings'])
    assert client.get('/api/matrix').json() == catalog


def binding(catalog, run_id='run', **extra):
    record = catalog['records'][0]
    return {**{k:record[k] for k in ('task', 'model', 'scale', 'param', 'split', 'seed', 'order')},
            'machine':'worker', 'run_id':run_id, **extra}


def test_bindings_preserve_the_last_native_state_while_offline_or_stale(matrix, tmp_path, monkeypatch):
    import time
    from ai_exp_app.runs.service import RunService

    client, catalog = matrix
    worker = tmp_path / 'gpu'
    worker.mkdir()
    local = worker / 'local.json'
    local.write_text(json.dumps({'ssh_alias':'native-gpu'}))
    profile = Config(worker, worker / 'cache', config_file=local)
    (tmp_path / 'machines.json').write_text(json.dumps({'worker': {
        'data_dir':str(worker), 'port':8766, 'cache_root':str(profile.cache_root), 'config_file':str(local)}}))
    store = Store(worker / 'app.sqlite3')
    store.config = profile
    store.put('projects', 'p', {'id':'p', 'ssh_alias':'native-gpu'})
    service = RunService(store)
    clock = [1000.]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    names = ['queued', 'running', 'failed', 'completed', 'stopped']
    current = names[:]
    def remote(*args):
        return {'runs':[{'id':r,'status':s,'project_id':'p'} for r,s in zip(names, current)]}
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    catalog['activity'] = [binding(catalog,r,status='running',checked_at=clock[0]) for r in names]
    catalog['activity'] += [binding(catalog,'missing',status='queued'), binding(catalog,'unknown-host',machine='absent')]
    catalog['activity'] += [binding(catalog,'running',lr=.002,slot='waiting',observed_at=clock[0]),
                            binding(catalog,'running',lr=.003,slot='current',observed_at=clock[0]-125)]
    reason = dict(task='task',model='model',scale='r8',reason='Insufficient dimension')
    catalog['unavailable'] = [reason]
    client.post('/api/matrix', json=catalog).raise_for_status()
    def statuses():
        result = client.get('/api/matrix').json()
        assert result['unavailable'] == [reason]
        return [r['status'] for r in result['activity']]
    assert statuses() == ['unknown'] * 9
    service.refresh()
    assert not store.get('system', 'monitor_snapshot')
    assert statuses() == [*names,'unknown','unknown','queued','running']
    assert client.get('/api/matrix').json()['activity'][-1]['stale']
    clock[0] += 40
    assert statuses()[1] == 'running'
    clock[0] += 81
    assert statuses()[1] == 'running' and client.get('/api/matrix').json()['activity'][1]['stale']
    current[1] = 'failed'
    service.refresh()
    assert statuses() == ['queued','failed','failed','completed','stopped','unknown','unknown','failed','failed']
    # Imported/catalog state is never enough, even when the last healthy sample was recent.
    def offline(*args):
        raise RuntimeError('offline')
    monkeypatch.setattr('ai_exp_app.runs.service.remote', offline)
    service.refresh()
    assert statuses()[1] == 'failed'
    assert client.get('/api/matrix').json()['activity'][1]['stale']
    # Reopen the workbench and its DB to prove the displayed state survives a restart.
    reopened = FastAPI()
    reopened.include_router(router(Store(tmp_path/'app.sqlite3'), Config(tmp_path,tmp_path/'cache')))
    restored = TestClient(reopened).get('/api/matrix').json()['activity'][1]
    assert (restored['status'], restored['checked_at'], restored['stale']) == ('failed', clock[0], True)
    # A different configured source with the same run IDs is also ineligible.
    monkeypatch.setattr('ai_exp_app.runs.service.remote', remote)
    service.refresh()
    local.write_text(json.dumps({'ssh_alias':'different-worker'}))
    assert statuses() == ['unknown'] * 9


@pytest.mark.parametrize('section,extra', [
    ('activity', {'lr':0}), ('activity', {'task':'wrong'}), ('activity', {'order':'wrong'}),
    ('activity', {'seed':24}), ('activity', {'slot':'past'}), ('activity', {'lane':'lane'}),
    ('activity', {'lane':'a', 'marker':'b', 'position':-1}), ('unavailable', {'scale':'wrong'}),
])
def test_bad_matrix_state_declarations_are_rejected(matrix, section, extra):
    client, catalog = matrix
    row = binding(catalog) if section == 'activity' else dict(task='task',model='model',scale='r8',reason='capacity')
    catalog[section] = [row | extra]
    assert client.post('/api/matrix', json=catalog).status_code == 422


def test_matrix_state_merge_and_live_group_resolution(matrix, tmp_path, monkeypatch):
    import time
    from ai_exp_app.analysis import matrix_lanes
    from ai_exp_app.analysis.matrix_sources import merge

    client, catalog = matrix
    now = time.time()
    binding1 = binding(catalog, 'job', lr=.001, slot='waiting', observed_at=now - 4)
    binding2 = binding(catalog, 'job', lr=.002, lane='x', marker='b', position=1)
    binding3 = binding(catalog, 'job', lr=.003, lane='x', marker='c', position=2)
    binding4 = binding(catalog, 'job', lr=.004, lane='y', marker='d', position=0)
    first = {**catalog, 'activity':[binding1, binding2],
             'unavailable':[dict(task='task',model='model',scale='r8',reason='capacity')]}
    second = {**catalog, 'activity':[binding1 | dict(slot='current', observed_at=now,
                                                     lane='x',marker='a',position=0),binding3,binding4],
              'unavailable':first['unavailable'] + [dict(task='task',model='model',scale='r8',param='p',reason='size')]}
    result = merge([('base',first),('history',second)], [])
    assert len(result['activity']) == 4 and result['activity'][0]['slot'] == 'current'
    assert len(result['unavailable']) == 2
    config = Config(tmp_path,tmp_path / 'cache',config_file=tmp_path / 'settings')
    config.config_file.write_text(json.dumps({'ssh_alias':'worker'}))
    store = Store(tmp_path / 'app.sqlite3')
    source = {k:config.local_settings[k] for k in ('ssh_alias','remote_root','remote_state_dir','connection_mode')}
    store.record_scheduler_check(source, now, {'job':'running'})
    store.put('runs','job',{'id':'job','remote_path':'/registered/run'})
    (tmp_path/'machines.json').write_text(json.dumps({'worker': {
        'data_dir':str(tmp_path), 'port':8765, 'cache_root':str(config.cache_root), 'config_file':str(config.config_file)}}))
    calls = []
    def log(profile, run_id):
        calls.append((profile.data_dir,run_id))
        return 'a start\nb start\n'
    monkeypatch.setattr(matrix_lanes, '_read', log)
    client.post('/api/matrix',json=result).raise_for_status()
    deadline=time.monotonic()+3
    while True:
        enriched = client.get('/api/matrix').json()
        if [r['status'] for r in enriched['activity']] == ['completed','running','queued','unknown']:
            break
        assert time.monotonic()<deadline
        time.sleep(.01)
    assert calls == [(tmp_path,'job')]
    assert client.get('/api/matrix').json()['activity'] == enriched['activity']
    assert calls == [(tmp_path,'job')]
    store.record_scheduler_check(source, now, {'job':'failed'})
    assert {r['status'] for r in client.get('/api/matrix').json()['activity']} == {'failed'}
    assert len(calls) == 1


def test_legacy_monitor_state_is_retained_on_offline_heartbeat(matrix, tmp_path):
    import time

    client, catalog = matrix
    config = Config(tmp_path, tmp_path/'cache')
    settings = config.local_settings
    source = {k:settings[k] for k in ('ssh_alias','remote_root','remote_state_dir','connection_mode')}
    store = Store(tmp_path/'app.sqlite3')
    now = time.time()
    store.put('system','monitor_snapshot',dict(source=source,snapshot_at=now,complete=True,connection={'connected':True},
                                                 runs=[{'id':'legacy','status':'running'}]))
    catalog['activity'] = [binding(catalog,'legacy',machine=settings['ssh_alias'])]
    client.post('/api/matrix',json=catalog).raise_for_status()
    assert client.get('/api/matrix').json()['activity'][0]['status'] == 'running'
    store.record_scheduler_check(source, now)
    saved = client.get('/api/matrix').json()['activity'][0]
    assert (saved['status'],saved['stale'],saved['checked_at']) == ('running', True, now)


def test_older_scheduler_sample_cannot_restore_a_previous_attempt():
    from ai_exp_app.analysis.matrix_activity import last_status
    row = {'slot':'current', 'observed_at':90}
    old = dict(status='running', checked_at=90, sample_at=100, attempt='a')
    new = dict(status='running',attempt_id='b',started_at=110)
    pending, _ = last_status(row, new, 115, True, None, old, 115)
    assert pending.get('status') is None and pending['attempt'] == 'b'
    retained, _ = last_status(row, dict(status='running',attempt_id='a'), 101, True, 'current', pending, 116)
    assert retained == pending
    confirmed, _ = last_status(row, new, 120, True, 'current', pending, 120)
    late, _ = last_status(row, dict(status='failed',attempt_id='a'), 101, True, None, confirmed, 123)
    assert late == confirmed and late['status'] == 'running'


def test_last_valid_history_scores_survive_an_incomplete_update(matrix, tmp_path):
    client, catalog = matrix
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'matrix.json').write_text(json.dumps(catalog))
    store = Store(tmp_path / 'app.sqlite3')
    history = import_history(store, {'kind':'local', 'path':str(source)}, tmp_path / 'cache')
    assert client.get('/api/matrix').json()['records'] == catalog['records']
    from pathlib import Path
    (Path(history['cache_dir']) / 'matrix.json').write_text('{"version":')
    cached = client.get('/api/matrix').json()
    assert cached['records'] == catalog['records'] and '上次' in cached['warnings'][0]
    store.put('history', history['id'], {**history, 'visibility':'removed'})
    assert client.get('/api/matrix').json()['records'] == []


def test_unavailable_machine_falls_back_locally_while_other_sources_update_and_delete(matrix,tmp_path):
    import time
    client,base=matrix
    client.post('/api/matrix',json=base).raise_for_status()
    configs={}
    histories={}
    machines={}
    for machine,rate,score in [('lost',.002,19),('healthy',.003,25)]:
        folder=tmp_path/machine
        store=Store(folder/'app.sqlite3')
        cfg=Config(folder,folder/'cache',config_file=folder/'settings')
        cfg.config_file.write_text(json.dumps({'ssh_alias':machine}))
        configs[machine]=cfg
        machines[machine]=dict(data_dir=str(folder),cache_root=str(cfg.cache_root),port=8768,config_file=str(cfg.config_file))
        source=folder/'publication'
        source.mkdir()
        published={**base,'defaults':[],'records':[{**base['records'][0],'lr':rate,'metrics':{'AA':score},'source':machine}],
                   'activity':[{**binding(base,'same-id',lr=rate),'machine':machine}]}
        (source/'matrix.json').write_text(json.dumps(published))
        h=import_history(store,{'kind':'local','path':str(source)},cfg.cache_root)
        histories[machine]=h
        identity={k:cfg.local_settings[k] for k in ('ssh_alias','remote_root','remote_state_dir','connection_mode')}
        store.record_scheduler_check(identity,time.time(),{'same-id':{'status':'running','attempt_id':machine}})
    (tmp_path/'machines.json').write_text(json.dumps(machines))
    def table():
        r=client.get('/api/matrix')
        r.raise_for_status()
        doc=r.json()
        return {r['source']:r['metrics']['AA'] for r in doc['records']}, {r['machine']:r for r in doc.get('activity',[])}
    assert table()[0]['lost']==19 and table()[1]['lost']['status']=='running'
    lost,healthy=configs['lost'],configs['healthy']
    # A temporarily unreadable source or removed volume retains its exact last good partition.
    (lost.data_dir/'app.sqlite3').rename(lost.data_dir/'saved')
    (lost.cache_root).rename(lost.data_dir/'saved-cache')
    lost.config_file.write_text('{')
    healthy_store=Store(healthy.data_dir/'app.sqlite3')
    h=histories['healthy']
    updated=healthy.data_dir/'publication'/'matrix.json'
    doc=json.loads(updated.read_text())
    doc['records'][0]['metrics']['AA']=81
    updated.write_text(json.dumps(doc))
    import_history(healthy_store,{'kind':'local','path':str(updated.parent)},healthy.cache_root)
    values,states=table()
    assert values['lost']==19 and values['healthy']==81 and states['lost']['status']=='running' and states['lost']['stale']
    # The healthy source can explicitly disappear while its neighbor remains cached.
    healthy_store.put('history',h['id'],{**h,'visibility':'removed'})
    values,states=table()
    assert 'healthy' not in values and 'healthy' not in states and values['lost']==19
    # A different configured endpoint with the same workspace path/run ID cannot inherit the cache.
    lost.config_file.write_text(json.dumps({'ssh_alias':'replacement'}))
    values,states=table()
    assert 'lost' not in values and 'lost' not in states


def test_custom_metrics_and_seeds_catalog_support(matrix):
    client, _ = matrix
    custom = {
        'version': 1,
        'tasks': [{'id': 'gsm8k', 'label': 'GSM8K', 'orders': ['cot']}],
        'models': [{'id': 'qwen', 'label': 'Qwen'}],
        'scales': ['7b'],
        'metrics': ['Pass@1', 'Pass@8'],
        'dev_metrics': ['Pass@1'],
        'seeds': [0, 1, 2],
        'dev_seeds': [0],
        'records': [{
            'task': 'gsm8k', 'model': 'qwen', 'scale': '7b', 'param': 'default', 'lr': 1e-4,
            'split': 'dev', 'seed': 0, 'order': 'cot', 'metrics': {'Pass@1': 84.5}, 'source': 'r1',
        }],
        'defaults': [],
    }
    assert client.post('/api/matrix', json=custom).status_code == 200
    assert client.put('/api/matrix/stars', json={
        'task': 'gsm8k', 'model': 'qwen', 'scale': '7b', 'param': 'default', 'lr': 1e-4,
    }).status_code == 200
    shown = client.get('/api/matrix').json()
    assert shown['metrics'] == ['Pass@1', 'Pass@8']
    assert shown['seeds'] == [0, 1, 2]
    assert shown['defaults'][0]['lr'] == 1e-4
