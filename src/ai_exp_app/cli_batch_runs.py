"""Reviewable experiment batches with fixed inputs and recoverable request IDs."""
import copy
import itertools
import json
import re
import uuid
from urllib.parse import quote

from .client import APIError
from .cli_workbench import NOT_HANDLED

MAX_ITEMS = 1000
ID_PATTERN = r'[A-Za-z0-9_-]{1,100}'


def register(commands, leaf):
    from .cli import positive_int
    command = leaf(commands, 'plan', 'Expand and validate experiments without submitting', ('project_id',))
    source = command.add_mutually_exclusive_group(required=True)
    source.add_argument('--preset', help='Exact parameter group ID or unique name')
    source.add_argument('--parameters', help='Parameter JSON file, or - for stdin')
    command.add_argument('--set', action='append', default=[], metavar='NAME=JSON_OR_TEXT')
    command.add_argument('--gpu-count', type=positive_int)
    code = command.add_mutually_exclusive_group()
    code.add_argument('--ref'); code.add_argument('--working-tree', action='store_true')
    expansion = command.add_mutually_exclusive_group()
    expansion.add_argument('--matrix', help='Cartesian JSON object: parameter -> list of values')
    expansion.add_argument('--cases', help='JSON list of {name, set: {...}, gpu_count?}')
    command.add_argument('--mode', choices=['queue', 'start'], default='queue')
    command.add_argument('--name', help='Experiment name prefix')
    command.add_argument('--output', '-o', required=True)
    command.add_argument('--force', action='store_true')
    for action in ('submit', 'status'):
        command = leaf(commands, action, 'Submit a saved run plan' if action == 'submit' else 'Inspect every request in a saved run plan', export=True)
        command.add_argument('--file', required=True)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(ID_PATTERN, value) is not None


def validate_code(code):
    if not isinstance(code, dict) or set(code) - {'kind', 'ref'}:
        raise ValueError('Plan code must contain kind and ref')
    if code.get('kind') == 'working_tree' and code.get('ref') is None:
        return {'kind': 'working_tree', 'ref': None}
    if code.get('kind') == 'ref' and isinstance(code.get('ref'), str) and code['ref'].strip():
        return {'kind': 'ref', 'ref': code['ref']}
    raise ValueError('Plan code must select working_tree or a nonempty ref')


def parameters(value, wrapped=False):
    if not isinstance(value, dict):
        raise ValueError('Parameters must be a JSON object')
    if 'resume' in value or 'resume_ticket' in value:
        raise ValueError('Batch plans start new experiments; use run resume for verified checkpoints')
    if wrapped and 'parameters' in value:
        return parameters(value['parameters'])
    if wrapped and 'training' in value:
        if set(value) - {'training', 'runtime', 'source', 'warnings', 'errors'}:
            raise ValueError('Unknown parameter export fields')
        if value.get('errors'):
            raise ValueError('Parameter export contains errors; fix them before planning')
        value = {key: value[key] for key in ('training', 'runtime') if key in value}
    if 'training' not in value:
        if 'runtime' in value:
            raise ValueError('Grouped parameters require both training and runtime objects')
        value = {'training': value, 'runtime': {'gpu_count': 1}}
    if (not isinstance(value.get('training'), dict) or not isinstance(value.get('runtime'), dict)
            or set(value) - {'training', 'runtime'}):
        raise ValueError('Parameters require training and runtime objects')
    count = value['runtime'].get('gpu_count')
    if type(count) is not int or count < 1:
        raise ValueError('runtime.gpu_count must be a positive integer')
    canonical(value)
    return copy.deepcopy(value)


