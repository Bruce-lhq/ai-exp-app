import json
from types import SimpleNamespace

import pytest

from ai_exp_app import cli, cli_overview, fleet
from ai_exp_app.db import Store


def test_machine_flag_hoisted_anywhere_before_double_dash():
    p = cli.parser()
    a1 = p.parse_args(['run', 'list', '--machine', 'h100', '--compact'])
    assert a1.machine == 'h100' and a1.group == 'run' and a1.action == 'list' and a1.compact is True

    a2 = p.parse_args(['task', 'run', '-c', 'print(1)', '--machine=a100', '--', '--machine', 'kept-for-script'])
    assert a2.machine == 'a100'
    assert a2.inline_code == 'print(1)'
    assert a2.script_args == ['--machine', 'kept-for-script']


def test_fleet_overview_text_and_json(monkeypatch, capsys):
    payload = {
        'cached': False,
        'machines': [
            {
                'name': 'h100', 'label': 'H100', 'error': None, 'sampled_at': 1000.0,
                'cards': [
                    {'index': 0, 'model': 'H100', 'utilization': 0, 'used': 512, 'total': 81920, 'processes': 0},
                    {'index': 1, 'model': 'H100', 'utilization': 98, 'used': 40960, 'total': 81920, 'processes': 1},
                    {'index': 2, 'model': 'H100', 'utilization': 95, 'used': 20480, 'total': 81920, 'processes': 1},
                ],
                'active_runs': [{'id': 'r1', 'gpu_ids': [1]}],
                'queued_count': 2, 'queue_paused': True, 'failed_count': 1, 'scheduler_fresh': True,
            },
            {
                'name': 'a100-3', 'label': 'A100-3', 'error': 'ssh timeout', 'sampled_at': 900.0,
                'cards': [], 'active_runs': [], 'queued_count': 0, 'queue_paused': False, 'failed_count': 0,
            },
        ],
    }

    class FakeClient:
        def request(self, method, path, body=None):
            return self.post(path, body) if method == 'POST' else self.get(path)

        def get(self, path):
            assert path == '/api/fleet'
            return {**payload, 'cached': True}

        def post(self, path, body=None):
            assert path == '/api/fleet'
            return payload

    monkeypatch.setattr(cli, 'client_for', lambda *_: FakeClient())
    assert cli.main(['fleet']) == 0
    out = capsys.readouterr().out
    assert 'Free GPUs: 1/3' in out
    assert '0:FREE(80/80G)' in out
    assert '1:RUN(40/80G,98%)' in out
    assert '2:EXT(60/80G,95%)' in out
    assert 'q:2(PAUSED)' in out
    assert 'fail:1' in out
    assert '[ERR: ssh timeout]' in out

    assert cli.main(['fleet', '--cached', '--json']) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed['mode'] == 'cached'
    assert parsed['summary']['free_gpus'] == 1
    assert parsed['machines'][0]['cards'][0]['state'] == 'FREE'


