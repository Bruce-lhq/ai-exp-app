"""Choose a task interpreter during the original cloud submission."""
import os
from pathlib import Path
import posixpath
import shutil

from .state import AgentError
from .environment import expand_environment, project_environment, validate_environment
from .projects import integration, validate_profile


def text(value, field):
    if not isinstance(value, str) or not value.strip() or '\0' in value or '\n' in value:
        raise AgentError('TASK_PROJECT', 'Invalid task project ' + field)
    return value


def validate_project(value):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {'id', 'name', 'path', 'python', 'fallback_python', 'environment', 'integration'}:
        raise AgentError('TASK_PROJECT', 'Invalid task project context')
    for field in ('id', 'name', 'path', 'fallback_python'):
        text(value.get(field), field)
    if not value['path'].startswith('/'):
        raise AgentError('TASK_PROJECT', 'Task project path must be absolute')
    if value.get('python') is not None:
        text(value['python'], 'Python executable')
    validate_environment(value.get('environment'), nullable=True, task=True)
    if value.get('integration') is not None:
        validate_profile(value['integration'])
        validate_environment(value['integration'].get('environment', {}), task=True)
    return value


def executable(value, project=None, *, search_path=None, check_command=True):
    if not isinstance(value, str) or not value.strip() or '\0' in value or '\n' in value:
        raise AgentError('TASK_INTERPRETER', 'Interpreter must name an executable')
    if '/' in value:
        if not value.startswith('/'):
            if project is None:
                raise AgentError('TASK_INTERPRETER', 'Use an absolute interpreter path, a PATH executable, or --project')
            value = posixpath.join(project['path'], value)
        available = Path(value).is_file() and os.access(value, os.X_OK)
    else:
        available = not check_command or shutil.which(value, path=search_path) is not None
    if not available:
        raise AgentError('TASK_INTERPRETER', 'Interpreter is not an executable file: ' + value)
    # Keep the venv entry path: resolving its symlink could bypass that environment.
    return value


def resolve_interpreter(settings, spec, *, check_commands=True):
    project = validate_project(spec.get('project'))
    if spec.get('interpreter') is not None:
        return executable(spec['interpreter'], project, check_command=check_commands), 'explicit'
    if not spec['script'].endswith('.py'):
        return 'bash', 'shell'
    if project is not None:
        if project.get('python'):
            return executable(project['python'], project, check_command=check_commands), 'project_config'
        candidate = posixpath.join(project['path'], '.venv/bin/python')
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate, 'project_venv'
        return executable(project['fallback_python'], check_command=check_commands), 'workspace'
    return settings['remote_python'], 'workspace'


def resolve_environment(spec, interpreter, work):
    project = spec.get('project')
    declared = {}
    values = {'python': interpreter, 'run_dir': str(work)}
    if project is not None:
        profile = integration(project['path'], project.get('integration'))
        declared = project_environment(profile, project.get('environment'))
        validate_environment(declared, task=True)
        values['project_dir'] = project['path']
    explicit = validate_environment(spec.get('environment', {}), task=True)
    # Explicit --env values are literal and can replace training-only templates.
    declared = {key: value for key, value in declared.items() if key not in explicit}
    return {**expand_environment(declared, values), **explicit}