def checked_plan(value):
    if not isinstance(value, dict) or value.get('kind') != 'run-batch' or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('Expected a version 1 run-batch plan')
    if set(value) - {'kind', 'version', 'batch_id', 'project_id', 'mode', 'code', 'items', 'summary', 'validation_warnings'}:
        raise ValueError('Unknown run-batch plan fields')
    if not valid_id(value.get('batch_id')) or not valid_id(value.get('project_id')):
        raise ValueError('Plan batch_id and project_id must be valid IDs')
    if not isinstance(value.get('mode'), str) or value['mode'] not in {'queue', 'start'}:
        raise ValueError('Plan mode must be queue or start')
    validate_code(value.get('code'))
    items = value.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError(f'Plan must contain 1–{MAX_ITEMS} items')
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {'request_id', 'display_name', 'parameters'}:
            raise ValueError('Plan items require request_id, display_name and parameters')
        if not valid_id(item['request_id']) or item['request_id'] in seen:
            raise ValueError('Plan request IDs must be valid and unique')
        seen.add(item['request_id'])
        if not isinstance(item['display_name'], str) or not item['display_name'].strip():
            raise ValueError('Plan experiment names must not be empty')
        if not isinstance(item['parameters'], dict) or set(item['parameters']) != {'training', 'runtime'}:
            raise ValueError('Plan parameters must be normalized training/runtime objects')
        parameters(item['parameters'])
    canonical(value)
    return copy.deepcopy(value)


def cases_for(args):
    from .cli import document
    if args.matrix:
        matrix = document(args.matrix)
        if not isinstance(matrix, dict) or not matrix:
            raise ValueError('Matrix must be a nonempty object of parameter value lists')
        size = 1
        for key, values in matrix.items():
            if not isinstance(key, str) or not key or not isinstance(values, list) or not values:
                raise ValueError('Each matrix parameter needs a nonempty list of values')
            if len({canonical(value) for value in values}) != len(values):
                raise ValueError('Matrix contains duplicate values for ' + key)
            size *= len(values)
            if size > MAX_ITEMS:
                raise ValueError(f'Batch expansion exceeds {MAX_ITEMS} experiments')
        return [{'set': dict(zip(matrix, values))} for values in itertools.product(*matrix.values())]
    cases = document(args.cases) if args.cases else [{'set': {}}]
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_ITEMS:
        raise ValueError(f'Cases must contain 1–{MAX_ITEMS} objects')
    for case in cases:
        if not isinstance(case, dict) or set(case) - {'name', 'set', 'gpu_count'} or not isinstance(case.get('set'), dict):
            raise ValueError('Each case requires set: {...}, with optional name and gpu_count')
        if any(not isinstance(key, str) or not key for key in case['set']):
            raise ValueError('Case parameter names must not be empty')
        if 'name' in case and (not isinstance(case['name'], str) or not case['name'].strip()):
            raise ValueError('Case names must not be empty')
        if 'gpu_count' in case and (type(case['gpu_count']) is not int or case['gpu_count'] < 1):
            raise ValueError('Case gpu_count must be a positive integer')
        canonical(case)
    return cases


