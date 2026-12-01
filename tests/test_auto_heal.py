import json
import time

from fastapi.testclient import TestClient

from ai_exp_app.analysis.matrix_naming import format_matrix_cell_label, format_matrix_group_label
from ai_exp_app.app import create_app
from ai_exp_app.auto_heal import AutoHealManager
from ai_exp_app.config import Config
from ai_exp_app.db import Store


def test_matrix_naming_formats_single_and_group_labels():
    cell = {
        'model': 'seq-lora', 'task': 'trace', 'scale': 'r8', 'param': '默认配置',
        'split': 'dev', 'order': 'primary', 'seed': 42, 'lr': 0.0003,
    }
    label = format_matrix_cell_label(cell, model_labels={'seq-lora': 'SeqLoRA'}, task_labels={'trace': 'TRACE'})
    assert label == 'SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4'

    custom_param = {**cell, 'param': 'eta=0.04'}
    assert format_matrix_cell_label(custom_param, model_labels={'seq-lora': 'SeqLoRA'}, task_labels={'trace': 'TRACE'}) == (
        'SeqLoRA (eta=0.04) · TRACE · r8 · dev · primary · s42 · lr=3e-4'
    )

    group = [
        {**cell, 'lr': 1e-4, 'position': 0, 'status': 'completed'},
        {**cell, 'lr': 3e-4, 'position': 1, 'status': 'running', 'slot': 'current'},
        {**cell, 'lr': 1e-3, 'position': 2, 'status': 'queued', 'slot': 'waiting'},
    ]
    g_label = format_matrix_group_label(group, model_labels={'seq-lora': 'SeqLoRA'}, task_labels={'trace': 'TRACE'})
    assert g_label == 'SeqLoRA · TRACE · r8 · dev · primary · s42 [当前 lr=3e-4 · 2/3]'


def test_two_stage_auto_heal_routing_and_escalation(tmp_path):
    cfg = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'config.local.json')
    cfg.save_local_settings({'ssh_alias': 'gpu-a', 'remote_runs_root': '/data/runs'})
    store = Store(tmp_path / 'app.sqlite3')

    calls = []

    def fake_runner(cmd, prompt, timeout):
        calls.append((cmd, prompt))
        if 'Stage-1 Read-Only Triage Agent' in prompt:
            return 0, json.dumps({'tier': 'ops', 'root_cause': 'CUDA OOM', 'plan': 'halve micro-batch'}), ''
        return 0, json.dumps({'outcome': 'requeued', 'new_run_id': 'run-2', 'summary': 'requeued with mb=2'}), ''

    mgr = AutoHealManager(store, cfg, runner=fake_runner)
    mgr.update_config({'enabled': True, 'max_retries': 1, 'command': 'claude -p'})
    run = {
        'id': 'run-1', 'attempt_id': 'att-1', 'display_name': 'oom-run', 'status': 'failed',
        'ended_at': time.time() + 1, 'exit': {'exit_code': 1}, 'parameters': {'training': {'lr': 3e-4}},
    }
    store.put('runs', 'run-1', run)
    assert mgr.scan_once() == 1
    incidents = mgr.incidents()
    assert len(incidents) == 1
    assert incidents[0]['status'] == 'requeued'
    assert incidents[0]['tier'] == 'ops'
    assert incidents[0]['new_run_id'] == 'run-2'
    assert len(calls) == 2

    # Second failure on the same run exceeds max_retries=1 and escalates to user notification.
    run_retry = {**run, 'attempt_id': 'att-2', 'ended_at': time.time() + 2}
    store.put('runs', 'run-1', run_retry)
    assert mgr.scan_once() == 1
    latest = mgr.incidents()[0]
    assert latest['status'] == 'escalated'
    notices = store.list('notifications')
    assert len(notices) == 1 and notices[0]['source'] == 'auto_heal'


