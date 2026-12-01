import base64
import hashlib
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from ai_exp_remote import tasks
from ai_exp_remote.state import AgentError, atomic_json
from ai_exp_remote.tasks_files import canonical_digest, decode_spec, stream_files


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv('PYTHONPATH', str(Path(__file__).resolve().parents[1] / 'remote'))
    return {'remote_root': str(tmp_path / 'agent'), 'remote_tasks_root': str(tmp_path / 'root'),
            'remote_state_dir': str(tmp_path / 'state'), 'remote_python': sys.executable}


def spec(program="print('hello')", **overrides):
    content = program.encode()
    return {'script': 'job.py', 'files': [{'name': 'job.py', 'data': base64.b64encode(content).decode(),
            'sha256': hashlib.sha256(content).hexdigest()}], 'args': [], 'interpreter': None,
            'keep_remote': False, 'remote_dir': None, **overrides}


class Channel(io.StringIO):
    def __init__(self, acknowledge=True, on_frame=None):
        super().__init__()
        self.frames, self.acknowledge, self.on_frame = [], acknowledge, on_frame

    def write(self, value):
        frame = json.loads(value)
        self.frames.append(frame)
        if self.on_frame:
            self.on_frame(frame)
        return len(value)

    def readline(self, size=-1):
        if not self.acknowledge:
            return ''
        return json.dumps({'type': 'ack', 'manifest_digest': self.frames[-1]['manifest_digest']}) + '\n'


def exchange(settings, action='run', task_id='test-task', task_spec=None, **options):
    channel = Channel()
    request = dict(version=1, action=action, task_id=task_id, **options)
    if action == 'run':
        request['spec'] = task_spec or spec()
    tasks.serve(request, channel, channel, settings)
    return channel.frames


def test_foreground_streams_then_cleans_only_after_ack(settings):
    code = "import os\nfrom pathlib import Path\nPath(os.environ['AI_EXP_TASK_OUTPUT'],'result.txt').write_text('answer')\nprint('done')"
    snapshots = []
    def check(frame):
        if frame['type'] in {'manifest', 'end'}:
            work = Path(settings['remote_tasks_root']) / '.ai-exp-task-first'
            snapshots.append((work.exists(), (work / 'job.py').exists()))
    channel = Channel(on_frame=check)
    tasks.serve(dict(version=1, action='run', task_id='first', spec=spec(code)), channel, channel, settings)
    assert snapshots == [(True, False), (True, False)]
    assert [f['type'] for f in channel.frames] == ['accepted', 'manifest', 'data', 'data', 'end', 'complete']
    assert channel.frames[-1]['task']['exit_code'] == 0
    assert channel.frames[-1]['task']['cleaned'] is True
    assert not (Path(settings['remote_tasks_root']) / '.ai-exp-task-first').exists()
    result = next(f for f in channel.frames if f.get('name') == 'outputs/result.txt')
    assert base64.b64decode(result['data']) == b'answer'


def test_disconnected_client_never_authorizes_cleanup(settings):
    channel = Channel(acknowledge=False)
    tasks.serve(dict(version=1, action='run', task_id='no-ack', spec=spec()), channel, channel, settings)
    work = Path(settings['remote_tasks_root']) / '.ai-exp-task-no-ack'
    assert work.exists() and (work / 'task.log').read_text().strip() == 'hello'
    assert not (work / 'job.py').exists()
    frames = exchange(settings, action='wait', task_id='no-ack')
    assert frames[-1]['task']['cleaned'] is True


def test_repeated_id_and_cleaned_receipt_never_execute_again(settings, tmp_path):
    counter = tmp_path / 'counter'
    code = f"from pathlib import Path\np=Path({str(counter)!r})\np.write_text(p.read_text()+'x' if p.exists() else 'x')"
    first = exchange(settings, task_id='once', task_spec=spec(code))
    second = exchange(settings, task_id='once', task_spec=spec(code))
    assert counter.read_text() == 'x'
    assert [f['type'] for f in second] == ['accepted', 'complete']
    assert first[-1]['files'] == second[-1]['files']
    with pytest.raises(AgentError, match='different inputs'):
        exchange(settings, task_id='once', task_spec=spec("print('different')"))
    assert counter.read_text() == 'x'


def test_background_releases_session_then_waits_original_task(settings, tmp_path):
    gate = tmp_path / 'gate'
    code = f"import time\nfrom pathlib import Path\np=Path({str(gate)!r})\nwhile not p.exists(): time.sleep(.05)\nprint('released')"
    frames = exchange(settings, task_id='background', task_spec=spec(code), background=True)
    try:
        assert [f['type'] for f in frames] == ['accepted']
        folder = tasks.record_dir(settings, 'background')
        assert (folder / 'supervisor.json').exists()
        assert not (folder / 'exit.json').exists()
    finally:
        gate.touch()
    result = exchange(settings, action='wait', task_id='background')
    assert result[-1]['task']['state'] == 'succeeded'
    assert any(base64.b64decode(f['data']) == b'released\n' for f in result if f['type'] == 'data')


