"""Typed CLI access to workbench settings, analysis and shared metadata."""
from urllib.parse import quote

from .client import APIError

NOT_HANDLED = object()
GROUPS = {'parameters', 'monitor', 'template', 'analysis', 'view', 'workspace', 'browse', 'machine', 'heal'}


class SnapshotResult(dict):
    def __init__(self, value):
        super().__init__(value)
        self.exit_code = 0 if value.get('complete') else 3


def extend_parser(groups, group, leaf):
    commands = group('parameters', 'Inspect and validate parameters; edit their display preferences')
    leaf(commands, 'initial', 'Export defaults or last-used parameters', ('project_id',), export=True)
    for action, description in [('validate', 'Validate JSON without submitting training'),
                                ('preview', 'Compute declared parameter counts and derived settings without training')]:
        command = leaf(commands, action, description, ('project_id',), export=True)
        command.add_argument('--file', required=True)
        command.add_argument('--resume-ticket')
    leaf(commands, 'display', 'Show parameter aliases, stars, tags and order', ('project_id',), export=True)
    command = leaf(commands, 'display-set', 'Replace parameter display preferences from JSON', ('project_id',))
    command.add_argument('--file', required=True)

    commands = group('monitor', 'Connection, cached GPU inventory and experiment notifications')
    command = leaf(commands, 'overview', 'AI-native fleet monitor summary: failed runs (with root cause), running and queued')
    command.add_argument('--failures-limit', type=int, default=10, help='Maximum recent failed runs to include (default 10)')
    command.add_argument('--no-log-cause', action='store_true', help='Skip fetching log tails for failed runs without an explicit error message')
    command = leaf(commands, 'snapshot', 'Collect GPU usage, active experiments, progress, ETA and errors as JSON')
    command.add_argument('--cached', action='store_true', help='Read the last complete collection attempt without requesting a refresh')
    leaf(commands, 'status', 'Show the last known connection state without SSH')
    leaf(commands, 'refresh', 'Refresh cloud connection and monitored experiments')
    command = leaf(commands, 'fleet', 'Show per-card occupancy and local run summaries across configured machines')
    command.add_argument('--cached', action='store_true', help='Return cached GPU samples and local run counts without SSH')
    leaf(commands, 'fleet-runs', 'Aggregate running experiments and queues across all registered machines')
    leaf(commands, 'smi', 'Read live nvidia-smi including GPU processes')
    leaf(commands, 'gpus', 'Show cached GPU inventory; background monitoring may leave it empty')
    command = leaf(commands, 'notifications', 'List experiment notifications')
    command.add_argument('--unread', action='store_true')
    command.add_argument('--all-machines', action='store_true', help='Aggregate notifications across all registered machines')
    leaf(commands, 'read', 'Mark an experiment notification as read', ('notification_id',))

    commands = group('machine', 'Inspect, add, update or remove named GPU server workspaces')
    leaf(commands, 'list', 'List registered GPU server profiles and connection summaries')
    leaf(commands, 'show', 'Show one server profile and its workspace settings', ('name',), export=True)
    command = leaf(commands, 'save', 'Create or update a GPU server workspace', ('name',))
    command.add_argument('--file', help='JSON object of local_settings (or full machine spec)')
    command.add_argument('--ssh-alias', help='Convenience override for ssh_alias')
    command.add_argument('--runs-root', help='Convenience override for remote_runs_root')
    command.add_argument('--projects-root', help='Convenience override for remote_projects_root')
    command.add_argument('--data-root', help='Convenience override for remote_data_root')
    command.add_argument('--remote-root', help='Convenience override for remote_root')
    command.add_argument('--python', dest='remote_python', help='Convenience override for remote_python')
    command.add_argument('--port', type=int, help='Explicit localhost port for this machine workspace')
    command.add_argument('--label', help='Display label for this server')
    command.add_argument('--note', help='Hardware or writable-directory notes for this server')
    leaf(commands, 'remove', 'Unregister a non-primary GPU server workspace (keeps cached files)', ('name',), dangerous=True)

    commands = group('heal', 'Configure and inspect two-stage tiered AI Auto-Heal for failed runs')
    leaf(commands, 'status', 'Show Auto-Heal configuration and recent incidents')
    command = leaf(commands, 'config', 'Update Auto-Heal settings')
    command.add_argument('--enable', action='store_true')
    command.add_argument('--disable', action='store_true')
    command.add_argument('--command', dest='heal_command', help='Headless CLI agent command template (e.g. "claude -p --output-format text")')
    command.add_argument('--triage-command', dest='triage_command', help='Optional cheaper/faster CLI command for Stage-1 read-only triage (empty falls back to --command)')
    command.add_argument('--max-retries', type=int)
    command.add_argument('--allow-code-fix', dest='allow_code_fix', action='store_true', default=None)
    command.add_argument('--no-code-fix', dest='allow_code_fix', action='store_false')
    command.add_argument('--file', help='Optional JSON config patch')
    command = leaf(commands, 'list', 'List Auto-Heal incident history')
    command.add_argument('--limit', type=int, default=30)
    leaf(commands, 'trigger', 'Manually run Auto-Heal triage/recovery on one failed run', ('machine', 'run_id'))

    commands = group('template', 'Manage comparison table columns, formats and statistics')
    leaf(commands, 'list', 'List table templates')
    leaf(commands, 'show', 'Export a template by ID', ('template_id',), export=True)
    command = leaf(commands, 'save', 'Create a template, or replace one with --id')
    command.add_argument('--file', required=True)
    command.add_argument('--id')
    command.add_argument('--name')

    commands = group('analysis', 'Read bounded curve data from cached histories or live experiments')
    command = leaf(commands, 'series', 'Read curve samples; defaults to at most 200 points per experiment', export=True)
    command.add_argument('history_ids', nargs='*')
    command.add_argument('--file', help='Full series request JSON; use - for stdin')
    command.add_argument('--metric')
    command.add_argument('--axis', choices=['tokens', 'step', 'elapsed_s', 'layer', 'layer_tick'])
    command.add_argument('--live', action='append', default=[], metavar='RUN_ID', help='Include a live run; may access SSH; repeat to compare')
    command.add_argument('--offset', type=int, default=0)
    command.add_argument('--limit', type=int, default=200, help='Maximum points per experiment; 0 returns all points')

    commands = group('view', 'Manage shared chart settings and legend appearance')
    leaf(commands, 'show', 'Export shared chart settings and appearance', export=True)
    command = leaf(commands, 'save', 'Replace shared chart settings and appearance from JSON')
    command.add_argument('--file', required=True)

    commands = group('workspace', 'Configure cross-device metadata synchronization')
    leaf(commands, 'status', 'Inspect synchronization state, pending edits and conflicts')
    command = leaf(commands, 'configure', 'Set synchronization mode, preserving the current port unless supplied')
    command.add_argument('--mode', required=True, choices=['off', 'hub', 'client'])
    command.add_argument('--port', type=int)
    leaf(commands, 'sync', 'Synchronize metadata now; experiment files use history sync')
    command = leaf(commands, 'resolve', 'Resolve one conflict using the selected version', ('conflict_id',))
    command.add_argument('--choice', required=True, choices=['local', 'remote'])

    commands = group('browse', 'List directories for project registration or history import')
    command = leaf(commands, 'local', 'Browse directories on the workbench service host')
    command.add_argument('--path')
    command = leaf(commands, 'remote', 'Browse directories on the configured SSH host')
    command.add_argument('--path')
    command.add_argument('--alias')