def test_fleet_monitor_aggregates_only_running_and_queues_across_machines(tmp_path, monkeypatch):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path))
    cfg = Config.load()
    cfg.save_local_settings({'ssh_alias': 'gpu-a', 'remote_runs_root': '/data/runs'})
    app = create_app(tmp_path)
    client = TestClient(app)
    client.get('/')
    hdr = {'origin': 'http://testserver'}

    client.put('/api/machines/gpu-b', json={
        'local_settings': {'ssh_alias': 'gpu-b', 'remote_runs_root': '/nvme/runs'},
    }, headers=hdr)

    main_store = app.state.store
    main_store.put('runs', 'r-run', {'id': 'r-run', 'display_name': 'raw-name', 'status': 'running', 'gpu_ids': [0]})
    main_store.put('runs', 'r-done', {'id': 'r-done', 'display_name': 'finished-name', 'status': 'completed'})
    main_store.put('runs', 'r-fail', {'id': 'r-fail', 'display_name': 'failed-name', 'status': 'failed'})

    sec_store = Store(tmp_path / 'machines' / 'gpu-b' / 'app.sqlite3')
    sec_store.put('runs', 'q-1', {'id': 'q-1', 'display_name': 'queued-b', 'status': 'queued', 'gpu_count': 1})
    sec_store.put('matrix_candidates', 'q-1', {
        'run_id': 'q-1', 'project_id': 'p1', 'task': 'TRACE', 'model': 'SeqLoRA',
        'scale': 'r8', 'param': '默认配置', 'split': 'dev', 'order': 'primary', 'seed': 42, 'lr': 0.0003,
    })

    overview = client.get('/api/fleet/monitor').json()
    assert [r['id'] for r in overview['running']] == ['r-run']
    assert all(r['id'] not in {'r-done', 'r-fail'} for r in overview['running'])
    q_b = next(q for q in overview['queues'] if q['machine'] == 'gpu-b')
    assert len(q_b['runs']) == 1
    assert q_b['runs'][0]['matrix_label'] == 'SeqLoRA · TRACE · r8 · dev · primary · s42 · lr=3e-4'


def test_auto_heal_compacts_triage_log_and_uses_triage_command_and_run_retry(tmp_path):
    cfg = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'config.local.json')
    cfg.save_local_settings({'ssh_alias': 'gpu-a', 'remote_runs_root': '/data/runs'})
    store = Store(tmp_path / 'app.sqlite3')

    noisy_log = ('50%|█████     | 50/100 [00:10<00:10]\n' * 600) + ('INFO step ok\n' * 200) + 'torch.OutOfMemoryError: CUDA out of memory\n'
    calls = []

    def fake_runner(cmd, prompt, timeout):
        calls.append((cmd, prompt))
        if 'Stage-1 Read-Only Triage Agent' in prompt:
            return 0, json.dumps({'tier': 'ops', 'root_cause': 'CUDA OOM', 'plan': 'halve micro-batch'}), ''
        return 0, json.dumps({'outcome': 'requeued', 'new_run_id': 'run-2', 'summary': 'retried'}), ''

    mgr = AutoHealManager(store, cfg, runner=fake_runner)
    mgr._fetch_log_tail = lambda profile, rid: (noisy_log, None)
    mgr.update_config({
        'enabled': True, 'max_retries': 2,
        'command': 'claude -p --model opus',
        'triage_command': 'claude -p --model haiku',
    })
    run = {
        'id': 'run-oom', 'attempt_id': 'att-1', 'display_name': 'oom-run', 'status': 'failed',
        'ended_at': time.time() + 1, 'exit': {'exit_code': 1}, 'parameters': {'training': {'lr': 3e-4}},
    }
    store.put('runs', 'run-oom', run)
    assert mgr.scan_once() == 1
    assert len(calls) == 2
    assert calls[0][0] == 'claude -p --model haiku'
    assert calls[1][0] == 'claude -p --model opus'
    # Stage-1 prompt is compacted (far smaller than the noisy 25KB+ log) and includes extracted error_hint
    assert len(calls[0][1]) < 9000
    assert 'torch.OutOfMemoryError: CUDA out of memory' in calls[0][1]
    assert '50%|█████' not in calls[0][1]
    # Stage-2 prompt points directly to AI-native fleet & run retry
    assert 'ai-experiment fleet --cached' in calls[1][1]
    assert 'ai-experiment run retry run-oom --machine gpu-a' in calls[1][1]

