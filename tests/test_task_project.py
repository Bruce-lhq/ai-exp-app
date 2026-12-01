"""Task project lookup stays local; interpreter discovery uses the existing submission."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from ai_exp_app.config import Config
from ai_exp_app.db import Store, read_documents
from ai_exp_app.task_project import select_project
from ai_exp_remote.state import AgentError
from ai_exp_remote.tasks_project import resolve_interpreter, validate_project


@pytest.fixture
def registry(tmp_path):
    config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'settings.json')
    config.save_local_settings({'remote_python': sys.executable, 'ssh_alias': 'workspace'})
    store = Store(tmp_path / 'app.sqlite3')
    project = {'id': 'p1', 'name': 'Research project', 'ssh_alias': 'project-host',
               'remote_path': '/cloud/code with spaces', 'config': {'python': '.venv/bin/python'}}
    store.put('projects', project['id'], project)
    return config, store, project


def test_selection_by_id_or_unique_name(registry):
    config, _, _ = registry
    by_id = select_project(config, 'p1')
    assert by_id == select_project(config, 'Research project')
    assert by_id == {'id': 'p1', 'name': 'Research project', 'path': '/cloud/code with spaces',
                     'python': '/cloud/code with spaces/.venv/bin/python',
                     'ssh_alias': 'project-host', 'fallback_python': sys.executable}
    assert select_project(config) is None


def test_exact_id_wins_and_duplicate_names_are_rejected(registry):
    config, store, project = registry
    store.put('projects', 'p2', {**project, 'id': 'p2'})
    assert select_project(config, 'p1')['id'] == 'p1'
    with pytest.raises(ValueError, match='ambiguous'):
        select_project(config, 'Research project')
    with pytest.raises(ValueError, match='not found'):
        select_project(config, 'missing')


def test_no_database_is_created_for_task_lookup(tmp_path):
    config = Config(tmp_path, tmp_path / 'cache', config_file=tmp_path / 'settings.json')
    assert select_project(config) is None
    with pytest.raises(ValueError, match='not found'):
        select_project(config, 'missing')
    assert list(tmp_path.iterdir()) == []


def test_read_only_registry_includes_committed_wal_records(registry):
    config, _, project = registry
    database = config.data_dir / 'app.sqlite3'
    with sqlite3.connect(database) as writer:
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('INSERT INTO documents VALUES (?, ?, ?)',
                       ('projects', 'from-wal', json.dumps({**project, 'id': 'from-wal', 'name': 'From WAL'})))
        writer.commit()
        assert database.with_name(database.name + '-wal').stat().st_size > 0
        assert read_documents(database, ('projects',))['projects']['from-wal']['name'] == 'From WAL'
        assert select_project(config, 'from-wal')['id'] == 'from-wal'


@pytest.mark.parametrize('changes', [
    {'remote_path': 'relative'}, {'remote_path': '/cloud/\0bad'},
    {'ssh_alias': '-host'}, {'ssh_alias': 'host name'}, {'config': []},
    {'config': {'python': 42}}, {'config': {'python': 'python\ncommand'}},
])
def test_invalid_registered_context_fails_before_submission(registry, changes):
    config, store, project = registry
    store.put('projects', 'p1', {**project, **changes})
    with pytest.raises(ValueError):
        select_project(config, 'p1')


def project_context(tmp_path, **changes):
    return {'id': 'p1', 'name': 'Research', 'path': str(tmp_path / 'project'),
            'python': None, 'fallback_python': sys.executable, **changes}


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\nexit 0\n')
    path.chmod(0o755)
    return str(path)


def test_explicit_interpreter_wins_project_and_shell_defaults(tmp_path):
    project = project_context(tmp_path, python='/missing/project/python')
    settings = {'remote_python': '/unused/workspace/python'}
    assert resolve_interpreter(settings, {'script': 'job.py', 'project': project, 'interpreter': sys.executable}) == (sys.executable, 'explicit')
    assert resolve_interpreter(settings, {'script': 'job.sh', 'project': project}) == ('bash', 'shell')
    assert resolve_interpreter(settings, {'script': 'job.sh', 'project': project, 'interpreter': sys.executable}) == (sys.executable, 'explicit')


def test_project_configuration_absolute_relative_or_path_command(tmp_path):
    settings = {'remote_python': '/unused/workspace/python'}
    entry = executable(tmp_path / 'project' / '.env' / 'python')
    for configured in (entry, '.env/python'):
        project = project_context(tmp_path, python=configured)
        assert resolve_interpreter(settings, {'script': 'job.py', 'project': project}) == (entry, 'project_config')
    project = project_context(tmp_path, python='sh')
    assert resolve_interpreter(settings, {'script': 'job.py', 'project': project}) == ('sh', 'project_config')


def test_explicit_relative_interpreter_needs_project_and_keeps_path(tmp_path):
    settings = {'remote_python': sys.executable}
    entry = executable(tmp_path / 'project' / '.env' / 'python')
    spec = {'script': 'job.py', 'interpreter': '.env/python'}
    with pytest.raises(AgentError, match='--project'):
        resolve_interpreter(settings, spec)
    assert resolve_interpreter(settings, {**spec, 'project': project_context(tmp_path)}) == (entry, 'explicit')


def test_venv_symlink_keeps_venv_entry_and_fallback_is_frozen(tmp_path):
    project = project_context(tmp_path)
    entry = Path(project['path']) / '.venv/bin/python'
    entry.parent.mkdir(parents=True)
    entry.symlink_to(sys.executable)
    settings = {'remote_python': '/different/current/workspace/python'}
    assert resolve_interpreter(settings, {'script': 'job.py', 'project': project}) == (str(entry), 'project_venv')
    entry.unlink()
    assert resolve_interpreter(settings, {'script': 'job.py', 'project': project}) == (sys.executable, 'workspace')
    entry.write_text('not executable')
    assert resolve_interpreter(settings, {'script': 'job.py', 'project': project}) == (sys.executable, 'workspace')


def test_bad_explicit_or_configured_interpreter_does_not_silently_fallback(tmp_path):
    settings = {'remote_python': sys.executable}
    with pytest.raises(AgentError, match='executable') as failure:
        resolve_interpreter(settings, {'script': 'job.py', 'interpreter': str(tmp_path / 'missing')})
    assert failure.value.code == 'TASK_INTERPRETER'
    with pytest.raises(AgentError, match='executable'):
        resolve_interpreter(settings, {'script': 'job.py', 'project': project_context(tmp_path, python='/missing/python')})


def test_legacy_no_project_fallback_is_not_newly_probed():
    assert resolve_interpreter({'remote_python': '/configured/python'}, {'script': 'job.py'}) == ('/configured/python', 'workspace')
    assert resolve_interpreter({'remote_python': '/configured/python'}, {'script': 'job.sh'}) == ('bash', 'shell')


@pytest.mark.parametrize('changes', [
    {'path': 'relative'}, {'path': '/x\0y'}, {'python': 7},
    {'fallback_python': None}, {'name': ''}, {'id': ''}, {'ssh_alias': 'unexpected'},
])
def test_remote_context_is_validated(tmp_path, changes):
    with pytest.raises(AgentError):
        validate_project(project_context(tmp_path, **changes))


def test_remote_none_project_is_supported():
    assert validate_project(None) is None
