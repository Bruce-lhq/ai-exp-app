import json
import os
from pathlib import Path

import pytest

from ai_exp_app.db import Store as LocalStore
from ai_exp_app.runs.monitor import history_duration_estimate, remaining_seconds, with_history_eta
from ai_exp_app.runs.service import RunService
from ai_exp_remote import files


def test_layer1_protocol_done_total_and_attempt_guard(tmp_path):
    run = dict(remote_path=str(tmp_path), status='running', attempt_id='a2', attempt_started_at=1000.0)
    prog = tmp_path / 'progress.json'
    prog.write_text(json.dumps({'attempt_id': 'a2', 'done': 250, 'total': 1000, 'unit': 'step', 'elapsed_s': 100.0, 'updated_at': 1100.0}))
    res = files.run_progress(run)
    assert res['progress'] == 'step 250/1000'
    est = res['progress_timing']['estimate']
    assert est['source'] == 'protocol'
    assert est['scope'] == 'run'
    assert est['eta_seconds'] == pytest.approx(300.0)
    assert est['observed_at'] == 1100.0
    assert est['finished'] is False

    # Mismatched attempt_id is ignored
    assert files.run_progress({**run, 'attempt_id': 'a3'}) == {}

    # Without attempt_id, stale mtime before attempt_started_at is ignored
    prog.write_text(json.dumps({'done': 250, 'total': 1000, 'elapsed_s': 100.0}))
    os.utime(prog, (900, 900))
    assert files.run_progress(run) == {}


def test_layer1_protocol_weighted_stages_and_finished(tmp_path):
    run = dict(remote_path=str(tmp_path), status='running', attempt_started_at=1000.0)
    prog = tmp_path / 'progress.json'
    prog.write_text(json.dumps({
        'updated_at': 1600.0,
        'stages': [
            {'name': 'train', 'weight': 0.8, 'done': 50, 'total': 100},
            {'name': 'eval', 'weight': 0.2, 'done': 0, 'total': 10},
        ],
    }))
    os.utime(prog, (1600, 1600))
    res = files.run_progress(run)
    assert res['progress'] == '阶段 1/2 · train 50/100'
    # overall fraction = 0.4, elapsed = 600s => remaining = 600 * 0.6 / 0.4 = 900s
    assert res['progress_timing']['estimate']['eta_seconds'] == pytest.approx(900.0)

    # All stages complete => finished
    prog.write_text(json.dumps({
        'updated_at': 2000.0,
        'stages': [
            {'name': 'train', 'weight': 0.8, 'done': 100, 'total': 100},
            {'name': 'eval', 'weight': 0.2, 'done': 10, 'total': 10},
        ],
    }))
    os.utime(prog, (2000, 2000))
    res_done = files.run_progress(run)
    assert res_done['progress_timing']['estimate']['finished'] is True
    assert res_done['progress_timing']['estimate']['eta_seconds'] is None


def test_layer1_protocol_direct_eta(tmp_path):
    run = dict(remote_path=str(tmp_path), status='running', attempt_started_at=1000.0)
    prog = tmp_path / 'progress.json'
    prog.write_text(json.dumps({'eta_seconds': 420, 'label': 'Eval 3/10', 'updated_at': 1200.0}))
    os.utime(prog, (1200, 1200))
    res = files.run_progress(run)
    assert res['progress'] == 'Eval 3/10'
    assert res['progress_timing']['estimate']['eta_seconds'] == 420.0