def test_failure_returns_exit_code_and_removes_program(settings):
    frames = exchange(settings, task_id='failure', task_spec=spec("import sys\nprint('failed')\nsys.exit(7)"))
    assert frames[-1]['task']['state'] == 'failed'
    assert frames[-1]['task']['exit_code'] == 7
    assert frames[-1]['task']['inputs_cleaned'] is True
    assert frames[-1]['task']['cleaned'] is True


def test_keep_remote_is_required_for_custom_directory_and_preserves_program(settings, tmp_path):
    target = tmp_path / 'new-parent' / 'nested' / 'retained'
    with pytest.raises(AgentError, match='keep-remote'):
        exchange(settings, task_id='invalid-dir', task_spec=spec(remote_dir=str(target)))
    assert not (tmp_path / 'new-parent').exists()
    frames = exchange(settings, task_id='keep', task_spec=spec(keep_remote=True, remote_dir=str(target)))
    assert frames[-1]['task']['cleaned'] is False
    assert (target / 'job.py').is_file() and (target / 'task.log').is_file()
    assert (target / 'outputs').is_dir()


def test_existing_directory_is_never_claimed(settings, tmp_path):
    target = tmp_path / 'existing'
    target.mkdir()
    (target / 'mine').write_text('preserve')
    with pytest.raises(AgentError, match='new dedicated'):
        exchange(settings, task_id='existing', task_spec=spec(keep_remote=True, remote_dir=str(target)))
    assert (target / 'mine').read_text() == 'preserve'


@pytest.mark.parametrize('name', ['../outside.py', '/tmp/outside.py', 'foo//bar.py', 'outputs/x.py', 'task.log', 'a\\b', 'drive:stream.py'])
def test_input_paths_are_validated_before_launch(settings, name):
    value = spec()
    value['script'] = name
    value['files'][0]['name'] = name
    with pytest.raises(AgentError):
        exchange(settings, task_id='unsafe', task_spec=value)
    assert not (Path(settings['remote_tasks_root']) / '.ai-exp-task-unsafe').exists()


def test_checksum_and_duplicate_input_rejected():
    value = spec()
    value['files'][0]['sha256'] = '0' * 64
    with pytest.raises(AgentError, match='checksum'):
        decode_spec(value)
    value = spec()
    value['files'].append(value['files'][0].copy())
    with pytest.raises(AgentError, match='Duplicate'):
        decode_spec(value)


def test_missing_task_wait_never_creates_program(settings):
    with pytest.raises(AgentError, match='never submits'):
        exchange(settings, action='wait', task_id='missing')
    assert not Path(settings['remote_tasks_root']).exists()


def test_unsafe_outputs_return_failure_log_without_reading_target(settings, tmp_path):
    secret = tmp_path / 'external'
    secret.write_text('unrelated')
    code = f"import os\nfrom pathlib import Path\nPath(os.environ['AI_EXP_TASK_OUTPUT'],'link').symlink_to({str(secret)!r})"
    frames = exchange(settings, task_id='symlink', task_spec=spec(code))
    assert frames[-1]['task']['state'] == 'failed'
    assert frames[-1]['task']['process_exit_code'] == 0
    assert [f['name'] for f in frames[-1]['files']] == ['task.log']
    assert secret.read_text() == 'unrelated'
    assert frames[-1]['task']['cleaned'] is True


def test_nonportable_output_path_returns_diagnostics_and_can_be_cleaned(settings):
    code = "import os\nfrom pathlib import Path\nPath(os.environ['AI_EXP_TASK_OUTPUT'],'unsafe:stream').write_text('x')"
    frames = exchange(settings, task_id='colon-output', task_spec=spec(code))
    assert frames[-1]['task']['state'] == 'failed'
    assert [f['name'] for f in frames[-1]['files']] == ['task.log']
    assert frames[-1]['task']['cleaned'] is True


def test_replaced_log_directory_still_returns_failure_diagnostics(settings):
    code = "from pathlib import Path\np=Path('task.log')\np.unlink()\np.mkdir()"
    frames = exchange(settings, task_id='log-directory', task_spec=spec(code))
    assert frames[-1]['task']['state'] == 'failed'
    assert [f['name'] for f in frames[-1]['files']] == ['task.log']
    assert frames[-1]['task']['cleaned'] is True


def test_resumed_stream_verifies_prefix_and_falls_back_to_zero(tmp_path):
    data = b'abcdef'
    (tmp_path / 'result').write_bytes(data)
    files = [{'name': 'result', 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}]
    frames = []
    stream_files(tmp_path, files, {'result': {'offset': 3, 'sha256': hashlib.sha256(b'abc').hexdigest()}}, frames.append)
    assert frames[0]['offset'] == 3 and base64.b64decode(frames[0]['data']) == b'def'
    frames.clear()
    stream_files(tmp_path, files, {'result': {'offset': 3, 'sha256': 'wrong'}}, frames.append)
    assert frames[0]['offset'] == 0 and base64.b64decode(frames[0]['data']) == data