def dispatch_workbench(args, client):
    if args.group not in GROUPS:
        return NOT_HANDLED
    from .cli import document
    body = document(args.file) if getattr(args, 'file', None) else {}
    if not isinstance(body, dict):
        raise ValueError('Input JSON must be an object')
    group, action = args.group, args.action
    identity = lambda value: quote(value, safe='')

    if group == 'parameters':
        base = '/api/projects/' + identity(args.project_id)
        if action == 'initial':
            return client.get(base + '/editor-initial')
        if action in {'display', 'display-set'}:
            return client.request('GET' if action == 'display' else 'PUT', base + '/parameter-display',
                                  None if action == 'display' else body)
        if 'parameters' not in body:
            body = {'parameters': body}
        parameters = body['parameters']
        if not isinstance(parameters, dict) or not isinstance(parameters.get('resume') or {}, dict):
            raise ValueError('parameters and resume must be JSON objects')
        ticket = args.resume_ticket or (parameters.get('resume') or {}).get('ticket')
        if ticket:
            body['resume_ticket'] = ticket
        result = client.post(base + '/parameters/validate', body)
        if result.get('errors'):
            raise APIError(422, result)
        if action == 'preview':
            from .parameters.preview import preview_parameters
            return {**preview_parameters(result['schema'], result['parameters']['training']),
                    'validation_warnings': result.get('warnings', [])}
        return result

    if group == 'monitor':
        if action == 'overview':
            from .cli_overview import build_monitor_overview_data, format_monitor_overview
            from .config import Config
            raw = client.get('/api/fleet/monitor')
            overview = build_monitor_overview_data(
                raw,
                Config.load(),
                failures_limit=max(0, args.failures_limit),
                fetch_log_cause=not args.no_log_cause,
            )
            return overview if getattr(args, 'json', False) else format_monitor_overview(overview)
        if action == 'snapshot':
            result = client.get('/api/monitor/snapshot') if args.cached else client.post('/api/monitor/snapshot')
            return SnapshotResult(result)
        if action == 'status': return client.get('/api/connection')
        if action == 'refresh':
            result = client.post('/api/connection/refresh')
            if not result.get('connected'):
                raise APIError(502, result)
            return result
        if action == 'fleet': return client.get('/api/fleet') if getattr(args, 'cached', False) else client.post('/api/fleet')
        if action == 'fleet-runs': return client.get('/api/fleet/monitor')
        if action == 'smi':
            result = client.post('/api/monitor/smi')
            return result if args.json else result['output']
        if action == 'gpus': return client.get('/api/gpus')
        if action == 'read':
            if ':' in args.notification_id:
                return client.post('/api/fleet/notifications/read', {'id': args.notification_id})
            return client.post('/api/notifications/' + identity(args.notification_id) + '/read')
        notices = client.get('/api/fleet/notifications' if getattr(args, 'all_machines', False) else '/api/notifications')
        return [notice for notice in notices if not notice.get('read')] if args.unread else notices

    if group == 'machine':
        from .cli import confirm
        if action == 'list':
            return client.get('/api/machines')
        if action == 'show':
            return client.get('/api/machines/' + identity(args.name) + '/settings')
        if action == 'remove':
            confirm(args, f'Remove machine profile {args.name} from registry (cached data remains on disk)?')
            return client.request('DELETE', '/api/machines/' + identity(args.name))
        settings = body.get('local_settings') if 'local_settings' in body else {
            k: v for k, v in body.items() if k not in {'label', 'note', 'port', 'create_only'}
        }
        overrides = {
            'ssh_alias': args.ssh_alias,
            'remote_runs_root': args.runs_root,
            'remote_projects_root': args.projects_root,
            'remote_data_root': args.data_root,
            'remote_root': args.remote_root,
            'remote_python': args.remote_python,
        }
        settings = {**settings, **{k: v for k, v in overrides.items() if v is not None}}
        payload = {'local_settings': settings}
        for extra_key in ('port', 'label', 'note'):
            val = getattr(args, extra_key, None)
            if val is not None:
                payload[extra_key] = val
            elif extra_key in body:
                payload[extra_key] = body[extra_key]
        return client.request('PUT', '/api/machines/' + identity(args.name), payload)

    if group == 'heal':
        if action == 'status':
            return client.get('/api/auto-heal/config')
        if action == 'list':
            return client.get('/api/auto-heal/incidents?limit=' + str(args.limit))
        if action == 'trigger':
            return client.post('/api/auto-heal/trigger', {'machine': args.machine, 'run_id': args.run_id})
        payload = dict(body)
        if args.enable and args.disable:
            raise ValueError('不能同时传 --enable 与 --disable')
        if args.enable:
            payload['enabled'] = True
        elif args.disable:
            payload['enabled'] = False
        if args.heal_command is not None:
            payload['command'] = args.heal_command
        if args.triage_command is not None:
            payload['triage_command'] = args.triage_command
        if args.max_retries is not None:
            payload['max_retries'] = args.max_retries
        if args.allow_code_fix is not None:
            payload['allow_code_fix'] = args.allow_code_fix
        return client.request('PUT', '/api/auto-heal/config', payload)

    if group == 'template':
        if action in {'list', 'show'}:
            templates = client.get('/api/templates')
            if action == 'list': return templates
            selected = next((item for item in templates if item['id'] == args.template_id), None)
            if selected is None:
                raise APIError(404, 'Template not found: ' + args.template_id)
            return selected
        if args.name is not None:
            body['name'] = args.name
        return client.request('PUT' if args.id else 'POST', '/api/templates' + ('/' + identity(args.id) if args.id else ''), body)

    if group == 'analysis':
        if args.offset < 0 or args.limit < 0:
            raise ValueError('--offset and --limit must be non-negative')
        if args.history_ids:
            body['history_ids'] = args.history_ids
        if any(not isinstance(body.get(key, []), list) for key in ('history_ids', 'live_ids')):
            raise ValueError('history_ids and live_ids must be JSON arrays')
        if args.live:
            body['live_ids'] = list(dict.fromkeys([*body.get('live_ids', []), *args.live]))
            body['history_ids'] = list(dict.fromkeys([*body.get('history_ids', []), *args.live]))
        ids, live = body.get('history_ids', []), body.get('live_ids', [])
        if (not isinstance(ids, list) or not ids or not all(isinstance(value, str) and value for value in ids)
                or not isinstance(live, list) or not all(isinstance(value, str) and value in ids for value in live)):
            raise ValueError('Provide history IDs or --live RUN_ID; live_ids must be included in history_ids')
        if args.metric is not None: body['metric'] = args.metric
        if args.axis is not None: body['x_axis'] = args.axis
        result = client.post('/api/analysis/series', body)
        end = args.offset + args.limit if args.limit else None
        return {**result, 'series': [{**item, 'total_points': len(item['points']),
                                     'points': item['points'][args.offset:end]} for item in result['series']],
                'pagination': {'offset': args.offset, 'limit': args.limit}}

    if group == 'view':
        return client.request('GET' if action == 'show' else 'PUT', '/api/workspace-sync/view',
                              None if action == 'show' else body)

    if group == 'workspace':
        base = '/api/workspace-sync'
        if action == 'status': return client.get(base)
        if action == 'configure':
            if args.port is not None and not 1 <= args.port <= 65535:
                raise ValueError('--port must be between 1 and 65535')
            port = args.port if args.port is not None else client.get(base)['port']
            return client.request('PUT', base + '/settings', {'mode': args.mode, 'port': port})
        if action == 'resolve':
            return client.post(base + '/conflicts/' + identity(args.conflict_id), {'choice': args.choice})
        result = client.post(base + '/refresh')
        if result.get('state') == 'offline':
            raise APIError(502, result)
        return result

    if args.path is not None: body['path'] = args.path
    if group == 'browse' and action == 'remote' and args.alias: body['ssh_alias'] = args.alias
    return client.post('/api/' + action + '/browse', body)
