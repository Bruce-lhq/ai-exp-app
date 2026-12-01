"""Resolve a task's registered project without starting the workbench service."""
import posixpath
import re

from .db import read_documents


def text(value, field):
    if not isinstance(value, str) or not value.strip() or '\0' in value or '\n' in value:
        raise ValueError('Invalid project ' + field)
    return value


def validate_environment(value, *, task=True):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError('Project environment must be an object of string names and values')
    for key, item in value.items():
        if (not isinstance(key, str) or not key or '=' in key or not isinstance(item, str)
                or '\0' in key + item):
            raise ValueError('Environment names and values must be strings; names cannot contain = or NUL')
        if task and key.startswith('AI_EXP_TASK_'):
            raise ValueError('AI_EXP_TASK_* variables are managed by the task runner')
    return value


def select_project(config, selector=None):
    if selector is None:
        return None
    documents = read_documents(config.data_dir / 'app.sqlite3', ('projects',))
    projects = documents.get('projects', {})
    selector = text(selector, 'selector')
    if selector in projects:
        identity, project = selector, projects[selector]
    else:
        matches = [(identity, project) for identity, project in projects.items()
                   if isinstance(project, dict) and project.get('name') == selector]
        if len(matches) > 1:
            raise ValueError('Project name is ambiguous; use its project ID')
        if not matches:
            raise ValueError('Registered project not found: ' + selector)
        identity, project = matches[0]
    if not isinstance(project, dict) or not isinstance(project.get('config', {}), dict):
        raise ValueError('Invalid registered project configuration')
    path = text(project.get('remote_path'), 'remote path')
    if not path.startswith('/'):
        raise ValueError('Project remote path must be absolute')
    settings = config.local_settings
    alias = text(project.get('ssh_alias', settings['ssh_alias']), 'SSH alias')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', alias) or alias.startswith('-'):
        raise ValueError('Invalid project SSH alias')
    python = project.get('config', {}).get('python')
    if python == '':
        python = None
    if python is not None:
        python = text(python, 'Python executable')
        if '/' in python and not python.startswith('/'):
            python = posixpath.join(path, python)
    result = {'id': text(identity, 'ID'), 'name': text(project.get('name'), 'name'),
            'path': path, 'python': python, 'ssh_alias': alias,
            'fallback_python': text(settings['remote_python'], 'fallback Python executable')}
    options = project.get('config', {})
    if options.get('environment') is not None:
        result['environment'] = validate_environment(options['environment'])
    if options.get('integration') is not None:
        if not isinstance(options['integration'], dict):
            raise ValueError('Project integration must be an object')
        validate_environment(options['integration'].get('environment'))
        result['integration'] = options['integration']
    return result
