"""Project environments are frozen at submission and present before Python starts."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from ai_exp_app import cli
from ai_exp_app.cli_tasks import build_spec
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.projects.api import schema_for
from ai_exp_app.task_project import select_project
from ai_exp_remote import tasks
from ai_exp_remote.launcher import build_launch
from ai_exp_remote.projects import read_schema
from ai_exp_remote.state import AgentError, atomic_json
from ai_exp_remote.tasks_files import decode_spec


def project(tmp_path, **changes):
    path = tmp_path / 'project'
    path.mkdir(exist_ok=True)
    return {'id': 'p', 'name': 'Project', 'path': str(path), 'python': sys.executable,
            'fallback_python': sys.executable, **changes}


def task_spec(context=None, **changes):
    script = b'import json, os\nprint(json.dumps(dict(os.environ)))\n'
    result = {'script': 'job.py', 'files': [{'name': 'job.py', 'data': base64.b64encode(script).decode(),
              'sha256': hashlib.sha256(script).hexdigest()}], 'args': [], **changes}
    if context is not None:
        result['project'] = context
    return result


def submit_locally(tmp_path, monkeypatch):
    settings = {'remote_root': str(tmp_path / 'root'), 'remote_state_dir': str(tmp_path / 'state'),
                'remote_python': sys.executable}
    launches = []

    def launch(command, **kwargs):
        folder = Path(command[-1])
        specification = json.loads((folder / 'spec.json').read_text())
        launches.append(specification)
        result = subprocess.run(specification['argv'], cwd=specification['cwd'], env=specification['env'],
                                capture_output=True, text=True, check=True)
        (Path(specification['cwd']) / 'task.log').write_text(result.stdout)
        record = tasks.read_record(folder)
        record.update(state='succeeded', exit_code=0)
        atomic_json(folder / 'exit.json', {'exit_code': 0, 'at': time.time()})
        atomic_json(folder / 'task.json', record)
        return result

    # Exercise a real child from the exact persisted launch spec, without a Linux supervisor.
    monkeypatch.setattr(tasks, 'supervisor_command', lambda folder: ['test-supervisor', str(folder)])
    monkeypatch.setattr(tasks, 'subprocess', SimpleNamespace(**{**vars(subprocess), 'Popen': launch}))
    return settings, launches


def test_task_environment_precedes_child_start_and_is_frozen(tmp_path, monkeypatch):
    context = project(tmp_path, environment={'LD_LIBRARY_PATH': '{project_dir}/config-lib', 'EMPTY': ''})
    manifest = Path(context['path']) / 'workbench.project.json'
    manifest.write_text(json.dumps({'environment': {'LD_LIBRARY_PATH': '{project_dir}/manifest-lib',
        'MODEL_CACHE': '{project_dir}/cache', 'JOB_PATH': '{run_dir}', 'PYTHON_ENTRY': '{python}'}}))
    settings, launches = submit_locally(tmp_path, monkeypatch)
    specification = task_spec(context, environment={'MODEL_CACHE': 'literal/{cache}'})
    first = tasks.submit(settings, 'env-task', specification)
    assert first['state'] == 'succeeded', first
    child = json.loads((Path(first['remote_dir']) / 'task.log').read_text())
    assert child['LD_LIBRARY_PATH'] == context['path'] + '/config-lib'
    assert child['MODEL_CACHE'] == 'literal/{cache}' and child['EMPTY'] == ''
    assert child['JOB_PATH'] == first['remote_dir'] and child['PYTHON_ENTRY'] == sys.executable
    assert child['AI_EXP_TASK_ID'] == 'env-task'
    manifest.write_text('{"environment":{"LD_LIBRARY_PATH":"changed"}}')
    tasks.submit(settings, 'env-task', specification)
    assert len(launches) == 1
    assert launches[0]['env']['LD_LIBRARY_PATH'] == context['path'] + '/config-lib'


def test_project_environment_none_and_no_project_legacy_spec(tmp_path):
    context = project(tmp_path, environment=None)
    decode_spec(task_spec(context))
    decode_spec(task_spec())
    script = tmp_path / 'job.py'
    script.write_text('pass')
    args = cli.parser().parse_args(['task', 'run', str(script)])
    assert 'environment' not in build_spec(args)


@pytest.mark.parametrize('environment', [[], {'BAD=KEY': 'x'}, {'X': None}, {'X': 3}, {'X': 'bad\0value'},
                                        {'AI_EXP_TASK_OUTPUT': '/override'}])
def test_remote_task_rejects_invalid_or_managed_environment(environment, tmp_path):
    with pytest.raises(AgentError):
        decode_spec(task_spec(environment=environment))
    with pytest.raises(AgentError):
        decode_spec(task_spec(project(tmp_path, environment=environment)))


def test_task_training_placeholder_fails_before_execution_but_literal_override_works(tmp_path, monkeypatch):
    context = project(tmp_path, environment={'VISIBLE': '{gpu_ids}'})
    settings, launches = submit_locally(tmp_path, monkeypatch)
    failed = tasks.submit(settings, 'unsupported', task_spec(context))
    assert failed['state'] == 'failed' and 'gpu_ids' in failed['error']
    assert launches == []
    succeeded = tasks.submit(settings, 'overridden', task_spec(context, environment={'VISIBLE': '0'}))
    assert succeeded['state'] == 'succeeded'


def test_cli_env_is_literal_repeatable_and_changes_digest(tmp_path):
    script = tmp_path / 'job.py'
    script.write_text('pass')
    args = cli.parser().parse_args(['task', 'run', str(script), '--env', 'X=first', '--env', 'X={a}=b', '--env', 'EMPTY='])
    assert build_spec(args)['environment'] == {'X': '{a}=b', 'EMPTY': ''}
    for item in ['X', '=value', 'AI_EXP_TASK_ID=override', 'X=bad\0value']:
        args = cli.parser().parse_args(['task', 'run', str(script), '--env', item])
        with pytest.raises(ValueError):
            build_spec(args)


@pytest.mark.parametrize('configured', [None, {}])
def test_null_or_empty_config_keeps_manifest_environment(tmp_path, monkeypatch, configured):
    context = project(tmp_path, environment=configured)
    (Path(context['path']) / 'workbench.project.json').write_text('{"environment":{"LD_LIBRARY_PATH":"/library"}}')
    settings, launches = submit_locally(tmp_path, monkeypatch)
    result = tasks.submit(settings, 'null-env', task_spec(context))
    assert result['state'] == 'succeeded'
    assert launches[0]['env']['LD_LIBRARY_PATH'] == '/library'


def test_registered_integration_override_precedes_cloud_manifest(tmp_path, monkeypatch):
    context = project(tmp_path, integration={'environment': {'LD_LIBRARY_PATH': '{project_dir}/override'}})
    (Path(context['path']) / 'workbench.project.json').write_text('{"environment":{"LD_LIBRARY_PATH":"/manifest"}}')
    settings, launches = submit_locally(tmp_path, monkeypatch)
    result = tasks.submit(settings, 'profile-override', task_spec(context))
    assert result['state'] == 'succeeded'
    assert launches[0]['env']['LD_LIBRARY_PATH'] == context['path'] + '/override'


@pytest.mark.parametrize('explicit', [False, True])
def test_interpreter_command_uses_final_project_or_explicit_path(tmp_path, monkeypatch, explicit):
    context = project(tmp_path, python='task-only-python', environment={'PATH': '{project_dir}/bin'})
    executables = Path(context['path']) / 'bin'
    executables.mkdir()
    (executables / 'task-only-python').symlink_to(sys.executable)
    environment = {'PATH': str(executables)} if explicit else None
    if explicit:
        context['environment'] = {'PATH': '/unused-path'}
    settings, launches = submit_locally(tmp_path, monkeypatch)
    specification = task_spec(context, **({'environment': environment} if explicit else {}))
    result = tasks.submit(settings, 'path-python', specification)
    assert result['state'] == 'succeeded', result
    assert launches[0]['env']['PATH'] == str(executables)


@pytest.mark.parametrize('template', ['{missing}', '{python.__class__}', '{python!r}', '{python:>10}', '{broken'])
def test_invalid_config_environment_templates_fail_before_launch(tmp_path, monkeypatch, template):
    context = project(tmp_path, environment={'X': template})
    settings, launches = submit_locally(tmp_path, monkeypatch)
    result = tasks.submit(settings, 'bad-template', task_spec(context))
    assert result['state'] == 'failed' and launches == []


def test_registered_environment_rejects_invalid_values_locally(tmp_path):
    config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'settings.json')
    store = Store(tmp_path / 'app.sqlite3')
    for value in ([], {'X': None}, {'BAD=NAME': 'v'}, {'AI_EXP_TASK_ID': 'v'}):
        store.put('projects', 'p', {'id': 'p', 'name': 'Project', 'remote_path': '/project',
                                   'config': {'environment': value}})
        with pytest.raises(ValueError):
            select_project(config, 'p')


def test_registered_environment_and_integration_are_frozen_in_task_context(tmp_path):
    config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'settings.json')
    store = Store(tmp_path / 'app.sqlite3')
    options = {'environment': {'LD_LIBRARY_PATH': '{project_dir}/lib'},
               'integration': {'environment': {'CACHE': '{project_dir}/cache'}}}
    store.put('projects', 'p', {'id': 'p', 'name': 'Project', 'remote_path': '/project', 'config': options})
    context = select_project(config, 'p')
    assert context['environment'] == options['environment']
    assert context['integration'] == options['integration']
    script = tmp_path / 'job.py'
    script.write_text('pass')
    args = cli.parser().parse_args(['task', 'run', str(script)])
    assert build_spec(args, context)['project']['environment'] == options['environment']


def test_platform_and_schema_include_config_environment_overrides(tmp_path, monkeypatch):
    context = project(tmp_path, environment={'LD_LIBRARY_PATH': '{project_dir}/configured', 'EMPTY': ''})
    manifest = Path(context['path']) / 'workbench.project.json'
    manifest.write_text(json.dumps({'parameters': [], 'environment': {'LD_LIBRARY_PATH': '/manifest', 'KEEP': 'yes'}}))
    schema = read_schema(context)
    assert schema['environment'] == {'LD_LIBRARY_PATH': '{project_dir}/configured', 'KEEP': 'yes', 'EMPTY': ''}
    run = {'run_id': 'r', 'snapshot': {'path': context['path']}, 'remote_path': str(tmp_path / 'run'),
           'schema': schema, 'parameters': {'training': {}}}
    launch = build_launch(context, run, [1])
    assert launch['env']['LD_LIBRARY_PATH'] == context['path'] + '/configured'
    assert launch['env']['KEEP'] == 'yes' and launch['env']['EMPTY'] == ''
    assert launch['env']['CUDA_VISIBLE_DEVICES'] == '1'


def test_cached_schema_exposes_effective_environment_without_mutating_config(tmp_path, monkeypatch):
    store = Store(tmp_path / 'app.sqlite3')
    config = {'environment': None}
    code = {'kind': 'working_tree', 'ref': None}
    store.put('projects', 'p', {'id': 'p', 'config': config, 'code': code})
    store.put('schemas', 'p', {'fields': [], 'code': code, 'config': config,
                             'integration': {'environment': {'LD_LIBRARY_PATH': '{project_dir}/lib'}}})
    monkeypatch.setattr('ai_exp_app.projects.api.remote', lambda *args: pytest.fail('Unnecessary schema connection'))
    result = schema_for(store, 'p')
    assert result['environment'] == {'LD_LIBRARY_PATH': '{project_dir}/lib'}
    assert result['config'] == config
