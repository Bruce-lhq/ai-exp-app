"""Task mode never starts the polling workbench and preserves its identity on recovery."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import types

import pytest

from ai_exp_app import cli
from ai_exp_app.config import Config
from ai_exp_app.cli_tasks import spec_digest


@pytest.fixture
def task_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'workspace'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.json'))
    monkeypatch.setattr(cli, 'client_for', lambda *_: pytest.fail('Task command started the polling API service'))
    monkeypatch.setattr(cli, 'service_module', lambda: pytest.fail('Task command started the polling service'))
    calls = []

    def execute(settings, request, output, *, on_event=None, reconnect_timeout=180):
        calls.append((settings, request, output, reconnect_timeout))
        task = {'task_id': request['task_id'], 'state': 'running', 'remote_dir': '/tasks/' + request['task_id']}
        if 'spec' in request:
            task['digest'] = spec_digest(request['spec'])
        if on_event:
            receipt = tmp_path / 'workspace/tasks' / request['task_id'] / 'receipt.json'
            assert json.loads(receipt.read_text())['task_id'] == request['task_id']
            on_event({'type': 'accepted', 'task': task})
        if request.get('background') or request['action'] == 'cancel':
            return task
        task.update(state='succeeded', exit_code=0, cleaned=True)
        if on_event:
            on_event({'type': 'verified', 'task': task, 'files': [], 'manifest_digest': 'verified'})
        return task

    fake = types.ModuleType('ai_exp_app.transport.tasks')
    fake.execute_task = execute
    monkeypatch.setitem(sys.modules, 'ai_exp_app.transport.tasks', fake)

    def invoke(*args):
        code = cli.main(list(args))
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else None, captured.err

    script = tmp_path / 'task.py'
    script.write_text('print("done")\n')
    return invoke, calls, script, fake


def test_foreground_receipt_before_connect_and_args_after_options(task_cli, tmp_path):
    invoke, calls, script, _ = task_cli
    extra = tmp_path / 'input.json'
    extra.write_text('{"a":1}')
    target = tmp_path / 'results'
    code, result, error = invoke('task', 'run', str(script), '--task-id', 'front',
        '--input', str(extra), '--output', str(target), '--', '--name', 'a b', '$(literal)')
    assert code == 0 and result['results_verified']
    assert result['output'] == str(target) and not target.is_file()
    assert 'Task ID: front' in error
    assert len(calls) == 1 and calls[0][1]['background'] is False
    spec = calls[0][1]['spec']
    assert spec['args'] == ['--name', 'a b', '$(literal)']
    assert base64.b64decode(spec['files'][1]['data']) == extra.read_bytes()


def test_background_exits_and_wait_uses_saved_connection_without_resubmit(task_cli, tmp_path):
    invoke, calls, script, _ = task_cli
    Config.load().save_local_settings({'ssh_alias': 'original'})
    code, result, _ = invoke('task', 'run', str(script), '--background', '--task-id', 'bg')
    assert code == 0 and result['state'] == 'running' and not result.get('results_verified')
    assert not (tmp_path / 'workspace/tasks/bg/results').exists()
    Config.load().save_local_settings({'ssh_alias': 'different-host'})
    assert invoke('task', 'wait', 'bg')[0] == 0
    assert len(calls) == 2
    assert calls[1][0]['ssh_alias'] == 'original'
    assert calls[1][1]['action'] == 'wait' and 'spec' not in calls[1][1]


def test_list_show_are_local_receipts_and_task_content_collision_is_rejected(task_cli):
    invoke, calls, script, _ = task_cli
    assert invoke('task', 'run', str(script), '--task-id', 'same', '--background')[0] == 0
    assert invoke('task', 'show', 'same')[1]['last_event'] == 'accepted'
    rows = invoke('task', 'list')[1]
    assert len(rows) == 1 and 'connection' not in rows[0]
    script.write_text('print("changed")')
    assert invoke('task', 'run', str(script), '--task-id', 'same')[0] == 2
    assert len(calls) == 1


def test_background_known_prelaunch_failure_returns_nonzero(task_cli):
    invoke, _, script, module = task_cli

    def fail(settings, request, output, **kwargs):
        return {'task_id': request['task_id'], 'state': 'failed', 'exit_code': -1,
                'error': 'Interpreter is not an executable file: /missing/python'}

    module.execute_task = fail
    code, receipt, _ = invoke('task', 'run', str(script), '--background', '--task-id', 'rejected')
    assert code == 6 and receipt['state'] == 'failed'
    assert invoke('task', 'show', 'rejected')[1]['error'] == receipt['error']


def test_remote_directory_requires_keep_and_invalid_inputs_never_connect(task_cli, tmp_path):
    invoke, calls, script, _ = task_cli
    assert invoke('task', 'run', str(script), '--remote-dir', '/keep')[0] == 2
    assert invoke('task', 'run', str(script), '--input', str(script))[0] == 2
    assert invoke('task', 'run', str(script), '--task-id', '../escape')[0] == 2
    link = tmp_path / 'linked.py'
    link.symlink_to(script)
    assert invoke('task', 'run', str(link))[0] == 2
    assert invoke('task', 'wait', 'missing')[0] == 2
    assert not calls
    assert invoke('task', 'run', str(script), '--keep-remote', '--remote-dir', '/keep')[0] == 0
    assert calls[0][1]['spec']['keep_remote']


def test_connection_failure_keeps_original_id_and_receipt(task_cli):
    invoke, calls, script, module = task_cli
    def fail(*args, **kwargs):
        raise OSError('connection lost')
    module.execute_task = fail
    code, _, error = invoke('task', 'run', str(script), '--task-id', 'uncertain')
    assert code == 3 and 'Task ID: uncertain' in error
    assert invoke('task', 'show', 'uncertain')[1]['state'] == 'prepared'


@pytest.mark.parametrize('error_code,label', [
    ('TASK_ERROR', 'Cloud task error'),
    ('TASK_DIRECTORY_EXISTS', 'Cloud task error'),
    ('TASK_CONNECTION', 'Connection error'),
])
def test_remote_error_preserves_code_and_distinguishes_connection(task_cli, error_code, label):
    from ai_exp_app.transport.ssh import RemoteError
    invoke, _, script, module = task_cli
    message = "[Errno 2] No such file or directory: '/cloud/retained'"

    def fail(*args, **kwargs):
        raise RemoteError(error_code, message)

    module.execute_task = fail
    code, _, error = invoke('task', 'run', str(script), '--task-id', 'remote-error')
    assert code == 3
    assert f'{label} [{error_code}]: {message}' in error
    assert 'Connection/service error' not in error


def test_program_failure_is_nonzero_but_keeps_verified_result(task_cli):
    invoke, _, script, module = task_cli
    original = module.execute_task
    def fail(*args, **kwargs):
        return {**original(*args, **kwargs), 'exit_code': 7, 'state': 'failed'}
    module.execute_task = fail
    code, result, _ = invoke('task', 'run', str(script))
    assert code == 6 and result['exit_code'] == 7 and result['results_verified']


def test_failed_alternate_output_keeps_default_verified_location(task_cli, tmp_path):
    invoke, calls, script, module = task_cli
    first = invoke('task', 'run', str(script), '--task-id', 'saved')[1]
    original = module.execute_task
    def missing(*args, **kwargs):
        raise ValueError('Remote results were cleaned; no matching verified local result exists')
    module.execute_task = missing
    assert invoke('task', 'wait', 'saved', '--output', str(tmp_path / 'empty'))[0] == 3
    module.execute_task = original
    assert invoke('task', 'wait', 'saved')[0] == 0
    assert str(calls[-1][2]) == first['verified_output']


def test_interrupt_preserves_task_and_does_not_cancel(task_cli):
    invoke, calls, script, module = task_cli
    def interrupt(settings, request, *args, **kwargs):
        calls.append(request)
        raise KeyboardInterrupt
    module.execute_task = interrupt
    code, result, error = invoke('task', 'run', str(script), '--task-id', 'interrupted')
    assert code == 130 and result['last_event'] == 'interrupted'
    assert len(calls) == 1 and calls[0]['action'] == 'run'
    assert 'not cancelled' in error


def test_cancel_uses_saved_identity_and_explicit_confirmation(task_cli):
    invoke, calls, script, _ = task_cli
    invoke('task', 'run', str(script), '--task-id', 'cancel-me', '--background')
    assert invoke('task', 'cancel', 'cancel-me')[0] == 5
    assert len(calls) == 1
    assert invoke('task', 'cancel', 'cancel-me', '--yes')[0] == 0
    assert calls[-1][1]['action'] == 'cancel' and calls[-1][1]['task_id'] == 'cancel-me'
    assert calls[-1][1]['expected_digest'] == spec_digest(calls[0][1]['spec'])
    assert invoke('task', 'show', 'cancel-me')[1]['last_event'] == 'cancel_requested'


def test_late_cancel_reply_does_not_overwrite_concurrent_completed_wait(task_cli):
    invoke, _, script, module = task_cli
    invoke('task', 'run', str(script), '--task-id', 'race', '--background')
    def cancel_reply(settings, request, *args, **kwargs):
        from ai_exp_app.cli_tasks import read_receipt, save_receipt
        path = Config.load().data_dir / 'tasks/race/receipt.json'
        record = read_receipt(path)
        record.update(state='cancelled', exit_code=-15, results_verified=True, last_event='complete')
        save_receipt(path, record)
        return {'task_id': 'race', 'state': 'running', 'cancel_requested': True}
    module.execute_task = cancel_reply
    code, result, _ = invoke('task', 'cancel', 'race', '--yes')
    assert code == 0 and result['state'] == 'cancelled' and result['exit_code'] == -15
    assert result['results_verified'] and result['last_event'] == 'complete'
    assert result['last_cancel_request_at']


def test_task_root_setting_is_absolute_and_survives_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.json'))
    config = Config.load(tmp_path)
    assert config.save_local_settings({'remote_tasks_root': '/srv/tasks'})['remote_tasks_root'] == '/srv/tasks'
    with pytest.raises(ValueError, match='绝对'):
        config.save_local_settings({'remote_tasks_root': 'relative'})


def test_put_uploads_direct_targets_without_changing_temporary_inputs(task_cli, tmp_path):
    invoke, calls, script, _ = task_cli
    deployed = tmp_path / 'module:source.py'
    deployed.write_text('value = 42')
    deployed.chmod(0o751)
    attached = tmp_path / 'settings.json'
    attached.write_text('{}')
    code, _, _ = invoke('task', 'run', str(script), '--input', str(attached),
                        '--put', str(deployed) + ':/project with spaces/code:version.py')
    assert code == 0 and len(calls) == 1
    value = calls[0][1]['spec']
    assert [item['name'] for item in value['files']] == [script.name, attached.name]
    assert value['put'] == [{'path': '/project with spaces/code:version.py',
                            'sha256': hashlib.sha256(deployed.read_bytes()).hexdigest(),
                            'data': base64.b64encode(deployed.read_bytes()).decode(), 'mode': 0o751}]


@pytest.mark.parametrize('destinations', [
    ['relative.py'], ['/'], ['/.'], ['//.'], ['/folder/'], ['/a/../b.py'], ['/a\\b.py'],
    ['/code.py', '/code.py'], ['/code.py', '//code.py'], ['/code.py', '/code.py/child'],
])
def test_put_invalid_targets_fail_before_connection(task_cli, tmp_path, destinations):
    invoke, calls, script, _ = task_cli
    arguments = ['task', 'run', str(script)]
    for destination in destinations:
        arguments.extend(['--put', str(script) + ':' + destination])
    assert invoke(*arguments)[0] == 2
    assert not calls


def test_put_and_inputs_share_upload_budget(task_cli, tmp_path, monkeypatch):
    from ai_exp_app import cli_tasks
    invoke, calls, script, _ = task_cli
    deployed = tmp_path / 'large.py'
    deployed.write_bytes(b'x' * 100)
    monkeypatch.setattr(cli_tasks, 'MAX_INPUT_BYTES', script.stat().st_size + 99)
    assert invoke('task', 'run', str(script), '--put', str(deployed) + ':/code.py')[0] == 2
    assert not calls


@pytest.mark.parametrize('environment_config', [{}, {
    'environment': {'LD_LIBRARY_PATH': '{project_dir}/lib'},
    'integration': {'environment': {'CACHE': '{project_dir}/cache'}},
}])
def test_project_selection_and_connection_are_frozen_on_retry(task_cli, tmp_path, environment_config):
    from ai_exp_app.db import Store
    invoke, calls, script, _ = task_cli
    store = Store(Config.load().data_dir / 'app.sqlite3')
    project = {'id': 'p', 'name': 'Project with spaces', 'ssh_alias': 'project-host',
               'remote_path': '/work/project', 'config': {'python': '.venv/bin/python', **environment_config}}
    store.put('projects', 'p', project)
    arguments = ('task', 'run', str(script), '--project', project['name'], '--task-id', 'project-task')
    code, receipt, _ = invoke(*arguments)
    assert code == 0 and calls[0][0]['ssh_alias'] == 'project-host'
    assert calls[0][1]['spec']['project']['path'] == '/work/project'
    original_spec = calls[0][1]['spec']
    store.put('projects', 'p', {**project, 'ssh_alias': 'other', 'config': {'python': '/other/python'}})
    Config.load().save_local_settings({'ssh_alias': 'changed-default'})
    assert invoke(*arguments)[0] == 0
    assert calls[1][0]['ssh_alias'] == 'project-host'
    assert calls[1][1]['spec'] == original_spec
    assert invoke(*arguments, '--interpreter', '/different/python')[0] == 2
    assert invoke(*arguments, '--env', 'LD_LIBRARY_PATH=/changed')[0] == 2
    assert invoke('task', 'run', str(script), '--project', 'another', '--task-id', 'project-task')[0] == 2
    assert len(calls) == 2


def test_project_missing_is_local_error_and_explicit_interpreter_is_preserved(task_cli):
    from ai_exp_app.db import Store
    invoke, calls, script, _ = task_cli
    assert invoke('task', 'run', str(script), '--project', 'missing')[0] == 2
    assert not calls
    store = Store(Config.load().data_dir / 'app.sqlite3')
    store.put('projects', 'p', {'id': 'p', 'name': 'Project', 'ssh_alias': 'gpu',
                              'remote_path': '/work/project', 'config': {'python': '.venv/bin/python'}})
    assert invoke('task', 'run', str(script), '--project', 'p', '--interpreter', '/chosen/python')[0] == 0
    assert calls[0][1]['spec']['interpreter'] == '/chosen/python'
