import base64
import hashlib
import json
import os
from pathlib import Path
import stat

import pytest

from ai_exp_remote import tasks_files
from ai_exp_remote.state import AgentError
from test_remote_tasks import exchange, settings, spec


def put(path, data=b'deployed', mode=0o640):
    return {'path': str(path), 'data': base64.b64encode(data).decode(),
            'sha256': hashlib.sha256(data).hexdigest(), 'mode': mode}


def test_put_is_available_before_program_and_survives_temporary_cleanup(settings, tmp_path):
    target = tmp_path / 'project folder' / 'nested' / 'module.py'
    code = f"from pathlib import Path\nassert Path({str(target)!r}).read_text() == 'deployed'\nprint('ready')"
    frames = exchange(settings, task_id='deploy', task_spec=spec(code, put=[put(target)]))
    task = frames[-1]['task']
    assert task['state'] == 'succeeded' and task['cleaned']
    assert task['put'] == [{'path': str(target), 'sha256': hashlib.sha256(b'deployed').hexdigest(),
                            'size': 8, 'mode': 0o640, 'status': 'done'}]
    assert target.read_bytes() == b'deployed'
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_put_overwrites_regular_file_atomically_and_preserves_permissions(settings, tmp_path, monkeypatch):
    target = tmp_path / 'module.py'
    target.write_bytes(b'old')
    target.chmod(0o751)
    from ai_exp_remote import tasks_put
    original = os.replace
    replacements = []

    def replace(source, destination, **kwargs):
        if Path(destination) == target:
            assert target.read_bytes() == b'old'
            assert Path(source).read_bytes() == b'new'
            replacements.append(True)
        return original(source, destination, **kwargs)

    monkeypatch.setattr(tasks_put.os, 'replace', replace)
    result = exchange(settings, task_id='replace', task_spec=spec(put=[put(target, b'new', 0o600)]))[-1]['task']
    assert replacements == [True] and target.read_bytes() == b'new'
    assert stat.S_IMODE(target.stat().st_mode) == 0o751
    assert result['put'][0]['mode'] == 0o751


def test_same_id_never_redeploys_after_program_changes_target(settings, tmp_path):
    target = tmp_path / 'module.py'
    code = f"from pathlib import Path\nPath({str(target)!r}).write_text('updated by program')"
    value = spec(code, put=[put(target)])
    exchange(settings, task_id='once-put', task_spec=value)
    exchange(settings, task_id='once-put', task_spec=value)
    assert target.read_text() == 'updated by program'


def test_failed_second_put_reports_partial_deployment_without_launch(settings, tmp_path, monkeypatch):
    from ai_exp_remote import tasks_put
    first, second, ran = (tmp_path / name for name in ('first.py', 'second.py', 'ran'))
    original = tasks_put.put_file

    def fail_second(item):
        if item['path'] == str(second):
            raise OSError('simulated disk full')
        return original(item)

    monkeypatch.setattr(tasks_put, 'put_file', fail_second)
    value = spec(f"from pathlib import Path\nPath({str(ran)!r}).touch()", put=[put(first), put(second)])
    frames = exchange(settings, task_id='partial-put', task_spec=value)
    result = frames[-1]['task']
    assert result['state'] == 'failed' and 'disk full' in result['error']
    assert [row['status'] for row in result['put']] == ['done', 'failed']
    assert first.read_bytes() == b'deployed' and not second.exists() and not ran.exists()
    first.write_text('later change')
    exchange(settings, task_id='partial-put', task_spec=value)
    assert first.read_text() == 'later change'


def test_all_destinations_preflighted_before_first_put(settings, tmp_path):
    first, directory = tmp_path / 'first.py', tmp_path / 'directory'
    directory.mkdir()
    result = exchange(settings, task_id='preflight', task_spec=spec(put=[put(first), put(directory)]))[-1]['task']
    assert result['state'] == 'failed' and not first.exists()
    assert all(row['status'] == 'pending' for row in result['put'])


def test_invalid_interpreter_does_not_deploy_files(settings, tmp_path):
    target = tmp_path / 'module.py'
    result = exchange(settings, task_id='bad-interpreter-put',
                      task_spec=spec(interpreter=str(tmp_path / 'missing-python'), put=[put(target)]))[-1]['task']
    assert result['state'] == 'failed' and 'not an executable' in result['error']
    assert result['put'][0]['status'] == 'pending' and not target.exists()


def test_write_intent_is_persisted_before_each_deployment(settings, tmp_path, monkeypatch):
    from ai_exp_remote import tasks_put
    targets = [tmp_path / 'first.py', tmp_path / 'second.py']
    record = Path(settings['remote_state_dir']) / 'tasks' / 'put-intent' / 'task.json'
    original, seen = tasks_put.put_file, []

    def inspect_intent(item):
        states = [row['status'] for row in json.loads(record.read_text())['put']]
        seen.append(states)
        return original(item)

    monkeypatch.setattr(tasks_put, 'put_file', inspect_intent)
    exchange(settings, task_id='put-intent', task_spec=spec(put=[put(path) for path in targets]))
    assert seen == [['writing', 'pending'], ['done', 'writing']]


@pytest.mark.parametrize('target_kind', ['link', 'parent-link', 'task-work', 'task-record', 'double-slash-record'])
def test_put_rejects_links_and_task_owned_paths(settings, tmp_path, target_kind):
    outside = tmp_path / 'outside'
    outside.mkdir()
    existing = outside / 'file.py'
    existing.write_bytes(b'preserve')
    task_id = 'protected-' + target_kind
    if target_kind == 'link':
        target = tmp_path / 'link.py'
        target.symlink_to(existing)
    elif target_kind == 'parent-link':
        link = tmp_path / 'linked'
        link.symlink_to(outside, target_is_directory=True)
        target = link / 'file.py'
    elif target_kind == 'task-work':
        target = Path(settings['remote_tasks_root']) / ('.ai-exp-task-' + task_id) / 'job.py'
    else:
        target = Path(settings['remote_state_dir']) / 'tasks' / 'other-task' / 'task.json'
        if target_kind == 'double-slash-record':
            target = '/' + str(target)
    result = exchange(settings, task_id=task_id, task_spec=spec(put=[put(target)]))[-1]['task']
    assert result['state'] == 'failed' and result['put'][0]['status'] == 'pending'
    assert existing.read_bytes() == b'preserve'


@pytest.mark.parametrize('paths', [
    ['relative.py'], ['/'], ['/folder/'], ['/folder/../file'], ['/same.py', '/same.py'],
    ['/parent', '/parent/child.py'],
])
def test_invalid_put_paths_rejected_before_creating_task(settings, paths):
    with pytest.raises(AgentError):
        exchange(settings, task_id='invalid-put', task_spec=spec(put=[put(path) for path in paths]))
    assert not (Path(settings['remote_tasks_root']) / '.ai-exp-task-invalid-put').exists()


def test_put_checksums_and_combined_upload_limit_are_validated(settings, tmp_path, monkeypatch):
    target = tmp_path / 'deploy.py'
    value = spec(put=[put(target)])
    value['put'][0]['sha256'] = '0' * 64
    with pytest.raises(AgentError, match='checksum'):
        exchange(settings, task_id='bad-put-hash', task_spec=value)
    monkeypatch.setattr(tasks_files, 'UPLOAD_LIMIT', 20)
    with pytest.raises(AgentError, match='32 MiB'):
        exchange(settings, task_id='put-limit', task_spec=spec(put=[put(target, b'x' * 20)]))
    assert not target.exists()