def test_matrix_overview_diagnostics_and_collapse(monkeypatch, capsys):
    catalog = {
        'version': 1,
        'tasks': [{'id': 'trace', 'label': 'TRACE', 'orders': ['primary']}],
        'models': [{'id': 'seq', 'label': 'SeqLoRA'}, {'id': 'inc', 'label': 'IncCA'}],
        'scales': ['r8'],
        'seeds': [42, 43, 44],
        'records': [
            {'task': 'trace', 'model': 'seq', 'scale': 'r8', 'param': 'default', 'lr': 1e-4, 'split': 'dev', 'order': 'primary', 'seed': 42, 'metrics': {'AA': 81.2}},
            {'task': 'trace', 'model': 'seq', 'scale': 'r8', 'param': 'default', 'lr': 1e-4, 'split': 'test', 'order': 'primary', 'seed': 42, 'metrics': {'AA': 80.5}},
            {'task': 'trace', 'model': 'inc', 'scale': 'r8', 'param': 'default', 'lr': 3e-4, 'split': 'dev', 'order': 'primary', 'seed': 42, 'metrics': {'AA': 79.0}},
        ],
        'defaults': [
            {'task': 'trace', 'model': 'seq', 'scale': 'r8', 'param': 'default', 'lr': 1e-4, 'preferred': True},
        ],
        'stars': [],
        'activity': [
            {'task': 'trace', 'model': 'inc', 'scale': 'r8', 'param': 'default', 'split': 'dev', 'order': 'primary', 'seed': 42, 'lr': 1e-3, 'machine': 'h100', 'run_id': 'run-fail', 'status': 'failed'},
            {'task': 'trace', 'model': 'inc', 'scale': 'r8', 'param': 'default', 'split': 'dev', 'order': 'primary', 'seed': 42, 'lr': 2e-3, 'machine': 'h100', 'run_id': 'run-fail', 'status': 'failed'},
            {'task': 'trace', 'model': 'seq', 'scale': 'r8', 'param': 'default', 'split': 'test', 'order': 'primary', 'seed': 43, 'lr': 1e-4, 'machine': 'a100', 'run_id': 'run-stale', 'status': 'running', 'stale': True, 'checked_at': 100.0},
        ],
        'unavailable': [],
        'warnings': ['source conflict on something'],
    }

    class FakeClient:
        def request(self, method, path, body=None):
            return self.post(path, body) if method == 'POST' else self.get(path)

        def get(self, path):
            return {'catalog': catalog, 'saved_at': 1000.0} if path == '/api/matrix/cache' else catalog

    monkeypatch.setattr(cli, 'client_for', lambda *_: FakeClient())
    assert cli.main(['matrix', 'overview', '--cached']) == 0
    out = capsys.readouterr().out
    assert '[WARN] source conflict on something' in out
    assert '[FAIL] TRACE/r8 IncCA(default) dev primary s42 lr=0.001,0.002 [h100:run-fail]' in out
    assert '[NO_STAR] TRACE/r8 IncCA(default)' in out
    assert '[MISS_TEST] TRACE/r8 SeqLoRA(default) lr=0.0001: missing test seeds s44' in out
    assert '[STALE] TRACE/r8 SeqLoRA(default)' in out
    assert '80.5/-/-' in out

    assert cli.main(['matrix', 'overview', '--cached', '--problems']) == 0
    prob_out = capsys.readouterr().out
    assert '## SCORES' not in prob_out
    assert '[FAIL]' in prob_out


def test_monitor_overview_extracts_failure_cause_and_formats(monkeypatch, capsys):
    raw = {
        'running': [{'id': 'r-run', 'machine': 'h100', 'display_name': 'SeqLoRA · TRACE', 'gpu_ids': [0], 'progress': '50%', 'remaining': '10m'}],
        'queues': [{'machine': 'h100', 'paused': False, 'runs': [{'id': 'r-q', 'display_name': 'QueuedRun', 'gpu_count': 1}]}],
        'recent_failures': [
            {'id': 'r-fail', 'machine': 'h100', 'display_name': 'FailedRun', 'gpu_ids': [2], 'exit_code': 1, 'error': 'Process exited with code 1', 'ended_at': 1000.0},
        ],
        'machines': [{'name': 'h100', 'scheduler_fresh': True}, {'name': 'a100', 'scheduler_fresh': False}],
    }

    class FakeClient:
        def request(self, method, path, body=None):
            return self.post(path, body) if method == 'POST' else self.get(path)

        def get(self, path):
            assert path == '/api/fleet/monitor'
            return raw

    monkeypatch.setattr(cli, 'client_for', lambda *_: FakeClient())
    monkeypatch.setattr(cli_overview, 'profiles', lambda *_: {'h100': SimpleNamespace()})
    monkeypatch.setattr(cli_overview, '_fetch_failure_log_cause', lambda cfg, rid: 'torch.OutOfMemoryError: CUDA out of memory')

    assert cli.main(['monitor', 'overview']) == 0
    out = capsys.readouterr().out
    assert 'WARNING: stale scheduler heartbeat on: a100' in out
    assert '## FAILED (1)' in out
    assert 'torch.OutOfMemoryError: CUDA out of memory' in out
    assert '## RUNNING (1)' in out
    assert '## QUEUED (1)' in out


