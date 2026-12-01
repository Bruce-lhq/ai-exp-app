"""Exercise actual blocking child-process streams, without opening SSH sessions."""
import base64
import hashlib
import json
from pathlib import Path
import sys

import pytest

from ai_exp_app.transport import tasks
from ai_exp_app.transport.task_results import digest
from ai_exp_app.transport.ssh import RemoteError


SERVER = r'''
import base64, hashlib, json, os, select, sys, time
from pathlib import Path
root = Path(__file__).parent
config = json.loads((root / 'server.json').read_text())
if config['mode'] == 'blocked_upload':
    time.sleep(20)
request = json.loads(sys.stdin.readline())
requests_file = root / 'requests.jsonl'
previous = requests_file.read_text().splitlines() if requests_file.exists() else []
with requests_file.open('a') as stream:
    stream.write(json.dumps(request) + '\n')
number = len(previous) + 1
mode = config['mode']
def checksum(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
def send(value):
    print(json.dumps(value), flush=True)
if mode == 'no_handshake':
    time.sleep(20)
if mode == 'always_disconnect' or mode == 'disconnect_before_accepted' and number == 1:
    raise SystemExit(0)
task = dict(task_id=request['task_id'], digest=config['digest'], state='running', keep_remote=False)
if mode == 'wrong_identity':
    task['task_id'] = 'some-other-task'
if mode == 'remote_error':
    send(dict(type='error',code='TASK_UNKNOWN',message='Cannot safely determine execution state'))
    raise SystemExit(0)
if mode == 'unsupported':
    print('Unknown command', file=sys.stderr)
    raise SystemExit(1)
files = [{'name': item['name'], 'size': len(base64.b64decode(item['data'])),
          'sha256': hashlib.sha256(base64.b64decode(item['data'])).hexdigest()} for item in config['files']]
manifest_digest = checksum(files)
task.update(exit_code=0, manifest_digest=manifest_digest)
if mode == 'already_cleaned' or mode == 'disconnect_after_ack' and number > 1:
    task.update(state='succeeded', cleaned=True)
    send(dict(type='complete', task=task, files=files))
    raise SystemExit(0)
send(dict(type='accepted', task=task))
if request.get('background'):
    raise SystemExit(0)
# During remote work, the client sends no queries or status polling.
if select.select([sys.stdin], [], [], .03)[0]:
    raise RuntimeError('Unexpected local status query while remote work is running')
if mode == 'unsafe_path':
    files[0]['name'] = '../escape'
    manifest_digest = checksum(files)
send(dict(type='manifest', task=task, files=files, manifest_digest=manifest_digest))
for item in config['files']:
    name, data = item['name'], base64.b64decode(item['data'])
    offset = request.get('resume', {}).get(name, {}).get('offset', 0)
    if mode == 'prefix_rejected':
        offset = 0
    if mode == 'corrupt':
        data = b'X' * len(data)
    if mode in ('disconnect_half', 'disconnect_mid_frame') and number == 1:
        count = max(1, len(data) // 2)
        send(dict(type='data', name=name, offset=0, data=base64.b64encode(data[:count]).decode()))
        if mode == 'disconnect_mid_frame':
            sys.stdout.write('{"type":"data","offset":')
        raise SystemExit(0)
    if data[offset:]:
        send(dict(type='data', name=name, offset=offset, data=base64.b64encode(data[offset:]).decode()))
send(dict(type='end', manifest_digest=manifest_digest))
ack = sys.stdin.readline()
(root / 'ack.json').write_text(ack)
if not ack:
    raise SystemExit(0)
assert json.loads(ack) == dict(type='ack', manifest_digest=manifest_digest)
(root / 'cleaned').touch()
if mode == 'disconnect_after_ack':
    raise SystemExit(0)
task.update(state='succeeded', cleaned=True)
send(dict(type='complete', task=task, files=files))
'''


def server(monkeypatch, tmp_path, mode='normal', files=None):
    source = tmp_path / 'server.py'
    source.write_text(SERVER)
    spec = {'script': 'test.py', 'files': [], 'args': [], 'keep_remote': False}
    payloads = files or {'task.log': '中文完成\n'.encode(), 'outputs/result.bin': b'hello\x00world'}
    (tmp_path / 'server.json').write_text(json.dumps({
        'mode': mode, 'digest': digest(spec),
        'files': [{'name': name, 'data': base64.b64encode(data).decode()} for name, data in payloads.items()]}))
    settings = {'ssh_alias': 'gpu', 'connection_mode': 'local', 'remote_agent': str(source),
                'remote_python': sys.executable, 'remote_state_dir': str(tmp_path / 'state')}
    monkeypatch.setattr(tasks, 'build_agent_argv', lambda *args: [sys.executable, str(source)])
    monkeypatch.setattr(tasks.time, 'sleep', lambda _: None)
    return settings, {'version': 1, 'action': 'run', 'task_id': 'test-id', 'spec': spec, 'background': False}, payloads