def test_layer2_generic_metrics_step_epoch_and_wallclock(tmp_path):
    # Step target from args.json + elapsed_s
    (tmp_path / 'args.json').write_text(json.dumps({'max_steps': 1000}))
    (tmp_path / 'metrics.jsonl').write_text('\n'.join(json.dumps(r) for r in [
        {'step': 100, 'elapsed_s': 50.0, 'loss': 2.0},
        {'step': 300, 'elapsed_s': 150.0, 'loss': 1.5},
    ]) + '\n')
    res = files.run_progress(dict(remote_path=str(tmp_path), status='running'))
    assert res['progress'] == 'step 300/1000'
    est = res['progress_timing']['estimate']
    assert est['source'] == 'metrics'
    assert est['scope'] == 'run'
    # 200 steps in 100s => 2 steps/s => 700 steps left => 350s
    assert est['eta_seconds'] == pytest.approx(350.0)

    # Epoch target without elapsed_s, using wall-clock attempt_started_at + mtime
    sub = tmp_path / 'epoch_run'
    sub.mkdir()
    (sub / 'args.json').write_text(json.dumps({'epochs': 10}))
    m = sub / 'metrics.jsonl'
    m.write_text(json.dumps({'epoch': 2, 'loss': 1.2}) + '\n')
    os.utime(m, (1200, 1200))
    res2 = files.run_progress(dict(remote_path=str(sub), status='running', attempt_started_at=1000.0))
    assert res2['progress'] == 'epoch 2/10'
    # 2 epochs in 200s => 8 epochs left => 800s
    assert res2['progress_timing']['estimate']['eta_seconds'] == pytest.approx(800.0)


def test_layer3_zero_config_log_tqdm_eta_and_counter(tmp_path, monkeypatch):
    monkeypatch.setattr('ai_exp_remote.universal_progress.time.time', lambda: 2010.0)
    # 1. Standard tqdm without tqdm-progress.json (with \r and ANSI escape)
    log = tmp_path / 'launch.log'
    log.write_text('\x1b[32mTrain:  40%|████      | 40/100 [02:00<03:00, 3.00s/it]\rTrain:  50%|█████     | 50/100 [02:30<02:30, 3.00s/it]\n')
    os.utime(log, (2000, 2000))
    run = dict(remote_path=str(tmp_path), attempt_dir=str(tmp_path), status='running', attempt_started_at=1800.0)
    res = files.run_progress(run)
    assert res['progress'] == 'Train 50/100'
    est = res['progress_timing']['estimate']
    assert est['source'] == 'log'
    assert est['scope'] == 'phase'
    assert est['eta_seconds'] == pytest.approx(150.0)

    # 1b. Finished \r-overwritten tqdm bar (e.g. Loading weights 100% 291/291) must NOT match earlier 159/291 frame
    log.write_text('Loading weights:  55%|█████▍    | 159/291 [00:04<00:05, 25.75it/s]\rLoading weights: 100%|██████████| 291/291 [00:04<00:00, 66.20it/s]\n')
    os.utime(log, (2005, 2005))
    assert files.run_progress(run) == {}

    # 2. Explicit ETA in log line
    monkeypatch.setattr('ai_exp_remote.universal_progress.time.time', lambda: 2060.0)
    log.write_text('Step 200/1000 | loss=1.42 | ETA: 01:10:00\n')
    os.utime(log, (2050, 2050))
    res2 = files.run_progress(run)
    assert res2['progress'] == 'step 200/1000'
    assert res2['progress_timing']['estimate']['eta_seconds'] == pytest.approx(4200.0)

    # 4. Generic stage=K(name, n=N) step=S elapsed=Es with batch size from log header
    monkeypatch.setattr('ai_exp_remote.universal_progress.time.time', lambda: 2130.0)
    log.write_text('[StrictRepro] bs=64 order=order1\nstage=2(yahoo, n=10000) step=125 loss=0.2001 elapsed=324.3s\n')
    os.utime(log, (2120, 2120))
    res4 = files.run_progress(run)
    assert res4['progress'] == 'stage 2(yahoo) 125/157'
    assert res4['progress_timing']['estimate']['eta_seconds'] == pytest.approx(324.3 * 32 / 125, abs=0.1)


