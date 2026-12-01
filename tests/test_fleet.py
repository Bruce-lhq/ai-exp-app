from types import SimpleNamespace

from ai_exp_app import fleet


def test_gpu_numbers_associated_by_uuid():
    cards = fleet.parse('1, GPU-b, A100, N/A, 100, 81920\n0, GPU-a, H100, 98, 6020, 81559\n',
                        'GPU-a, 10\nGPU-a, 12\nGPU-a, 10\n')
    assert [(c['index'], c['processes'], c['utilization']) for c in cards] == [(0, 2, 98), (1, 0, None)]


def test_failure_keeps_last_sample_without_affecting_peers(monkeypatch):
    configs = {n: SimpleNamespace(config_file=n, local_settings={'ssh_alias': n}) for n in ['a', 'b']}
    monkeypatch.setattr(fleet, 'profiles', lambda _: configs)
    healthy = {'a', 'b'}
    def probe(cfg):
        if cfg.config_file not in healthy:
            raise RuntimeError('unreachable')
        return [{'index':0}]
    monkeypatch.setattr(fleet, 'probe', probe)
    service = fleet.Fleet(None)
    first = service.snapshot()
    healthy.remove('a')
    service.expires = 0
    a, b = service.snapshot()['machines']
    assert a['error'] and a['sampled_at'] == first['machines'][0]['sampled_at'] and a['cards']
    assert b['error'] is None


def test_local_summary_excludes_stale_runs_absent_from_monitor_snapshot(tmp_path):
    from ai_exp_app.db import Store
    store = Store(tmp_path / 'app.sqlite3')
    store.put('runs', 'stale-20b', {'id': 'stale-20b', 'display_name': 'llt20B-baseline', 'status': 'running', 'gpu_ids': [0, 1]})
    store.put('runs', 'live-1', {'id': 'live-1', 'display_name': 'live-run', 'status': 'running', 'gpu_ids': [0]})
    store.put('system', 'monitor_snapshot', {'snapshot_at': 1000.0, 'runs': [{'id': 'live-1', 'status': 'running'}]})
    cfg = SimpleNamespace(data_dir=tmp_path, configured=True)
    summary = fleet.local_summary(cfg)
    assert [r['id'] for r in summary['active_runs']] == ['live-1']
    assert summary['scheduler_fresh'] is False

    import time
    store.put('system', 'scheduler_heartbeat', {'connected': True, 'checked_at': time.time(), 'states': {'live-1': 'running'}})
    assert fleet.local_summary(cfg)['scheduler_fresh'] is True


def test_local_summary_keeps_runs_when_monitor_snapshot_is_incomplete_or_older(tmp_path):
    import time
    from ai_exp_app.db import Store
    store = Store(tmp_path / 'app.sqlite3')
    now = time.time()
    store.put('runs', 'run-gpu0', {
        'id': 'run-gpu0', 'display_name': 'trace · SeqCA', 'status': 'running', 'gpu_ids': [0],
        'attempt_started_at': now - 60,
    })
    store.put('system', 'scheduler_heartbeat', {'connected': True, 'checked_at': now})
    # Case 1: incomplete & disconnected old snapshot with runs=[] must not drop active runs
    store.put('system', 'monitor_snapshot', {
        'connection': {'connected': False}, 'complete': False, 'snapshot_at': now - 3600, 'runs': [],
    })
    cfg = SimpleNamespace(data_dir=tmp_path, configured=True)
    summary = fleet.local_summary(cfg)
    assert [r['id'] for r in summary['active_runs']] == ['run-gpu0']
    assert summary['scheduler_fresh'] is True

    # Case 2: complete snapshot that predates a newly started run must not drop the new run
    store.put('system', 'monitor_snapshot', {
        'connection': {'connected': True}, 'complete': True, 'snapshot_at': now - 3600, 'runs': [],
    })
    summary2 = fleet.local_summary(cfg)
    assert [r['id'] for r in summary2['active_runs']] == ['run-gpu0']


