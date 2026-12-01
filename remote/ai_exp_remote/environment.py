"""Validate and expand the environment shared by projects and managed tasks."""
import string

from .state import AgentError


def validate_environment(value, *, nullable=False, task=False):
    if value is None and nullable:
        return {}
    code = 'TASK_ENVIRONMENT' if task else 'INTEGRATION_ENVIRONMENT'
    if not isinstance(value, dict):
        raise AgentError(code, 'environment must be an object of string names and values')
    for key, item in value.items():
        if (not isinstance(key, str) or not key or '=' in key or not isinstance(item, str)
                or '\0' in key + item):
            raise AgentError(code, 'Environment names and values must be strings; names cannot contain = or NUL')
        if task and key.startswith('AI_EXP_TASK_'):
            raise AgentError(code, 'AI_EXP_TASK_* variables are managed by the task runner')
    return value


def project_environment(profile, configured=None):
    return {**validate_environment(profile.get('environment', {})),
            **validate_environment(configured, nullable=True)}


def expand_environment(environment, values):
    result = {}
    for key, value in environment.items():
        try:
            for _, name, format_spec, conversion in string.Formatter().parse(value):
                if name is not None and (name not in values or format_spec or conversion):
                    raise ValueError('Unsupported environment placeholder: ' + str(name))
            result[key] = value.format_map(values)
        except (KeyError, ValueError) as exc:
            raise AgentError('INTEGRATION_PLACEHOLDER', str(exc)) from exc
    return result