def test_stage_plan_checkpoint_progress_with_epoch_weights(tmp_path):
    (tmp_path / 'candidate-plan.json').write_text(json.dumps({
        'stage_tasks': ['T1', 'T2', 'T3', 'T4'],
        'epochs': {'T1': 5, 'T2': 3, 'T3': 5, 'T4': 7},
    }))
    for idx, ts in [(0, 1000), (1, 1500), (2, 1800)]:
        p = tmp_path / f'stage-{idx}.pt'
        p.write_bytes(b'x')
        os.utime(p, (ts, ts))
    run = dict(remote_path=str(tmp_path), status='running', attempt_started_at=990.0)
    res = files.run_progress(run)
    assert res['progress'] == '阶段 3/4 · T3'
    est = res['progress_timing']['estimate']
    # Completed 5+3=8 epochs in 800s => 100s/epoch; remaining 5+7=12 epochs => 1200s from t_last=1800
    assert est['eta_seconds'] == pytest.approx(1200.0)
    assert est['observed_at'] == 1800.0
    assert est['scope'] == 'run'


def test_layer4_history_duration_prior_and_service_enrichment(tmp_path, monkeypatch):
    completed = [
        {'id': 'c1', 'status': 'completed', 'project_id': 'proj', 'gpu_ids': [0],
         'parameters': {'training': {'task': 'mmlu'}}, 'attempt_started_at': 100, 'ended_at': 700},   # 600s
        {'id': 'c2', 'status': 'completed', 'project_id': 'proj', 'gpu_ids': [0],
         'parameters': {'training': {'task': 'mmlu'}}, 'attempt_started_at': 1000, 'ended_at': 1800}, # 800s
        {'id': 'c3', 'status': 'completed', 'project_id': 'proj', 'gpu_ids': [0],
         'parameters': {'training': {'task': 'gsm8k'}}, 'attempt_started_at': 2000, 'ended_at': 5000}, # 3000s
    ]
    running = {'id': 'r1', 'status': 'running', 'project_id': 'proj', 'gpu_ids': [0],
               'parameters': {'training': {'task': 'mmlu'}}, 'attempt_started_at': 4000}

    # Tier 1 matches mmlu runs (median = 700s); at now=4200 (elapsed=200s) => eta=500s
    est = history_duration_estimate(running, completed, now=4200.0)
    assert est['source'] == 'history'
    assert est['eta_seconds'] == pytest.approx(500.0)
    assert est['overrun'] is False
    assert est['sample_count'] == 2

    # Overrun when elapsed > median
    est_over = history_duration_estimate(running, completed, now=4900.0)
    assert est_over['overrun'] is True
    assert est_over['eta_seconds'] is None

    # Does not overwrite existing progress_timing
    already = {**running, 'progress_timing': {'target_tokens': 1000}}
    assert history_duration_estimate(already, completed, now=4200.0) is None

    # End-to-end through RunService.display_run + remaining_seconds
    store = LocalStore(tmp_path / 'db')
    for item in completed + [running]:
        store.put('runs', item['id'], item)
    monkeypatch.setattr('ai_exp_app.runs.monitor.time.time', lambda: 4200.0)
    enriched = RunService(store).display_run(running, [])
    assert enriched['progress_timing']['estimate']['source'] == 'history'
    assert remaining_seconds(enriched) == pytest.approx(500.0)