def test_local_summary_failed_count_tracks_unread_failure_notifications(tmp_path):
    from ai_exp_app.db import Store
    store = Store(tmp_path / 'app.sqlite3')
    # Historical failed runs alone should not inflate failed_count once notifications are cleared.
    store.put('runs', 'old-failed', {'id': 'old-failed', 'display_name': 'old', 'status': 'failed'})
    store.put('notifications', 'n-dismissed', {'id': 'n-dismissed', 'title': '实验失败：old', 'read': True, 'dismissed': True})
    store.put('notifications', 'n-read', {'id': 'n-read', 'title': '实验失败：read', 'read': True, 'dismissed': False})
    store.put('notifications', 'n-unread', {'id': 'n-unread', 'title': '实验失败：new', 'read': False, 'dismissed': False})
    store.put('notifications', 'n-done', {'id': 'n-done', 'title': '实验完成：ok', 'read': False, 'dismissed': False})
    cfg = SimpleNamespace(data_dir=tmp_path, configured=True)
    assert fleet.local_summary(cfg)['failed_count'] == 1
    store.put('notifications', 'n-unread', {'id': 'n-unread', 'title': '实验失败：new', 'read': True, 'dismissed': True})
    assert fleet.local_summary(cfg)['failed_count'] == 0


def test_move_queued_runs_prefers_matrix_target_and_moves_batch(tmp_path, monkeypatch):
    from ai_exp_app.db import Store

    root_store = Store(tmp_path / 'app.sqlite3')
    root_store.put('matrix_target', 'a100', {'machine': 'a100', 'project_id': 'proj-a100-new', 'previous_projects': ['proj-a100-old']})
    root_store.put('matrix_target', 'a100-3', {'machine': 'a100-3', 'project_id': 'proj-a1003-new', 'previous_projects': ['proj-a1003-old']})

    cfg = SimpleNamespace(data_dir=tmp_path)
    monkeypatch.setattr(fleet, 'fleet_root', lambda _c: tmp_path)
    profiles_map = {
        'a100': SimpleNamespace(name='a100'),
        'a100-3': SimpleNamespace(name='a100-3'),
    }
    monkeypatch.setattr(fleet, 'profiles', lambda _c: profiles_map)

    events = []
    source_runs = {
        'r1': {
            'id': 'r1', 'status': 'queued', 'project_id': 'proj-a100-new',
            'display_name': 'O-LoRA · TRACE · r8',
            'parameters': {'training': {'benchmark': 'trace', 'lr': 1.5e-4}, 'runtime': {'gpu_count': 1}},
            'code': {'kind': 'working_tree', 'ref': None},
        },
        'r2': {
            'id': 'r2', 'status': 'queued', 'project_id': 'proj-a100-old',
            'display_name': 'SeqLoRA · TRACE · r8',
            'parameters': {'training': {'benchmark': 'trace', 'lr': 3e-4}, 'runtime': {'gpu_count': 1}},
            'code': {'kind': 'working_tree', 'ref': None},
        },
    }
    target_queue = [{'id': 'existing-target-run'}]

    class FakeClient:
        def __init__(self, machine):
            self.machine = machine

        def get(self, path):
            if path == '/api/projects':
                if self.machine == 'a100':
                    return [
                        {'id': 'proj-a100-old', 'name': 'Posttrain v2 · Matrix candidate'},
                        {'id': 'proj-a100-new', 'name': 'Posttrain v2 · Matrix candidate'},
                    ]
                return [
                    {'id': 'proj-a1003-old', 'name': 'Posttrain v2 · Matrix candidate'},
                    {'id': 'proj-a1003-new', 'name': 'Posttrain v2 · Matrix candidate'},
                ]
            if path.startswith('/api/runs/'):
                return source_runs[path.split('/')[-1]]
            if path == '/api/queue':
                return {'runs': list(target_queue), 'revision': 7}
            raise AssertionError(path)

        def post(self, path, body=None):
            events.append((self.machine, 'POST', path, body))
            if path.endswith('/parameters/validate'):
                return {'parameters': body['parameters'], 'errors': {}, 'warnings': []}
            if path == '/api/runs':
                new_id = f"moved-{len(target_queue)}"
                target_queue.append({'id': new_id})
                return {'id': new_id, 'run_id': new_id, 'status': 'queued', 'project_id': body['project_id']}
            if path.endswith('/remove'):
                return {'removed': True}
            raise AssertionError(path)

        def request(self, method, path, body=None):
            events.append((self.machine, method, path, body))
            if method == 'DELETE' and path.startswith('/api/queue/'):
                return {'status': 'stopped'}
            if method == 'PUT' and path == '/api/queue/order':
                return {'queue': body['run_ids']}
            raise AssertionError((method, path))

    monkeypatch.setattr(fleet, '_machine_client', lambda profile: FakeClient(profile.name))

    result = fleet.move_queued_runs(cfg, {
        'source_machine': 'a100',
        'target_machine': 'a100-3',
        'run_ids': ['r1', 'r2'],
        'position': 'head',
    })

    assert result['count'] == 2
    assert result['failed'] == []
    assert [m['project_id'] for m in result['moved']] == ['proj-a1003-new', 'proj-a1003-new']
    # Pre-validate must happen before DELETE /api/queue/r1
    val_idx = next(i for i, e in enumerate(events) if e[0] == 'a100-3' and e[2].endswith('/parameters/validate'))
    del_idx = next(i for i, e in enumerate(events) if e[0] == 'a100' and e[1] == 'DELETE' and e[2] == '/api/queue/r1')
    assert val_idx < del_idx
    # Head reorder places moved runs before existing target run
    order_call = next(e for e in events if e[0] == 'a100-3' and e[1] == 'PUT' and e[2] == '/api/queue/order')
    assert order_call[3]['run_ids'] == ['moved-1', 'moved-2', 'existing-target-run']


