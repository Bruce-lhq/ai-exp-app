"""A command shares recovery wall time, while each healthy result stream stays alive."""
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from ai_exp_app.transport import run_wait, wait_budget
from ai_exp_app.transport.ssh import RemoteError
from ai_exp_app.transport.tasks import _connection_gate
from ai_exp_app.transport.wait_budget import ReconnectBudget


def test_budget_charges_union_of_recovery_intervals_and_pauses_when_all_healthy(monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(wait_budget, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    budget = ReconnectBudget(10)
    budget.enter('a')
    clock.now = 3; budget.enter('b')
    clock.now = 7; budget.leave('a')
    assert budget.remaining() == 3  # Seven elapsed seconds, not 7 + 4 per-stream seconds.
    clock.now = 9; budget.leave('b')
    assert budget.snapshot() == {'limit_seconds': 10, 'consumed_seconds': 9,
                                 'remaining_seconds': 1, 'recovering_count': 0}
    clock.now = 500
    assert budget.remaining() == 1
    budget.enter('c'); budget.enter('c')
    clock.now = 501; budget.leave('c')
    assert budget.remaining() == 0 and budget.snapshot()['recovering_count'] == 0


SERVER = r'''
import json, os, sys, time
from pathlib import Path
request = json.loads(sys.stdin.readline())
root = Path(__file__).parent
identity = request['run_id']
(root / (identity + '.pid')).write_text(str(os.getpid()))
with (root / (identity + '.requests')).open('a') as out: out.write(json.dumps(request) + '\n')
if identity == 'silent':
    time.sleep(30)
run = {'run_id': identity, 'status': 'running'}
cursor = request.get('cursor') or {'run_id': identity, 'attempt_id': 'original'}
def send(kind): print(json.dumps({'type': kind, 'run': run, 'cursor': cursor}), flush=True)
send('accepted'); send('bound')
if identity == 'drop' and len((root / (identity + '.requests')).read_text().splitlines()) == 1:
    raise SystemExit(1)
if identity == 'healthy': time.sleep(.8)
if identity == 'quiet': time.sleep(30)
run.update(status='completed', success=True, exit_code=0)
send('complete')
'''


def settings(tmp_path, monkeypatch):
    script = tmp_path / 'server.py'
    script.write_text(SERVER)
    monkeypatch.setattr(run_wait, 'build_agent_argv', lambda *args: [sys.executable, str(script)])
    return {'ssh_alias': 'test', 'connection_mode': 'local', 'remote_state_dir': str(tmp_path),
            'remote_agent': str(script), 'remote_python': sys.executable}


def test_healthy_stream_outlives_shared_budget_exhaustion_elsewhere(tmp_path, monkeypatch):
    config = settings(tmp_path, monkeypatch)
    budget, accepted = ReconnectBudget(.4), threading.Event()
    def event(frame):
        if frame['type'] == 'accepted': accepted.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        healthy = pool.submit(run_wait.wait_run, config, {'run_id': 'healthy'},
                              reconnect_budget=budget, on_event=event)
        assert accepted.wait(1)
        missing = pool.submit(run_wait.wait_run, config, {'run_id': 'silent'}, reconnect_budget=budget)
        with pytest.raises(RemoteError) as error:
            missing.result(timeout=2)
        assert error.value.code == 'RUN_WAIT_CONNECTION'
        assert healthy.result(timeout=2)['success']
    assert budget.remaining() == 0 and budget.snapshot()['recovering_count'] == 0
    assert len((tmp_path / 'silent.requests').read_text().splitlines()) == 1


def test_two_silent_streams_consume_one_shared_deadline(tmp_path, monkeypatch):
    config = settings(tmp_path, monkeypatch)
    # Distinct sources can have the same run ID; budget ownership is not keyed by ID.
    budget = ReconnectBudget(.25)
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        waits = [pool.submit(run_wait.wait_run, config, {'run_id': 'silent'}, reconnect_budget=budget)
                 for _ in range(2)]
        for future in waits:
            with pytest.raises(RemoteError, match='Shared reconnect budget exhausted'):
                future.result(timeout=2)
    assert time.monotonic() - started < 1.5
    assert budget.snapshot()['consumed_seconds'] == .25


def test_cancellation_closes_only_wait_channel_and_clears_recovery(tmp_path, monkeypatch):
    config = settings(tmp_path, monkeypatch)
    budget, stop, accepted = ReconnectBudget(10), threading.Event(), threading.Event()
    def event(frame):
        if frame['type'] == 'bound': accepted.set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_wait.wait_run, config, {'run_id': 'quiet'},
                             reconnect_budget=budget, stop_event=stop, on_event=event)
        assert accepted.wait(1)
        stopped_at = time.monotonic(); stop.set()
        with pytest.raises(KeyboardInterrupt):
            future.result(timeout=2)
    assert time.monotonic() - stopped_at < 1.5
    assert budget.snapshot()['recovering_count'] == 0
    requests = (tmp_path / 'quiet.requests').read_text().splitlines()
    assert len(requests) == 1 and json.loads(requests[0]) == {'run_id': 'quiet'}


def test_shared_reconnect_keeps_cursor_and_stops_charging_when_accepted(tmp_path, monkeypatch):
    config = settings(tmp_path, monkeypatch)
    budget = ReconnectBudget(5)
    original = run_wait._shared_delay
    monkeypatch.setattr(run_wait, '_shared_delay', lambda seconds, *args: original(.01, *args))
    result = run_wait.wait_run(config, {'run_id': 'drop'}, reconnect_budget=budget)
    rows = [json.loads(line) for line in (tmp_path / 'drop.requests').read_text().splitlines()]
    assert result['success'] and result['connection_attempts'] == 2
    assert rows[1]['cursor'] == {'run_id': 'drop', 'attempt_id': 'original'}
    assert budget.snapshot()['recovering_count'] == 0 and budget.remaining() > 4


def test_existing_cross_process_cooldown_remains_cancellable(tmp_path, monkeypatch):
    config = {'ssh_alias': 'test', 'connection_mode': 'ssh', '_task_state_dir': str(tmp_path)}
    _connection_gate(config, 0)  # Reserve the real task gate's next slot.
    budget, stop = ReconnectBudget(10), threading.Event()
    monkeypatch.setattr(run_wait, 'build_agent_argv', lambda *args: pytest.fail('Connected during cooldown'))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_wait.wait_run, config, {'run_id': 'r'}, reconnect_budget=budget, stop_event=stop)
        stop.set()
        with pytest.raises(KeyboardInterrupt):
            future.result(timeout=2)
    assert budget.snapshot()['recovering_count'] == 0


def test_unlimited_recovery_budget_keeps_running_and_writes_strict_json(monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(wait_budget, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    budget = ReconnectBudget(float('inf'))
    budget.enter('channel')
    clock.now = 86_400
    run_wait._check_budget(budget)
    assert budget.remaining() == float('inf')
    result = json.loads(json.dumps(budget.snapshot(), allow_nan=False))
    assert result == {'limit_seconds': None, 'remaining_seconds': None,
                      'consumed_seconds': 86_400, 'recovering_count': 1}
