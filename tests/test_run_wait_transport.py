"""Blocking child-process streams: the waiter never sends status polls."""
import json
from pathlib import Path
import sys

import pytest

from ai_exp_app.transport import run_wait
from ai_exp_app.transport.ssh import RemoteError
from ai_exp_app.transport.wait_budget import ReconnectBudget


SERVER = r'''
import json, select, sys, time
from pathlib import Path
root = Path(__file__).parent
mode = (root / 'mode').read_text()
request = json.loads(sys.stdin.readline())
path = root / 'requests.jsonl'
previous = path.read_text().splitlines() if path.exists() else []
with path.open('a') as stream:
    stream.write(json.dumps(request) + '\n')
number = len(previous) + 1
def send(value):
    print(json.dumps(value), flush=True)
if mode == 'timeout':
    time.sleep(20)
if mode == 'unsupported':
    print('Unknown command', file=sys.stderr)
    raise SystemExit(1)
if mode == 'error':
    send({'type':'error', 'code':'RUN_NOT_FOUND', 'message':'Run does not exist'})
    raise SystemExit(0)
if mode == 'disconnect':
    raise SystemExit(0)
cursor = {'run_id': request['run_id'], 'created_at': 1, 'attempt_id': None}
if request.get('cursor'):
    cursor = request['cursor']
run = {'run_id': request['run_id'], 'status': 'queued'}
if mode == 'wrong_id':
    run['run_id'] = 'unrelated'
send({'type':'accepted', 'run':run, 'cursor':cursor})
if mode == 'drop_before_bound' and number == 1:
    raise SystemExit(0)
cursor = {**cursor, 'attempt_id':'attempt-one'}
send({'type':'bound', 'run':{**run,'status':'running'}, 'cursor':cursor})
if mode == 'drop_after_bound' and number == 1:
    raise SystemExit(0)
if select.select([sys.stdin], [], [], .03)[0]:
    raise RuntimeError('Local client unexpectedly sent a status poll')
send({'type':'heartbeat'})
run.update(status='failed' if mode == 'failure' else 'completed',
           success=mode != 'failure', exit_code=7 if mode == 'failure' else 0)
if mode == 'bad_success':
    run['exit_code'] = None
send({'type':'complete','run':run,'cursor':cursor})
'''


def server(tmp_path, monkeypatch, mode='normal'):
    script = tmp_path / 'server.py'
    script.write_text(SERVER)
    (tmp_path / 'mode').write_text(mode)
    monkeypatch.setattr(run_wait, 'build_agent_argv', lambda *a: [sys.executable, str(script)])
    monkeypatch.setattr(run_wait.time, 'sleep', lambda _: None)
    return {'ssh_alias': 'test', 'connection_mode': 'local', 'remote_agent': str(script),
            'remote_python': sys.executable, 'remote_state_dir': str(tmp_path / 'state')}


def requests(tmp_path):
    return [json.loads(row) for row in (tmp_path / 'requests.jsonl').read_text().splitlines()]


def test_single_channel_waits_with_no_local_status_queries(tmp_path, monkeypatch):
    settings = server(tmp_path, monkeypatch)
    events = []
    result = run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'}, on_event=events.append)
    assert result['success'] and result['connection_attempts'] == 1
    assert [item['type'] for item in events] == ['connecting', 'accepted', 'bound', 'complete']
    assert len(requests(tmp_path)) == 1


@pytest.mark.parametrize('mode,attempt', [('drop_before_bound', None), ('drop_after_bound', 'attempt-one')])
def test_reconnect_preserves_cloud_cursor_without_submitting(tmp_path, monkeypatch, mode, attempt):
    settings = server(tmp_path, monkeypatch, mode)
    result = run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'})
    assert result['connection_attempts'] == 2
    first, second = requests(tmp_path)
    assert 'cursor' not in first
    assert second['cursor'] == {'run_id': 'experiment', 'created_at': 1, 'attempt_id': attempt}
    assert 'spec' not in second and 'action' not in second


def test_failure_is_returned_as_a_result(tmp_path, monkeypatch):
    settings = server(tmp_path, monkeypatch, 'failure')
    result = run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'})
    assert not result['success'] and result['exit_code'] == 7


@pytest.mark.parametrize('mode,code', [('error', 'RUN_NOT_FOUND'), ('unsupported', 'RUN_WAIT_UNSUPPORTED')])
def test_cloud_errors_are_not_retried(tmp_path, monkeypatch, mode, code):
    settings = server(tmp_path, monkeypatch, mode)
    with pytest.raises(RemoteError) as exc:
        run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'})
    assert exc.value.code == code and len(requests(tmp_path)) == 1


@pytest.mark.parametrize('mode', ['wrong_id', 'bad_success'])
def test_invalid_cloud_result_cannot_be_success(tmp_path, monkeypatch, mode):
    settings = server(tmp_path, monkeypatch, mode)
    with pytest.raises(ValueError):
        run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'})
    assert len(requests(tmp_path)) == 1


@pytest.mark.parametrize('mode', ['disconnect', 'timeout'])
def test_connection_budget_exhaustion_returns_original_identity(tmp_path, monkeypatch, mode):
    settings = server(tmp_path, monkeypatch, mode)
    monkeypatch.setattr(run_wait, 'HANDSHAKE_TIMEOUT', .05)
    with pytest.raises(RemoteError, match='experiment') as exc:
        run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'}, reconnect_timeout=0)
    assert exc.value.code == 'RUN_WAIT_CONNECTION' and len(requests(tmp_path)) == 1