def test_move_queued_runs_validation_failure_keeps_source_untouched(tmp_path, monkeypatch):
    import pytest
    from fastapi import HTTPException

    cfg = SimpleNamespace(data_dir=tmp_path)
    monkeypatch.setattr(fleet, 'fleet_root', lambda _c: tmp_path)
    monkeypatch.setattr(fleet, 'profiles', lambda _c: {
        'a100': SimpleNamespace(name='a100'),
        'a100-3': SimpleNamespace(name='a100-3'),
    })
    deleted = []

    class FakeClient:
        def __init__(self, machine):
            self.machine = machine

        def get(self, path):
            if path == '/api/projects':
                return [{'id': 'p1', 'name': 'Shared'}]
            if path == '/api/runs/r1':
                return {
                    'id': 'r1', 'status': 'queued', 'project_id': 'p1', 'display_name': 'run1',
                    'parameters': {'training': {'lr': -1}, 'runtime': {'gpu_count': 1}},
                }
            raise AssertionError(path)

        def post(self, path, body=None):
            if path.endswith('/parameters/validate'):
                return {'errors': {'lr': 'must be positive'}}
            raise AssertionError(path)

        def request(self, method, path, body=None):
            deleted.append((method, path))
            return {}

    monkeypatch.setattr(fleet, '_machine_client', lambda profile: FakeClient(profile.name))

    with pytest.raises(HTTPException) as exc:
        fleet.move_queued_runs(cfg, {'source_machine': 'a100', 'target_machine': 'a100-3', 'run_id': 'r1'})
    assert exc.value.status_code == 422
    assert deleted == []


def test_cli_queue_move_dispatches_to_fleet_endpoint(monkeypatch):
    from ai_exp_app import cli

    captured = {}

    class FakeClient:
        def get(self, path):
            if path == '/api/machines':
                return {'current': 'a100', 'primary': 'a100'}
            raise AssertionError(path)

        def post(self, path, body=None):
            captured['path'] = path
            captured['body'] = body
            return {'count': len(body['run_ids']), 'moved': [], 'failed': []}

        def request(self, method, path, body=None):
            raise AssertionError((method, path))

    monkeypatch.setattr(cli, 'client_for', lambda args, config: FakeClient())
    args = cli.parser().parse_args(['--machine', 'a100', 'queue', 'move', 'r1', 'r2', '--to', 'a100-3', '--head'])
    res = cli.dispatch(args)
    assert res['count'] == 2
    assert captured['path'] == '/api/fleet/queue/move'
    assert captured['body'] == {
        'source_machine': 'a100',
        'target_machine': 'a100-3',
        'run_ids': ['r1', 'r2'],
        'position': 'head',
    }