def test_fleet_monitor_overview_includes_recent_failures(tmp_path, monkeypatch):
    store = Store(tmp_path / 'app.sqlite3')
    store.put('runs', 'fail-1', {
        'id': 'fail-1', 'display_name': 'Broken Run', 'status': 'failed',
        'project_id': 'p1', 'gpu_ids': [3], 'error': 'OOM', 'exit_code': 1, 'ended_at': 2000.0,
    })
    store.put('runs', 'fail-hidden', {
        'id': 'fail-hidden', 'display_name': 'Hidden', 'status': 'failed', 'monitor_hidden': True, 'ended_at': 3000.0,
    })
    cfg = SimpleNamespace(data_dir=tmp_path, configured=True, local_settings={'ssh_alias': 'm1'})
    monkeypatch.setattr(fleet, 'profiles', lambda _: {'m1': cfg})
    result = fleet.Fleet(None).monitor_overview()
    assert [r['id'] for r in result['recent_failures']] == ['fail-1']
    assert result['recent_failures'][0]['error'] == 'OOM'
    assert result['machines'][0]['failed_count'] == 1


def test_run_retry_incremental_diff_and_dry_run(monkeypatch, capsys):
    posted = []

    class FakeClient:
        def request(self, method, path, body=None):
            return self.post(path, body) if method == 'POST' else self.get(path)

        def get(self, path):
            assert path == '/api/runs/run-1'
            return {
                'id': 'run-1',
                'project_id': 'proj-1',
                'display_name': 'SeqLoRA · TRACE · lr=1e-3',
                'gpu_count': 1,
                'code': {'kind': 'ref', 'ref': 'main'},
                'parameters': {'training': {'lr': 1e-3, 'batch_size': 4}, 'runtime': {'gpu_count': 1}},
            }

        def post(self, path, body=None):
            posted.append((path, body))
            if path.endswith('/parameters/validate'):
                return {'parameters': body['parameters'], 'errors': [], 'warnings': []}
            return {'id': 'run-2', 'status': 'queued'}

    monkeypatch.setattr(cli, 'client_for', lambda *_: FakeClient())
    assert cli.main(['run', 'retry', 'run-1', '--set', 'batch_size=2', '--dry-run']) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry['dry_run'] is True
    assert dry['changes'] == {'training.batch_size': {'from': 4, 'to': 2}}
    assert dry['parameters']['training'] == {'lr': 1e-3, 'batch_size': 2}

    assert cli.main(['run', 'retry', 'run-1', '--set', 'batch_size=2', '--start', '--request-id', 'req-fixed']) == 0
    sub = json.loads(capsys.readouterr().out)
    assert sub['id'] == 'run-2'
    assert sub['request_id'] == 'req-fixed'
    assert sub['source_run_id'] == 'run-1'
    assert posted[-1][0] == '/api/runs'
    assert posted[-1][1]['mode'] == 'start'
    assert posted[-1][1]['code'] == {'kind': 'ref', 'ref': 'main'}