def test_wrong_ack_and_changed_results_do_not_delete(settings):
    task = tasks.submit(settings, 'changed', spec())
    folder = tasks.record_dir(settings, 'changed')
    task = tasks.await_task(folder)
    work = Path(task['remote_dir'])
    with pytest.raises(AgentError, match='acknowledgement'):
        tasks.acknowledge(folder, 'wrong')
    (work / 'task.log').write_text('changed')
    with pytest.raises(AgentError, match='changed'):
        tasks.acknowledge(folder, task['manifest_digest'])
    assert work.exists()


def test_acknowledged_partial_cleanup_recovers_without_retransmission(settings, monkeypatch):
    tasks.submit(settings, 'cleanup', spec())
    folder = tasks.record_dir(settings, 'cleanup')
    task = tasks.await_task(folder)
    actual = tasks.shutil.rmtree
    def interrupted(path):
        (Path(path) / 'task.log').unlink()
        raise OSError('interrupted cleanup')
    monkeypatch.setattr(tasks.shutil, 'rmtree', interrupted)
    with pytest.raises(OSError, match='interrupted'):
        tasks.acknowledge(folder, task['manifest_digest'])
    assert tasks.read_record(folder)['acknowledged'] is True
    monkeypatch.setattr(tasks.shutil, 'rmtree', actual)
    frames = exchange(settings, action='wait', task_id='cleanup')
    assert [f['type'] for f in frames] == ['accepted', 'complete']
    assert frames[-1]['task']['cleaned'] is True


def test_directory_replacement_cannot_be_cleaned(settings, tmp_path):
    tasks.submit(settings, 'replace', spec())
    folder = tasks.record_dir(settings, 'replace')
    task = tasks.await_task(folder)
    work = Path(task['remote_dir'])
    original = tmp_path / 'original'
    work.rename(original)
    work.mkdir()
    (work / 'valuable').write_text('preserve')
    with pytest.raises(AgentError, match='identity'):
        tasks.acknowledge(folder, task['manifest_digest'])
    assert (work / 'valuable').read_text() == 'preserve'


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Verified /proc process identities require Linux')
def test_cancel_targets_only_owned_process(settings):
    frames = exchange(settings, task_id='cancel', task_spec=spec('import time\ntime.sleep(60)'), background=True)
    cancelled = exchange(settings, action='cancel', task_id='cancel')
    assert cancelled[-1]['task']['cancel_requested'] is True
    frames = exchange(settings, action='wait', task_id='cancel')
    assert frames[-1]['task']['state'] == 'cancelled'
    assert frames[-1]['task']['exit_code'] < 0


def test_persisted_start_without_handshake_is_never_relaunched(settings, monkeypatch):
    launches = []
    monkeypatch.setattr(tasks.subprocess, 'Popen', lambda *a, **kw: launches.append(a))
    monkeypatch.setattr(tasks, 'HANDSHAKE_TIMEOUT', 0)
    for _ in range(2):
        with pytest.raises(AgentError, match='handshake'):
            tasks.submit(settings, 'unknown', spec())
    assert len(launches) == 1


def test_unknown_state_repeated_submission_stably_refuses_replay(settings, monkeypatch):
    folder = tasks.record_dir(settings, 'unknown')
    folder.mkdir()
    atomic_json(folder / 'task.json', {'task_id': 'unknown', 'digest': canonical_digest(spec()),
                'state': 'unknown', 'error': 'Missing original supervisor'})
    monkeypatch.setattr(tasks.subprocess, 'Popen', lambda *a, **kw: pytest.fail('Replayed unknown task'))
    for _ in range(2):
        with pytest.raises(AgentError, match='Missing original supervisor') as error:
            tasks.submit(settings, 'unknown', spec())
        assert error.value.code == 'TASK_STATE_UNKNOWN'


def test_dead_supervisor_cannot_acknowledge_background_acceptance(settings, monkeypatch):
    folder = tasks.record_dir(settings, 'dead')
    folder.mkdir()
    atomic_json(folder / 'task.json', {'task_id': 'dead', 'digest': canonical_digest(spec()), 'state': 'running'})
    atomic_json(folder / 'supervisor.json', {'pid': 123})
    monkeypatch.setattr(tasks, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(tasks, 'alive', lambda record: False)
    monkeypatch.setattr(tasks.subprocess, 'Popen', lambda *a, **kw: pytest.fail('Replayed task'))
    with pytest.raises(AgentError, match='disappeared') as error:
        tasks.submit(settings, 'dead', spec())
    assert error.value.code == 'TASK_STATE_UNKNOWN'


def test_cancel_digest_mismatch_has_no_side_effect(settings):
    folder = tasks.record_dir(settings, 'identity')
    folder.mkdir()
    atomic_json(folder / 'task.json', {'task_id': 'identity', 'digest': 'correct', 'state': 'running'})
    channel = Channel()
    with pytest.raises(AgentError, match='saved input identity'):
        tasks.serve(dict(version=1, action='cancel', task_id='identity', expected_digest='wrong'), channel, channel, settings)
    assert not (folder / 'cancel-requested').exists()
    assert tasks.read_record(folder)['state'] == 'running'


def test_manifest_digest_is_canonical():
    files = [{'name': '中文', 'size': 0, 'sha256': hashlib.sha256(b'').hexdigest()}]
    assert canonical_digest(files) == hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