def validation(client, plan, frozen=False):
    errors, normalized, warnings = [], [], []
    path = '/api/projects/' + quote(plan['project_id'], safe='') + '/parameters/validate'
    for index, item in enumerate(plan['items']):
        try:
            result = client.post(path, {'parameters': copy.deepcopy(item['parameters']), 'code': plan['code']})
            if result.get('errors'):
                raise APIError(422, result['errors'])
            if result.get('warnings'):
                warnings.append({'request_id': item['request_id'], 'display_name': item['display_name'],
                                 'warnings': result['warnings']})
            value = parameters(result['parameters'])
            if frozen and canonical(value) != canonical(item['parameters']):
                raise ValueError('Validation would change saved parameters; create and review a new plan')
            normalized.append({**item, 'parameters': value})
        except (APIError, ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            errors.append({'index': index + 1, 'request_id': item['request_id'],
                           'display_name': item['display_name'], 'error': getattr(exc, 'detail', str(exc))})
            if isinstance(exc, (OSError, RuntimeError)) or isinstance(exc, APIError) and exc.status >= 500:
                break
    return normalized, errors, warnings


def plan_runs(args, client):
    from .cli import code_selection, document
    base = '/api/projects/' + quote(args.project_id, safe='')
    if args.preset:
        saved = client.get(base + '/presets')
        matches = [row for row in saved if row['id'] == args.preset]
        if not matches:
            matches = [row for row in saved if row['name'] == args.preset]
        if len(matches) != 1:
            raise ValueError('Preset must match one ID or one unique name: ' + args.preset)
        initial, name = parameters(matches[0]['parameters']), matches[0]['name']
    else:
        initial, name = parameters(document(args.parameters), wrapped=True), args.project_id
    for setting in args.set:
        if '=' not in setting or not setting.split('=', 1)[0]:
            raise ValueError('--set requires NAME=VALUE')
        key, value = setting.split('=', 1)
        try: value = json.loads(value)
        except ValueError: pass
        initial['training'][key] = value
    cases = cases_for(args)
    body = {'refresh': False}
    if code_selection(args): body['code'] = code_selection(args)
    schema = client.post(base + '/schema', body)
    code = validate_code(schema.get('code'))
    worker = schema.get('integration', {}).get('runtime', {}).get('workers_parameter')
    prefix = args.name if args.name is not None else name
    if not isinstance(prefix, str) or not prefix.strip():
        raise ValueError('Batch name prefix must not be empty')
    items = []
    for index, case in enumerate(cases):
        value = copy.deepcopy(initial)
        value['training'].update(copy.deepcopy(case['set']))
        count = case.get('gpu_count', args.gpu_count)
        if count is not None:
            value['runtime']['gpu_count'] = count
            if worker: value['training'][worker] = count
        items.append({'request_id': str(uuid.uuid4()),
                      'display_name': prefix.strip() + ' · ' + case.get('name', str(index + 1).zfill(3)),
                      'parameters': value})
    plan = {'kind': 'run-batch', 'version': 1, 'batch_id': str(uuid.uuid4()),
            'project_id': args.project_id, 'mode': args.mode, 'code': code, 'items': items,
            'summary': f'{len(items)} experiments planned; mode={args.mode}; no training submitted'}
    normalized, errors, warnings = validation(client, plan)
    if errors: raise APIError(422, {'validation_errors': errors, 'submitted': 0})
    if warnings: plan['summary'] += f'; review warnings for {len(warnings)} experiment(s)'
    return checked_plan({**plan, 'items': normalized, 'validation_warnings': warnings})


def assert_same_run(run, plan, item):
    expected = {'project_id': plan['project_id'], 'mode': plan['mode'], 'code': plan['code'],
                'display_name': item['display_name'], 'parameters': item['parameters']}
    if not isinstance(run, dict) or (run.get('run_id') or run.get('id')) != item['request_id']:
        raise ValueError('Request response does not identify the planned experiment')
    if any(canonical(run.get(key)) != canonical(value) for key, value in expected.items()):
        raise ValueError('An existing request/run has different saved inputs; do not reuse its ID')
    return run


def refresh_inventory(client, context):
    if context.get('refresh_error') is not None:
        raise context['refresh_error']
    if not context['refreshed']:
        try:
            connection = client.post('/api/connection/refresh')
            if not connection.get('connected'):
                raise APIError(502, connection)
        except (APIError, ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            context['refresh_error'] = exc
            raise
        context['refreshed'] = True


def existing_run(client, plan, item, context):
    identity = quote(item['request_id'], safe='')
    previous = client.get('/api/requests/' + identity)
    if previous is not None:
        if not isinstance(previous, dict) or not isinstance(previous.get('result'), dict):
            raise ValueError('Unrecognized request status; cannot determine submission outcome')
        return assert_same_run(previous['result'], plan, item), 'receipt'
    # Remote idempotency receipts are bounded; null alone is not evidence that
    # submission never happened. Refresh the run inventory once per invocation.
    refresh_inventory(client, context)
    try:
        run = client.get('/api/runs/' + identity)
    except APIError as exc:
        if exc.status == 404:
            return None, 'inventory'
        raise
    return assert_same_run(run, plan, item), 'inventory'


def batch_result(plan, rows, exit_code=0, **extra):
    from .cli_batch import BatchResult
    counts = {state: sum(row['state'] == state for row in rows)
              for state in ('submitted', 'unknown', 'not_attempted', 'not_observed')}
    summary = f"{counts['submitted']}/{len(rows)} submitted; {counts['unknown']} unknown; {counts['not_attempted']} not attempted; {counts['not_observed']} not observed"
    if counts['not_observed']:
        summary += '; absence does not prove that no remote submission occurred'
    return BatchResult({'batch_id': plan['batch_id'], 'summary': summary, 'counts': counts, 'items': rows, **extra}, exit_code)


def execute(args, client, plan):
    rows = [{'request_id': item['request_id'], 'display_name': item['display_name'], 'state': 'not_attempted'}
            for item in plan['items']]
    warnings = []
    if args.action == 'submit':
        try:
            client.post('/api/projects/' + quote(plan['project_id'], safe='') + '/schema',
                        {'refresh': True, 'code': plan['code']})
        except (APIError, ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            return batch_result(plan, rows, 3 if isinstance(exc, (OSError, RuntimeError)) else 4,
                                preflight_error=getattr(exc, 'detail', str(exc)))
        _, errors, warnings = validation(client, plan, frozen=True)
        if errors: return batch_result(plan, rows, 4, validation_errors=errors, validation_warnings=warnings)
    context, exit_code = {'refreshed': False}, 0
    for item, row in zip(plan['items'], rows):
        try:
            run, source = existing_run(client, plan, item, context)
            if run is not None:
                row.update(submission_confirmed=True, recovered=True)
                if source == 'receipt':
                    row['receipt_status'] = run.get('status')
                    if args.action == 'status':
                        refresh_inventory(client, context)
                        latest = client.get('/api/runs/' + quote(item['request_id'], safe=''))
                        if not isinstance(latest, dict) or (latest.get('run_id') or latest.get('id')) != item['request_id']:
                            raise ValueError('Current run response does not identify the planned experiment')
                        row['run_status'] = latest.get('status')
                else:
                    row['run_status'] = run.get('status')
                row['state'] = 'submitted'
            elif args.action == 'status':
                row['state'] = 'not_observed'
                exit_code = 4
            else:
                body = {'project_id': plan['project_id'], 'mode': plan['mode'], 'code': plan['code'],
                        **item, 'run_id': item['request_id']}
                result = client.post('/api/runs', body)
                assert_same_run(result, plan, item)
                row.update(state='submitted', run_status=result.get('status'), recovered=False)
        except (APIError, ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            row.update(state='unknown', error=getattr(exc, 'detail', str(exc)))
            exit_code = 3 if isinstance(exc, (OSError, RuntimeError)) else 4
            if args.action == 'submit':
                break
    return batch_result(plan, rows, exit_code, validation_warnings=warnings)


def dispatch(args, client):
    if args.action not in {'plan', 'submit', 'status'}:
        return NOT_HANDLED
    if args.action == 'plan':
        return plan_runs(args, client)
    from .cli import document
    plan = checked_plan(document(args.file))
    if args.action == 'submit':
        from .cli_batch import BatchResult
        # The HTTP response covers the whole ordered batch. Each remote call
        # still has its own server-side timeout.
        timeout = getattr(client, 'timeout', None)
        if timeout is not None:
            client.timeout = max(timeout, 180 * (len(plan['items']) + 1))
        try:
            result = client.post('/api/runs/batch', plan)
        except APIError as exc:
            if exc.status == 405 or (exc.status == 404 and exc.detail == 'Not Found'):
                raise APIError(exc.status, '本地后台不支持单会话批量提交；请更新后台后沿用原计划') from exc
            raise
        finally:
            if timeout is not None:
                client.timeout = timeout
        return BatchResult(result, result.pop('exit_code'))
    return execute(args, client, plan)