def test_task_inline_code_log_tail_compact_and_multi_wait(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.json'))
    (tmp_path / 'config.json').write_text(json.dumps({
        'connection_mode': 'local', 'ssh_alias': 'local', 'remote_agent': 'agent',
        'remote_python': 'python3', 'remote_root': '/tmp', 'remote_state_dir': '/tmp', 'remote_tasks_root': '/tmp',
    }))

    captured_specs = []

    def fake_execute(settings, request, result_dir, on_event=None, reconnect_timeout=180):
        if request.get('spec'):
            captured_specs.append(request['spec'])
        if result_dir and not request.get('background'):
            result_dir.mkdir(parents=True, exist_ok=True)
            (result_dir / 'task.log').write_text('line 1\nRuntimeError: boom\n', encoding='utf-8')
        tid = request['task_id']
        if tid == 't-fail':
            return {'state': 'failed', 'exit_code': 1}
        return {'state': 'succeeded', 'exit_code': 0}

    monkeypatch.setattr('ai_exp_app.transport.tasks.execute_task', fake_execute)

    # Inline python + log_tail on failure
    assert cli.main(['task', 'run', '-c', 'print("hi")', '--task-id', 't-fail']) == 6
    res = json.loads(capsys.readouterr().out)
    assert captured_specs[-1]['script'] == 'inline.py'
    assert 'RuntimeError: boom' in res['log_tail']

    # Inline sh + --no-log-tail
    assert cli.main(['task', 'run', '--sh', 'echo ok', '--task-id', 't-ok', '--no-log-tail']) == 0
    res_ok = json.loads(capsys.readouterr().out)
    assert captured_specs[-1]['script'] == 'inline.sh'
    assert 'log_tail' not in res_ok

    # task list --compact (text table)
    assert cli.main(['task', 'list', '--compact']) == 0
    table = capsys.readouterr().out
    assert 'TASK_ID' in table and 't-ok' in table and 't-fail' in table

    # Multi-ID task wait: aggregate exit code 6 (1 succeeded, 1 failed)
    assert cli.main(['task', 'wait', 't-ok', 't-fail', '--json']) == 6
    agg = json.loads(capsys.readouterr().out)
    assert agg['complete'] is True
    assert agg['counts'] == {'total': 2, 'succeeded': 1, 'failed': 1, 'unknown': 0, 'interrupted': 0}


def test_cross_machine_hint_for_missing_task(tmp_path, monkeypatch, capsys):
    m1 = tmp_path / 'm1'
    m2 = tmp_path / 'm2'
    m1.mkdir()
    (m2 / 'tasks' / 'task-on-m2').mkdir(parents=True)
    (m2 / 'tasks' / 'task-on-m2' / 'receipt.json').write_text(json.dumps({'task_id': 'task-on-m2', 'state': 'succeeded'}))
    (m1 / 'machines.json').write_text(json.dumps({
        'm1': {'data_dir': str(m1), 'cache_root': str(m1 / 'c'), 'port': 18765, 'config_file': str(m1 / 'config.json')},
        'm2': {'data_dir': str(m2), 'cache_root': str(m2 / 'c'), 'port': 18766, 'config_file': str(m2 / 'config.json')},
    }))
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(m1))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(m1 / 'config.json'))

    assert cli.main(['task', 'show', 'task-on-m2']) == 2
    err = capsys.readouterr().err
    assert 'found on --machine m2' in err


def test_matrix_merge_preserves_base_models_and_isolates_records():
    from ai_exp_app.analysis.matrix_sources import merge
    warnings = []
    base = {
        'version': 1,
        'base_models': [
            {'id': 'Llama-3-8B-Instruct', 'label': 'Llama-3-8B-Instruct'},
            {'id': 'T5-large', 'label': 'T5-large', 'protocol': 'Standard CL only'},
        ],
        'tasks': [{'id': 'standard-cl', 'label': 'Standard CL', 'orders': ['order1']}],
        'models': [{'id': 'seq-lora', 'label': 'SeqLoRA'}],
        'scales': ['r8'],
        'records': [
            {'task': 'standard-cl', 'model': 'seq-lora', 'scale': 'r8', 'param': 'p', 'lr': 1e-4, 'split': 'dev', 'order': 'order1', 'seed': 42, 'metrics': {'AA': 80.0}, 'source': 'llama-src'},
        ],
        'defaults': [
            {'task': 'standard-cl', 'model': 'seq-lora', 'scale': 'r8', 'param': 'p', 'lr': 1e-4, 'preferred': True},
        ],
    }
    t5_src = {
        'version': 1,
        'tasks': [{'id': 'standard-cl', 'label': 'Standard CL', 'orders': ['order1']}],
        'models': [{'id': 'seq-lora', 'label': 'SeqLoRA'}],
        'scales': ['r8'],
        'records': [
            {'base_model': 'T5-large', 'task': 'standard-cl', 'model': 'seq-lora', 'scale': 'r8', 'param': 'p', 'lr': 1e-4, 'split': 'dev', 'order': 'order1', 'seed': 42, 'metrics': {'AA': 72.5}, 'source': 't5-src'},
        ],
        'defaults': [
            {'base_model': 'T5-large', 'task': 'standard-cl', 'model': 'seq-lora', 'scale': 'r8', 'param': 'p', 'lr': 3e-4, 'preferred': True},
        ],
    }
    merged = merge([('base', base), ('t5', t5_src)], warnings)
    assert warnings == []
    assert [bm['id'] for bm in merged['base_models']] == ['Llama-3-8B-Instruct', 'T5-large']
    assert len(merged['records']) == 2
    assert len(merged['defaults']) == 2