def requests(tmp_path):
    return [json.loads(line) for line in (tmp_path / 'requests.jsonl').read_text().splitlines()]


def test_foreground_one_blocking_session_verifies_before_cleanup(monkeypatch, tmp_path):
    settings, request, payloads = server(monkeypatch, tmp_path)
    events = []

    def event(frame):
        events.append(frame['type'])
        if frame['type'] == 'verified':
            assert not (tmp_path / 'ack.json').exists()
            for name, data in payloads.items():
                assert (tmp_path / 'out' / name).read_bytes() == data

    result = tasks.execute_task(settings, request, tmp_path / 'out', on_event=event)
    assert result['connection_attempts'] == 1
    assert result['cleaned'] is True
    assert (tmp_path / 'cleaned').exists()
    assert events == ['connecting', 'accepted', 'manifest', 'verified', 'complete']
    assert len(requests(tmp_path)) == 1


def test_background_returns_after_acceptance_without_result_directory(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    request['background'] = True
    result = tasks.execute_task(settings, request, tmp_path / 'out')
    assert result['state'] == 'running'
    assert result['connection_attempts'] == 1
    assert not (tmp_path / 'ack.json').exists()
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('mode', ['disconnect_half', 'disconnect_mid_frame'])
def test_interrupted_transfer_reconnects_wait_with_verified_prefix(monkeypatch, tmp_path, mode):
    settings, request, payloads = server(monkeypatch, tmp_path, mode)
    result = tasks.execute_task(settings, request, tmp_path / 'out')
    first, second = requests(tmp_path)
    assert first['action'] == 'run'
    assert second['action'] == 'wait'
    assert 'spec' not in second
    prefix = payloads['task.log'][:len(payloads['task.log']) // 2]
    assert second['resume']['task.log'] == {'offset': len(prefix), 'sha256': hashlib.sha256(prefix).hexdigest()}
    assert result['connection_attempts'] == 2
    assert (tmp_path / 'out/task.log').read_bytes() == payloads['task.log']


def test_uncertain_submission_reuses_original_id_and_identical_spec(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'disconnect_before_accepted')
    tasks.execute_task(settings, request, tmp_path / 'out')
    first, second = requests(tmp_path)
    assert first == second


def test_lost_cleanup_reply_recovers_from_verified_local_receipt(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'disconnect_after_ack')
    result = tasks.execute_task(settings, request, tmp_path / 'out')
    assert result['connection_attempts'] == 2
    assert requests(tmp_path)[1]['action'] == 'wait'
    assert result['cleaned'] is True


def test_cleaned_remote_without_verified_local_copy_is_not_success(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'already_cleaned')
    with pytest.raises(ValueError, match='no matching verified local result'):
        tasks.execute_task(settings, request, tmp_path / 'out')
    assert len(requests(tmp_path)) == 1


@pytest.mark.parametrize('mode,message', [('corrupt', 'checksum mismatch'),
                                          ('unsafe_path', 'Unsafe task result path'),
                                          ('wrong_identity', 'identity mismatch')])
def test_invalid_result_never_acknowledges_or_retries(monkeypatch, tmp_path, mode, message):
    settings, request, _ = server(monkeypatch, tmp_path, mode)
    with pytest.raises(ValueError, match=message):
        tasks.execute_task(settings, request, tmp_path / 'out')
    assert not (tmp_path / 'cleaned').exists()
    assert len(requests(tmp_path)) == 1


def test_receipt_write_failure_prevents_ack_and_is_not_a_connection_retry(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)

    def event(frame):
        if frame['type'] == 'verified':
            raise OSError('disk full writing local receipt')

    with pytest.raises(OSError, match='disk full'):
        tasks.execute_task(settings, request, tmp_path / 'out', on_event=event)
    assert not (tmp_path / 'cleaned').exists()
    assert len(requests(tmp_path)) == 1


def test_remote_unknown_execution_is_terminal_not_replayed(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'remote_error')
    with pytest.raises(RemoteError) as failure:
        tasks.execute_task(settings, request, tmp_path / 'out')
    assert failure.value.code == 'TASK_UNKNOWN'
    assert len(requests(tmp_path)) == 1


def test_old_remote_agent_is_reported_without_repeated_reconnection(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'unsupported')
    with pytest.raises(RemoteError) as failure:
        tasks.execute_task(settings, request, tmp_path / 'out')
    assert failure.value.code == 'TASK_UNSUPPORTED'
    assert len(requests(tmp_path)) == 1


def test_retry_budget_exhaustion_retains_id_and_limits_connections(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'always_disconnect')
    with pytest.raises(RemoteError, match='test-id'):
        tasks.execute_task(settings, request, tmp_path / 'out', reconnect_timeout=0)
    assert len(requests(tmp_path)) == 1


def test_initial_connection_timeout_does_not_wait_forever(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'no_handshake')
    monkeypatch.setattr(tasks, 'HANDSHAKE_TIMEOUT', .05)
    with pytest.raises(RemoteError, match='Timed out establishing'):
        tasks.execute_task(settings, request, tmp_path / 'out', reconnect_timeout=0)
    assert len(requests(tmp_path)) == 1


def test_upload_blocked_before_first_frame_obeys_handshake_timeout(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path, 'blocked_upload')
    request['spec']['data'] = 'x' * (2 * 1024 * 1024)
    monkeypatch.setattr(tasks, 'HANDSHAKE_TIMEOUT', .05)
    with pytest.raises(RemoteError, match='Timed out establishing'):
        tasks.execute_task(settings, request, tmp_path / 'out', reconnect_timeout=0)
    assert not (tmp_path / 'requests.jsonl').exists()


def test_unrelated_existing_output_and_symlinks_are_preserved(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    output = tmp_path / 'out'
    output.mkdir()
    (output / 'task.log').write_text('user original')
    with pytest.raises(ValueError, match='overwrite'):
        tasks.execute_task(settings, request, output)
    assert (output / 'task.log').read_text() == 'user original'
    (output / 'task.log').unlink()
    (output / 'outputs').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match='symbolic links'):
        tasks.execute_task(settings, request, output)
    assert not (tmp_path / 'result.bin').exists()


def test_output_directory_cannot_be_reused_for_different_task(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    tasks.execute_task(settings, request, tmp_path / 'out')
    with pytest.raises(ValueError, match='different task'):
        tasks.execute_task(settings, {**request, 'task_id': 'other'}, tmp_path / 'out')
    assert len(requests(tmp_path)) == 1


def test_output_directory_is_owned_before_first_network_attempt(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    from ai_exp_app.transport.task_results import Results
    first = Results(tmp_path / 'out', request['task_id'])
    try:
        with pytest.raises(ValueError, match='already in use'):
            tasks.execute_task(settings, request, tmp_path / 'out')
        assert not (tmp_path / 'requests.jsonl').exists()
    finally:
        first.close()
    with pytest.raises(ValueError, match='different task'):
        tasks.execute_task(settings, {**request, 'task_id': 'other'}, tmp_path / 'out')
    assert not (tmp_path / 'requests.jsonl').exists()


def test_truncated_local_manifest_cannot_claim_results_are_verified(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    tasks.execute_task(settings, request, tmp_path / 'out')
    marker = tmp_path / 'out/.ai-exp-task-transfer.json'
    damaged = json.loads(marker.read_text())
    damaged['files'] = []
    marker.write_text(json.dumps(damaged))
    configuration = json.loads((tmp_path / 'server.json').read_text())
    configuration['mode'] = 'already_cleaned'
    (tmp_path / 'server.json').write_text(json.dumps(configuration))
    with pytest.raises(ValueError, match='no matching verified local result'):
        tasks.execute_task(settings, {'version': 1, 'action': 'wait', 'task_id': request['task_id']}, tmp_path / 'out')


def test_repeat_wait_revalidates_cached_files_and_emits_verified(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    tasks.execute_task(settings, request, tmp_path / 'out')
    configuration = json.loads((tmp_path / 'server.json').read_text())
    configuration['mode'] = 'already_cleaned'
    (tmp_path / 'server.json').write_text(json.dumps(configuration))
    events = []
    wait = {'version': 1, 'action': 'wait', 'task_id': request['task_id'], 'expected_digest': digest(request['spec'])}
    tasks.execute_task(settings, wait, tmp_path / 'out', on_event=lambda frame: events.append(frame['type']))
    assert events == ['connecting', 'verified', 'complete']
    assert requests(tmp_path)[1]['expected_digest'] == digest(request['spec'])
    (tmp_path / 'out/task.log').write_bytes(b'changed locally')
    with pytest.raises(ValueError, match='no matching verified local result'):
        tasks.execute_task(settings, wait, tmp_path / 'out')


def test_shared_connection_cooldown_survives_new_client_instances(tmp_path):
    settings = {'ssh_alias': 'gpu', '_task_state_dir': str(tmp_path)}
    tasks._connection_gate(settings, 0)
    with pytest.raises(tasks.ConnectionLost, match='cooldown'):
        tasks._connection_gate(dict(settings), 0)
    tasks._connection_gate(settings, 0, failed=True)
    path = tasks._cooldown_file(settings)
    assert json.loads(path.read_text())['delay'] == 3
    tasks._connection_gate(settings, 0, failed=True)
    assert json.loads(path.read_text())['delay'] == 6


def test_saved_agent_identity_wins_over_changed_shell_environment(monkeypatch, tmp_path):
    settings, request, _ = server(monkeypatch, tmp_path)
    original = settings['remote_agent']
    monkeypatch.setenv('AI_EXP_REMOTE_AGENT', '/different/deployment/agent.pyz')
    arguments = []

    def command(alias, configuration, python_args):
        arguments.append(python_args)
        return [sys.executable, original]

    monkeypatch.setattr(tasks, 'build_agent_argv', command)
    tasks.execute_task(settings, request, tmp_path / 'out')
    assert arguments == [[original, 'task']]