def test_monitor_overview_shows_queued_run_newer_than_monitor_snapshot(tmp_path, monkeypatch):
    import time
    from ai_exp_app.db import Store

    store = Store(tmp_path / 'app.sqlite3')
    now = time.time()
    # Older monitor_snapshot predates the newly queued run (e.g. after moving a run onto h100).
    store.put('system', 'monitor_snapshot', {
        'connection': {'connected': True}, 'complete': True, 'snapshot_at': now - 3600, 'runs': [],
    })
    store.put('system', 'scheduler_heartbeat', {
        'connected': True, 'checked_at': now, 'states': {'q-new': {'status': 'queued'}},
    })
    store.put('runs', 'q-new', {
        'id': 'q-new', 'display_name': 'o-lora · superni · r8', 'status': 'queued',
        'created_at': now - 5, 'parameters': {'runtime': {'gpu_count': 1}},
    })
    cfg = SimpleNamespace(data_dir=tmp_path, configured=True, local_settings={'ssh_alias': 'h100'})
    monkeypatch.setattr(fleet, 'profiles', lambda _c: {'h100': cfg})

    summary = fleet.local_summary(cfg)
    assert summary['queued_count'] == 1

    overview = fleet.Fleet(cfg).monitor_overview()
    h100_q = next(q for q in overview['queues'] if q['machine'] == 'h100')
    assert [r['id'] for r in h100_q['runs']] == ['q-new']
    h100_meta = next(m for m in overview['machines'] if m['name'] == 'h100')
    assert h100_meta['queued_count'] == 1


def test_move_queued_runs_with_gpu_ids_force_starts_on_target(tmp_path, monkeypatch):
    cfg = SimpleNamespace(data_dir=tmp_path)
    monkeypatch.setattr(fleet, 'profiles', lambda _c: {'a100-2': SimpleNamespace(), 'h100': SimpleNamespace()})
    monkeypatch.setattr(fleet, '_load_matrix_targets', lambda _c: {})

    calls = []

    class FakeSource:
        def get(self, path):
            if path == '/api/projects':
                return [{'id': 'p-src', 'name': 'Direct-IncCA'}]
            if path == '/api/runs/r1':
                return {
                    'id': 'r1', 'status': 'queued', 'project_id': 'p-src',
                    'display_name': 'SM-LoRA · TRACE', 'gpu_count': 1,
                    'parameters': {'training': {'lr': 0.004}, 'runtime': {'gpu_count': 1}},
                }
            raise AssertionError(path)

        def request(self, method, path, body=None):
            calls.append(('src', method, path))
            return {'ok': True}

        def post(self, path, body=None):
            calls.append(('src', 'POST', path))
            return {'ok': True}

    class FakeTarget:
        def get(self, path):
            if path == '/api/projects':
                return [{'id': 'p-dst', 'name': 'Direct-IncCA'}]
            raise AssertionError(path)

        def post(self, path, body=None):
            calls.append(('dst', 'POST', path, body))
            if path.endswith('/parameters/validate'):
                return {'errors': [], 'parameters': body['parameters']}
            if path == '/api/runs':
                return {'run_id': 'new-1', 'status': 'queued'}
            if path == '/api/queue/new-1/start':
                return {'run_id': 'new-1', 'status': 'starting', 'gpu_ids': body['gpu_ids']}
            raise AssertionError(path)

    src_c, dst_c = FakeSource(), FakeTarget()
    monkeypatch.setattr(fleet, '_machine_client', lambda m: src_c if m is fleet.profiles(cfg)['a100-2'] else dst_c)
    # Match by identity using a simple map
    profiles_map = {'a100-2': SimpleNamespace(name='a100-2'), 'h100': SimpleNamespace(name='h100')}
    monkeypatch.setattr(fleet, 'profiles', lambda _c: profiles_map)
    monkeypatch.setattr(fleet, '_machine_client', lambda m: src_c if m.name == 'a100-2' else dst_c)

    res = fleet.move_queued_runs(cfg, {
        'source_machine': 'a100-2',
        'target_machine': 'h100',
        'run_ids': ['r1'],
        'gpu_ids': [4],
    })
    assert res['count'] == 1
    assert res['moved'][0]['target_run_id'] == 'new-1'
    assert res['moved'][0]['status'] == 'starting'
    assert res['moved'][0]['gpu_ids'] == [4]
    assert ('dst', 'POST', '/api/queue/new-1/start', {'gpu_ids': [4]}) in calls


def test_cli_queue_move_passes_gpu_ids(monkeypatch):
    from ai_exp_app import cli

    captured = {}

    class FakeClient:
        def post(self, path, body=None):
            captured['path'] = path
            captured['body'] = body
            return {'count': 1, 'moved': [], 'failed': []}

        def request(self, method, path, body=None):
            raise AssertionError((method, path))

    monkeypatch.setattr(cli, 'client_for', lambda args, config: FakeClient())
    args = cli.parser().parse_args(['--machine', 'a100-2', 'queue', 'move', 'r1', '--to', 'h100', '--gpu', '4'])
    cli.dispatch(args)
    assert captured['path'] == '/api/fleet/queue/move'
    assert captured['body']['gpu_ids'] == [4]