def test_history_upgrades_phase_log_and_calibrates_cross_machine_milestones():
    # 1. rtx3090 case: live phase-only log ETA (1.7m) upgraded to accurate whole-run history (26.5m - 16m = 10.5m)
    completed_3090 = [
        {'id': f'c{i}', 'status': 'completed', 'project_id': 'p3090', 'gpu_ids': [0],
         'parameters': {'training': {'order': 'order1', 'method': 'direct-incca-parallel'}},
         'attempt_started_at': 1000, 'ended_at': 1000 + 1590}  # 26.5m
        for i in range(3)
    ]
    running_3090 = {
        'id': 'r3090', 'status': 'running', 'project_id': 'p3090', 'gpu_ids': [0],
        'parameters': {'training': {'order': 'order1', 'method': 'direct-incca-parallel'}},
        'attempt_started_at': 5000,
        'progress': 'stage 2(yahoo) 100/157',
        'progress_timing': {'estimate': {'eta_seconds': 100.0, 'observed_at': 5950.0, 'scope': 'phase', 'source': 'log'}},
    }
    upgraded = with_history_eta(running_3090, completed_3090, now=5960.0, machine_name='rtx3090')
    assert upgraded['progress'] == 'stage 2(yahoo) 100/157'
    assert upgraded['progress_timing']['estimate']['scope'] == 'run'
    assert upgraded['progress_timing']['estimate']['source'] == 'history'
    assert upgraded['progress_timing']['estimate']['eta_seconds'] == pytest.approx(630.0)

    # 2. Cross-machine milestone calibration (including post-stage-8 final eval & H100 vs A100 speed scaling!)
    peer_a100_trace = ('a100-2', {
        'id': 'trace_done', 'status': 'completed', 'project_id': 'other_uuid', 'gpu_ids': [0],
        'parameters': {'training': {'benchmark': 'trace', 'order': 'primary', 'scale': 'r8', 'split': 'dev'}},
        'attempt_started_at': 0, 'ended_at': 100000,  # total 100000s, stage-8 finished at 80000s (20000s final eval)
        'milestones': {'completed': 8, 'total': 8, 'elapsed_at_stage': {'4': 40000, '8': 80000}, 'last_at': 80000},
    })
    # H100 runs 2x faster: reaches stage 4 in 20000s => predicts 20000 * (60000/40000) = 30000s remaining!
    running_h100 = {
        'id': 'h100_run', 'status': 'running', 'project_id': 'h100_uuid', 'gpu_ids': [0],
        'parameters': {'training': {'benchmark': 'trace', 'order': 'primary', 'scale': 'r8', 'split': 'dev'}},
        'attempt_started_at': 10000,
        'milestones': {'completed': 4, 'total': 8, 'elapsed_at_stage': {'4': 20000}, 'last_at': 30000},
        'progress_timing': {'milestones': {'completed': 4, 'total': 8, 'elapsed_at_stage': {'4': 20000}, 'last_at': 30000},
                            'estimate': {'eta_seconds': 50000, 'observed_at': 30000, 'scope': 'run', 'source': 'metrics'}},
    }
    cal = with_history_eta(running_h100, [], now=31000.0, peer_runs=[peer_a100_trace], machine_name='h100')
    est = cal['progress_timing']['estimate']
    assert est['calibrated'] is True
    assert est['eta_seconds'] == pytest.approx(30000.0)
    assert est['observed_at'] == 30000.0

    # Stage 8/8 (finished training, running final eval): replaces finished=True with calibrated final-eval ETA!
    running_eval = {
        'id': 'eval_run', 'status': 'running', 'project_id': 'a100_uuid', 'gpu_ids': [0],
        'parameters': {'training': {'benchmark': 'trace', 'order': 'primary', 'scale': 'r8', 'split': 'dev'}},
        'attempt_started_at': 10000,
        'milestones': {'completed': 8, 'total': 8, 'elapsed_at_stage': {'8': 80000}, 'last_at': 90000},
        'progress_timing': {'milestones': {'completed': 8, 'total': 8, 'elapsed_at_stage': {'8': 80000}, 'last_at': 90000},
                            'estimate': {'eta_seconds': None, 'observed_at': 90000, 'scope': 'run', 'source': 'protocol', 'finished': True}},
    }
    cal_eval = with_history_eta(running_eval, [], now=95000.0, peer_runs=[peer_a100_trace], machine_name='a100')
    assert cal_eval['progress_timing']['estimate']['finished'] is False
    assert cal_eval['progress_timing']['estimate']['eta_seconds'] == pytest.approx(20000.0)