def test_local_receipt_error_is_not_retried(tmp_path, monkeypatch):
    settings = server(tmp_path, monkeypatch)
    def event(frame):
        if frame['type'] == 'accepted':
            raise OSError('disk full')
    with pytest.raises(OSError, match='disk full'):
        run_wait.wait_run(settings, {'version': 1, 'run_id': 'experiment'}, on_event=event)
    assert len(requests(tmp_path)) == 1


BATCH_SERVER = r'''
import json, sys, time
from pathlib import Path
root = Path(__file__).parent
wire = json.loads(sys.stdin.readline())
path = root / 'requests.jsonl'
previous = path.read_text().splitlines() if path.exists() else []
with path.open('a') as stream:
    stream.write(json.dumps(wire) + '\n')
assert wire['version'] == 2
def emit(kind, identity=None, **fields):
    print(json.dumps(dict(type=kind, run_id=identity, **fields)), flush=True)
if (root / 'mode').read_text() == 'unsupported':
    emit('error', code='PROTOCOL_VERSION', message='Unsupported run wait request')
    raise SystemExit(0)
if (root / 'mode').read_text() == 'drop':
    raise SystemExit(0)

for request in wire['runs']:
    identity = request['run_id']
    if identity == 'unknown':
        emit('error', identity, code='RUN_NOT_FOUND', message='Run does not exist')
        continue
    cursor = {'run_id':identity, 'attempt_id':'attempt-'+identity}
    if previous:
        assert request['cursor'] == cursor
    run = {'run_id':identity, 'status':'running'}
    emit('accepted', identity, run=run, cursor=cursor)
    emit('heartbeat', identity)
    if (root / 'mode').read_text() == 'partial_handshake':
        time.sleep(.5)
    if not previous and identity == 'interrupted':
        raise SystemExit(0)
    run.update(status='completed', success=True, exit_code=0)
    emit('complete', identity, run=run, cursor=cursor)
    if (root / 'mode').read_text() == 'partial_handshake':
        raise SystemExit(0)
'''


def shared_server(tmp_path, monkeypatch, mode='normal'):
    settings = server(tmp_path, monkeypatch, mode)
    Path(settings['remote_agent']).write_text(BATCH_SERVER)
    monkeypatch.setattr(run_wait, '_shared_delay', lambda *_: None)
    return settings


def wait_shared(settings, ids, budget=5):
    events = []
    run_wait.wait_runs(settings, [{'version': 1, 'run_id': identity} for identity in ids],
                       on_event=lambda identity, frame: events.append((identity, frame)),
                       reconnect_budget=ReconnectBudget(budget), stop_event=None)
    return events


def test_nine_waits_share_one_channel_and_errors_are_scoped(tmp_path, monkeypatch):
    settings = shared_server(tmp_path, monkeypatch)
    ids = [*map(str, range(8)), 'unknown']
    events = wait_shared(settings, ids)
    assert len(requests(tmp_path)) == 1
    assert [request['run_id'] for request in requests(tmp_path)[0]['runs']] == ids
    assert [identity for identity, event in events if event['type'] == 'complete'] == ids[:-1]
    assert [(identity, event['code']) for identity, event in events if event['type'] == 'error'] == [
        ('unknown', 'RUN_NOT_FOUND')]


def test_shared_reconnect_excludes_finished_ids_and_keeps_cursor(tmp_path, monkeypatch):
    settings = shared_server(tmp_path, monkeypatch)
    events = wait_shared(settings, ['finished', 'interrupted'])
    first, second = requests(tmp_path)
    assert [request['run_id'] for request in first['runs']] == ['finished', 'interrupted']
    assert second['runs'] == [{'version': 1, 'run_id': 'interrupted',
                               'cursor': {'run_id': 'interrupted', 'attempt_id': 'attempt-interrupted'}}]
    assert [(identity, event['connection_attempts']) for identity, event in events
            if event['type'] == 'complete'] == [('finished', 1), ('interrupted', 2)]


def test_old_agent_is_reported_without_legacy_fanout(tmp_path, monkeypatch):
    settings = shared_server(tmp_path, monkeypatch, 'unsupported')
    with pytest.raises(RemoteError) as exc:
        wait_shared(settings, ['one', 'two'])
    assert exc.value.code == 'RUN_WAIT_BATCH_UNSUPPORTED'
    assert [wire['version'] for wire in requests(tmp_path)] == [2]


def test_generic_disconnect_never_fans_out_to_legacy_connections(tmp_path, monkeypatch):
    settings = shared_server(tmp_path, monkeypatch, 'drop')
    # Force one failed attempt followed by exhaustion, without a real backoff.
    def exhaust(*_):
        raise run_wait.ConnectionLost('Stopped local test after one transport failure')
    monkeypatch.setattr(run_wait, '_shared_delay', exhaust)
    with pytest.raises(RemoteError) as exc:
        wait_shared(settings, ['one', 'two'])
    assert exc.value.code == 'RUN_WAIT_CONNECTION'
    assert [wire['version'] for wire in requests(tmp_path)] == [2]


def test_bound_sibling_can_finish_after_shared_handshake_budget_expires(tmp_path, monkeypatch):
    settings = shared_server(tmp_path, monkeypatch, 'partial_handshake')
    events = wait_shared(settings, ['bound', 'unbound'], budget=.35)
    outcomes = [(identity, event['type']) for identity, event in events
                if event['type'] in {'complete', 'error'}]
    assert outcomes == [('unbound', 'error'), ('bound', 'complete')]
    assert len(requests(tmp_path)) == 1
