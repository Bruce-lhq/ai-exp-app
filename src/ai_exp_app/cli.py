"""Operate the same workspace as the desktop app, without a browser."""
import argparse
import json
import sys
import urllib.error
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode

from .client import APIError, Client
from .config import Config
from .transport.ssh import RemoteError


class ConfirmationRequired(Exception):
    pass


def document(path):
    try:
        text = sys.stdin.read() if path == '-' else Path(path).expanduser().read_text(encoding='utf-8')
    except OSError as exc:
        raise ValueError('Cannot read input file: ' + str(exc)) from exc
    return json.loads(text)


def confirm(args, message):
    if getattr(args, 'yes', False):
        return
    if not sys.stdin.isatty():
        raise ConfirmationRequired(message + '; use --yes after reviewing the target')
    if input(message + ' [y/N] ').strip().lower() not in {'y', 'yes'}:
        raise ConfirmationRequired('Cancelled')


def output(value, args):
    path = getattr(args, 'output', None)
    if isinstance(value, bytes) and not path:
        raise ValueError('Binary exports require --output PATH')
    if path:
        target = Path(path).expanduser()
        if target.exists() and not getattr(args, 'force', False):
            raise ValueError('Output already exists; use a new path or --force')
        data = value if isinstance(value, bytes) else (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)) + '\n'
        try:
            with target.open('wb' if isinstance(data, bytes) else 'w', **({} if isinstance(data, bytes) else {'encoding': 'utf-8'})) as stream:
                stream.write(data)
        except OSError as exc:
            raise ValueError('Cannot write output file: ' + str(exc)) from exc
        saved = {'output': str(target.resolve())}
        if getattr(args, 'group', None) == 'batch' and isinstance(value, dict):
            saved.update({key: value[key] for key in ('summary', 'counts', 'total_matches', 'truncated') if key in value})
        print(json.dumps(saved, ensure_ascii=False))
    elif isinstance(value, str) and not args.json:
        print(value, end='' if value.endswith('\n') else '\n')
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def positive_int(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError('Must be a positive integer')
    return value


def select_rows(rows, args, fields):
    search = getattr(args, 'search', None)
    if search:
        rows = [row for row in rows if search.casefold() in ' '.join(str(row.get(key, ''))
                for key in ('id', 'name', 'display_name', 'remote_path', 'source', 'notes', 'tags')).casefold()]
    for option, field in (('status', 'status'), ('visibility', 'visibility'), ('project', 'project_id')):
        value = getattr(args, option, None)
        if value:
            rows = [row for row in rows if row.get(field) == value]
    if getattr(args, 'limit', None):
        rows = rows[:args.limit]
    if getattr(args, 'compact', False):
        rows = [{key: row[key] for key in fields if key in row} for row in rows]
    return rows


def parameters_for(args, client):
    base = '/api/projects/' + quote(args.project_id, safe='')
    if args.parameters:
        parameters = document(args.parameters)
    elif args.preset:
        preset = next((p for p in client.get(base + '/presets')
                       if p['id'] == args.preset or p['name'] == args.preset), None)
        if preset is None:
            raise ValueError('Parameter group not found: ' + args.preset)
        parameters = preset['parameters']
    else:
        parameters = client.get(base + '/editor-initial')
    if 'parameters' in parameters:
        parameters = parameters['parameters']
    if 'training' not in parameters:
        parameters = {'training': parameters, 'runtime': {'gpu_count': 1}}
    for setting in args.set:
        if '=' not in setting:
            raise ValueError('--set requires NAME=VALUE')
        key, value = setting.split('=', 1)
        try:
            value = json.loads(value)
        except ValueError:
            pass
        parameters['training'][key] = value
    if args.gpu_count is not None:
        body = {'refresh': False}
        if code_selection(args): body['code'] = code_selection(args)
        schema = client.post(base + '/schema', body)
        worker = schema.get('integration', {}).get('runtime', {}).get('workers_parameter')
        parameters.setdefault('runtime', {})['gpu_count'] = args.gpu_count
        if worker:
            parameters['training'][worker] = args.gpu_count
    return parameters


def code_selection(args):
    if getattr(args, 'ref', None):
        return {'kind': 'ref', 'ref': args.ref}
    if getattr(args, 'working_tree', False):
        return {'kind': 'working_tree', 'ref': None}
    return None


def parser():
    from .cli_tasks import TaskParser, extend_parser as extend_task_parser, positive_seconds
    root = TaskParser(description=__doc__, epilog='Exit codes: 0 success, 2 input, 3 connection/service, 4 API error, 5 confirmation required/cancelled, 6 cloud task/experiment unsuccessful, 130 waiting interrupted.')
    root.add_argument('--machine', help='Select a named private workspace')
    root.add_argument('--url', help='Connect to an existing localhost service instead of starting the shared service')
    root.add_argument('--json', action='store_true', help='Print machine-readable JSON (also accepted after a subcommand)')
    groups = root.add_subparsers(dest='group', required=True)

    def group(name, description):
        command = groups.add_parser(name, help=description)
        return command.add_subparsers(dest='action', required=True)

    def leaf(commands, name, description, identities=(), export=False, dangerous=False):
        command = commands.add_parser(name, help=description)
        command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        for identity in identities:
            command.add_argument(identity)
        if export:
            command.add_argument('--output', '-o'); command.add_argument('--force', action='store_true')
        if dangerous:
            command.add_argument('--yes', action='store_true', help='Confirm this specific action without an interactive prompt')
        return command

    def listing(command, status=False, project=False):
        command.add_argument('--compact', action='store_true', help='Return only identifying and status fields')
        command.add_argument('--search', help='Match ID, name, path, notes or tags')
        command.add_argument('--limit', type=positive_int, help='Return at most this many matching rows')
        if status: command.add_argument('--status', help='Match an exact status')
        if project: command.add_argument('--project', help='Match a project ID')
        return command

    def code_options(command):
        choice = command.add_mutually_exclusive_group()
        choice.add_argument('--ref', help='Use a Git ref')
        choice.add_argument('--working-tree', action='store_true', help='Use the current working tree')

    def parameter_options(command):
        source = command.add_mutually_exclusive_group()
        source.add_argument('--parameters', help='Parameter JSON file, or - for stdin')
        source.add_argument('--preset', help='Parameter group ID or name')
        command.add_argument('--gpu-count', type=positive_int, help='Override runtime GPU count')
        command.add_argument('--set', action='append', default=[], metavar='NAME=JSON_OR_TEXT')
        code_options(command)

    commands = group('service', 'Manage the shared local service')
    leaf(commands, 'run', 'Run the local service in the foreground')
    leaf(commands, 'start', 'Start or reuse the shared service')
    leaf(commands, 'status', 'Inspect without starting a service')
    leaf(commands, 'stop', 'Stop the local service; remote training continues', dangerous=True)
    command = groups.add_parser('desktop', help='Open the independent desktop window')
    command.add_argument('--smoke-test', help=argparse.SUPPRESS)
    command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    commands = group('config', 'Inspect or update private workspace settings')
    leaf(commands, 'show', 'Show settings and their file location')
    command = leaf(commands, 'set', 'Merge a JSON settings object'); command.add_argument('--file', required=True)
    command = leaf(commands, 'mode', 'Inspect or switch the active workbench paradigm (e.g. pretrain / posttrain)')
    command.add_argument('--set', dest='mode_id', help='Switch active mode ID')
    command.add_argument('--file', help='Optional JSON file defining custom modes and/or current mode')
    command = groups.add_parser('fleet', help='AI-native GPU fleet overview: free cards, remaining GiB, utilization, runs and errors')
    command.add_argument('--cached', action='store_true', help='Read cached GPU samples without SSH')
    command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    command = groups.add_parser('doctor', help='Check local health/settings; optionally verify cloud access')
    command.add_argument('--remote', action='store_true'); command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    command = groups.add_parser('install-agent', help='Deploy the remote agent using private workspace settings')
    command.add_argument('--read-only', action='store_true'); command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)

    commands = group('project', 'Manage cloud code directories and integrations')
    listing(leaf(commands, 'list', 'List registered projects'))
    command = leaf(commands, 'add', 'Register a remote code directory'); command.add_argument('--name', required=True); command.add_argument('--path', required=True); command.add_argument('--alias'); command.add_argument('--config-file')
    command = leaf(commands, 'update', 'Update project fields', ('project_id',)); command.add_argument('--file', required=True)
    leaf(commands, 'remove', 'Remove a project from favorites', ('project_id',), dangerous=True)
    leaf(commands, 'inspect', 'Inspect code and Git metadata', ('project_id',))
    command = leaf(commands, 'schema', 'Read parameter definitions', ('project_id',)); code_options(command); command.add_argument('--cached', action='store_true')
    commands = group('preset', 'Manage named parameter groups')
    listing(leaf(commands, 'list', 'List parameter groups', ('project_id',)))
    leaf(commands, 'show', 'Read one parameter group', ('project_id', 'preset_id'))
    command = leaf(commands, 'rename', 'Rename a parameter group', ('project_id', 'preset_id')); command.add_argument('name')
    command = leaf(commands, 'save', 'Create or replace a group', ('project_id',)); command.add_argument('--name', required=True); command.add_argument('--file', required=True); command.add_argument('--id')
    command = leaf(commands, 'import', 'Import and repair a JSON parameter group', ('project_id',)); command.add_argument('--file', required=True); command.add_argument('--name')
    command = leaf(commands, 'export', 'Export JSON or Markdown', ('project_id', 'preset_id'), export=True); command.add_argument('--format', choices=['json', 'md'], default='json')
    leaf(commands, 'delete', 'Delete a parameter group', ('project_id', 'preset_id'), dangerous=True)

    commands = group('run', 'Submit, inspect and control training')
    listing(leaf(commands, 'list', 'List monitored experiments'), status=True, project=True)
    command = leaf(commands, 'show', 'Show one experiment', ('run_id',)); command.add_argument('--compact', action='store_true', help='Omit frozen schema and snapshot manifests')
    command = leaf(commands, 'wait', 'Bind all selected experiments concurrently and wait for their outcomes; no local polling')
    command.add_argument('run_ids', nargs='+', metavar='RUN_ID')
    def run_wait_seconds(value):
        if value.lower() in {'inf', 'infinity', 'unlimited'}:
            return float('inf')
        return positive_seconds(value)

    command.add_argument('--reconnect-timeout', type=run_wait_seconds, default=float('inf'),
                         help='Recovery budget shared across a multi-run command, including initial binding (default: unlimited; supply seconds to limit it)')
    leaf(commands, 'request', 'Resolve a submission after an uncertain connection outcome', ('request_id',))
    command = leaf(commands, 'validate', 'Validate without starting training', ('project_id',)); parameter_options(command)
    for action in ('start', 'queue'):
        command = leaf(commands, action, 'Submit from JSON, a preset, or last-used parameters', ('project_id',))
        parameter_options(command); command.add_argument('--name'); command.add_argument('--request-id', help='Reuse the same ID for an unchanged retry')
    command = leaf(commands, 'resume', 'Load verified remote history and submit a strict resume', ('history_id',)); command.add_argument('--queue', action='store_true'); command.add_argument('--name'); command.add_argument('--request-id')
    command = leaf(commands, 'retry', 'Re-submit an existing/failed run by specifying only changed fields', ('run_id',))
    command.add_argument('--set', action='append', default=[], metavar='NAME=JSON_OR_TEXT', help='Override one training parameter; repeat for multiple')
    command.add_argument('--gpu-count', type=positive_int, help='Override runtime GPU count')
    code_options(command)
    command.add_argument('--name', help='Override display name (defaults to original name)')
    command.add_argument('--to-machine', help='Submit to a different registered GPU server')
    retry_mode = command.add_mutually_exclusive_group()
    retry_mode.add_argument('--queue', action='store_true', help='Queue the retried run (default)')
    retry_mode.add_argument('--start', action='store_true', help='Start immediately instead of queueing')
    command.add_argument('--dry-run', action='store_true', help='Validate and show parameter diff without submitting')
    command.add_argument('--request-id', help='Reuse the same ID for an unchanged retry')
    from .cli_reconfigure import extend_parser as extend_reconfigure_parser
    extend_reconfigure_parser(commands, leaf)
    for action in ('stop', 'pause'):
        command = leaf(commands, action, 'Confirm stopping the selected process', ('run_id',), dangerous=True); command.add_argument('--pause-queue', action='store_true')
    leaf(commands, 'adopt', 'Adopt a verified external process', ('run_id',))
    leaf(commands, 'remove', 'Hide an ended monitor record', ('run_id',), dangerous=True)
    command = leaf(commands, 'clear-finished', 'Hide all ended monitor records while preserving history and files', dangerous=True)
    command.add_argument('--status', action='append', choices=['paused', 'stopped', 'failed', 'completed'], help='Restrict cleanup to specific terminal statuses')
    command = leaf(commands, 'log', 'Read a bounded experiment log; JSON includes cursor metadata', ('run_id',), export=True)
    position = command.add_mutually_exclusive_group(); position.add_argument('--offset', type=int, default=0); position.add_argument('--tail', action='store_true')
    command.add_argument('--limit', type=positive_int, default=65536, help='Maximum bytes, capped by the API at 262144')
    command = leaf(commands, 'results', 'Read project result files for one or more runs; batch once per cloud host', export=True)
    command.add_argument('run_ids', nargs='+', metavar='RUN_ID')
    options = command.add_mutually_exclusive_group()
    options.add_argument('--task', help='Exact key in results.json.tasks; preserve its original structure')
    options.add_argument('--raw', action='store_true', help='Return source text in the JSON envelope instead of parsed data')
    commands = group('queue', 'Inspect and reorder the queue')
    leaf(commands, 'list', 'Show queue and revision')
    leaf(commands, 'pause', 'Pause scheduling')
    leaf(commands, 'resume', 'Resume scheduling')
    command = leaf(commands, 'order', 'Replace the order with every queued run ID'); command.add_argument('run_ids', nargs='+')
    command = leaf(commands, 'move', 'Move one or more queued experiments to another server queue')
    command.add_argument('run_ids', nargs='+', metavar='RUN_ID')
    command.add_argument('--from', dest='source_machine', help='Source server name (defaults to --machine or current server)')
    command.add_argument('--to', dest='target_machine', required=True, help='Destination server name')
    command.add_argument('--project', dest='project_id', help='Optional project ID override on destination server')
    command.add_argument('--head', action='store_true', help='Place moved run(s) at the front of the destination queue')
    command.add_argument('--gpu', dest='gpu_ids', type=int, nargs='+', metavar='GPU_ID', help='Immediately force-start moved run(s) on explicit GPU(s) on destination server')
    command = leaf(commands, 'start', 'Force-start a queued experiment on explicit GPU(s), allowing co-location on shared GPUs', ('run_id',))
    command.add_argument('--gpu', dest='gpu_ids', type=int, nargs='+', required=True, metavar='GPU_ID', help='Explicit GPU index(es) to launch on')
    leaf(commands, 'remove', 'Remove a queued experiment', ('run_id',), dangerous=True)
    command = leaf(commands, 'edit-begin', 'Lock a queued task and read its frozen draft', ('run_id',)); command.add_argument('--owner', required=True)
    for action in ('edit-update', 'edit-save'):
        command = leaf(commands, action, 'Update or save a locked draft using its current revision', ('run_id',))
        command.add_argument('--owner', required=True); command.add_argument('--token', required=True); command.add_argument('--revision', type=int, required=True); command.add_argument('--file', required=True)
    command = leaf(commands, 'edit-cancel', 'Cancel your draft; --yes explicitly cancels another owner', ('run_id',), dangerous=True); command.add_argument('--owner', required=True)
    commands = group('history', 'Manage cached experiments and their sources')
    command = listing(leaf(commands, 'list', 'List imported experiments'), status=True, project=True)
    command.add_argument('--visibility', choices=['visible', 'archived', 'removed', 'tracking']); command.add_argument('--all', action='store_true', help='Include removed and tracking records')
    leaf(commands, 'show', 'Read one cached history record', ('history_id',))
    command = leaf(commands, 'storage', 'Read asynchronous remote storage usage'); command.add_argument('--refresh', action='store_true')
    command = leaf(commands, 'metrics', 'Read cached metric records', ('history_id',)); command.add_argument('--metric'); command.add_argument('--limit', type=positive_int, help='Return only the last N records'); command.add_argument('--summary', action='store_true', help='Return metadata and counts without sample records')
    command = leaf(commands, 'order', 'Replace order with every visible and archived history ID'); command.add_argument('history_ids', nargs='+')
    command = leaf(commands, 'annotate', 'Fill a missing parameter without changing original data', ('history_id', 'field', 'value'))
    command = leaf(commands, 'import', 'Import one local or remote run'); command.add_argument('--source', choices=['local', 'remote'], default='local'); command.add_argument('--path', required=True); command.add_argument('--alias'); command.add_argument('--name')
    command = leaf(commands, 'sync', 'Refresh selected histories, or all histories when no IDs are given'); command.add_argument('history_ids', nargs='*')
    leaf(commands, 'sync-running', 'Import or refresh active experiments')
    command = leaf(commands, 'update', 'Update notes, tags or display fields', ('history_id',)); command.add_argument('--file', required=True)
    command = leaf(commands, 'rename', 'Change a display name', ('history_id',)); command.add_argument('name')
    for action in ('archive', 'restore', 'remove'):
        leaf(commands, action, 'Change history visibility; keep original files', ('history_id',))
    command = leaf(commands, 'export', 'Download selected cached experiments as one ZIP', export=True); command.add_argument('history_ids', nargs='+')
    leaf(commands, 'resume', 'Export verified resume parameters', ('history_id',), export=True)
    command = leaf(commands, 'attach-metrics', 'Preserve a stopped source trajectory inside its continuation', ('source_id', 'history_id')); command.add_argument('--request-id')
    command = leaf(commands, 'delete', 'Preview and permanently delete selected files', ('history_id',), dangerous=True); command.add_argument('--scope', choices=['local', 'remote', 'both'], default='local'); command.add_argument('--dry-run', action='store_true', help='Return deletion targets and size without deleting')
    commands = group('matrix', 'Read and publish the desktop result matrix')
    cmd = leaf(commands, 'overview', 'AI-native multi-dimensional Matrix summary and problem diagnostics')
    cmd.add_argument('--cached', action='store_true', help='Read local cached Matrix snapshot without refreshing')
    cmd.add_argument('--problems', action='store_true', help='Show only problems, failures, stale cells, missing tests and warnings')
    cmd.add_argument('--full', action='store_true', help='Also list all measured dev candidate LRs under each row')
    cmd.add_argument('--task', help='Optional substring filter on task id or label')
    cmd.add_argument('--model', help='Optional substring filter on model id or label')
    cmd.add_argument('--scale', help='Optional exact filter on scale (e.g. r8)')
    cmd.add_argument('--base-model', help='Optional substring filter on base_model')
    leaf(commands, 'show', 'Read the current result catalog', export=True)
    leaf(commands, 'cached', 'Read the last local result matrix and its save time', export=True)
    leaf(commands, 'import', 'Replace the complete catalog with a validated JSON snapshot', ('file',))
    for action in ('star','unstar'):
        leaf(commands, action, 'Set or clear the display LR for a Matrix configuration', ('file',))
    leaf(commands, 'targets', 'List devices and registered Matrix recipes', export=True)
    cmd = leaf(commands, 'configure-target', 'Register allowed Matrix recipes for a device', ('device','project_id'))
    cmd.add_argument('--capabilities', required=True)
    leaf(commands, 'submit', 'Queue one Matrix trial from a JSON request', ('file',))
    leaf(commands, 'request', 'Read a Matrix submission receipt', ('request_id',))
    for name in ('table', 'plot'):
        command = groups.add_parser(name, help='Export cached ' + ('Markdown comparison tables' if name == 'table' else 'PNG curves'))
        command.add_argument('history_ids', nargs='+'); command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        command.add_argument('--output', '-o'); command.add_argument('--force', action='store_true'); command.add_argument('--request-file')
        if name == 'table':
            command.add_argument('--template'); command.add_argument('--baseline'); command.add_argument('--differences', action='store_true', help='Show only varying parameter columns; preserve metrics and deltas')
        else:
            command.add_argument('--metric'); command.add_argument('--axis', choices=['tokens', 'step', 'elapsed_s', 'layer', 'layer_tick']); command.add_argument('--title')
    command = groups.add_parser('api', help='Advanced access to the same local API')
    command.add_argument('method', choices=['GET', 'POST', 'PUT', 'PATCH', 'DELETE']); command.add_argument('path'); command.add_argument('--file'); command.add_argument('--yes', action='store_true'); command.add_argument('--output', '-o'); command.add_argument('--force', action='store_true'); command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    from .cli_workbench import extend_parser
    extend_parser(groups, group, leaf)
    from .cli_batch import extend_parser as extend_batch_parser
    extend_batch_parser(group, leaf)
    extend_task_parser(group, leaf)
    from .cli_files import extend_parser as extend_files_parser
    extend_files_parser(group, leaf)
    from .cli_layers import extend_parser as extend_layers_parser
    extend_layers_parser(group, leaf)

    commands = group('colab', 'Experimental: manage ephemeral Google Colab runtimes as fleet machines')
    leaf(commands, 'status', 'List active Colab sessions, usage, and registered Colab machines')
    command = leaf(commands, 'up', 'Create a Colab runtime and register it as a workbench machine', ('session',))
    command.add_argument('--gpu', choices=['T4', 'L4', 'G4', 'H100', 'A100'], type=str.upper, help='GPU accelerator variant')
    command.add_argument('--high-mem', action='store_true', help='Request a high-RAM machine shape')
    command.add_argument('--runs-root', help='Remote runs root directory (default /content/ai-exp/runs)')
    command.add_argument('--keep-on-failure', action='store_true', help='Keep the Colab runtime and machine config if probe/install fails')
    command = leaf(commands, 'attach', 'Attach an existing Colab session as a workbench machine', ('session',))
    command.add_argument('--runs-root', help='Remote runs root directory (default /content/ai-exp/runs)')
    command = leaf(commands, 'down', 'Stop a Colab runtime and unregister its machine (remote files are lost)', ('session',), dangerous=True)
    command.add_argument('--keep-machine', action='store_true', help='Keep the workbench machine entry after stopping the runtime')
    command.add_argument('--force', action='store_true', help='Stop even if active or queued runs exist on this machine')
    from .cli_dev import add_dev_parser
    add_dev_parser(groups, leaf)
    return root


def service_module():
    from . import platform_runtime
    return platform_runtime


def client_for(args, config):
    return Client(args.url or service_module().start_service(config)['url'])


def _format_colab_status(data):
    lines = ['Colab（实验性）']
    if data.get('error'):
        lines.append('错误: ' + str(data['error']))
    sessions = data.get('sessions') or []
    lines.append(f'远端会话 ({len(sessions)}):')
    if not sessions:
        lines.append('  (无活跃会话)')
    else:
        for s in sessions:
            lines.append(f"  [{s.get('name') or '?'}] {s.get('endpoint', '')} | {s.get('hardware', '')} | {s.get('shape', '')} | {s.get('variant', '')}")
    if data.get('usage'):
        lines.append('额度 / 用量:')
        for uline in str(data['usage']).splitlines():
            lines.append('  ' + uline)
    machines_list = data.get('machines') or []
    lines.append(f'已接入机器 ({len(machines_list)}):')
    if not machines_list:
        lines.append('  (无)')
    else:
        for m in machines_list:
            state = '在线' if m.get('alive') else '已失效/离线'
            lines.append(f"  {m.get('machine')} | session={m.get('session')} | {m.get('accelerator')} | {state}")
    return '\n'.join(lines)


def _format_colab_up(data):
    gpus = ', '.join(data.get('gpus') or []) or '无 GPU（CPU 运行时）'
    machine = data.get('machine', '')
    lines = [
        f"Colab 已接入（实验性）: {machine} (session={data.get('session')}, {data.get('accelerator')}, {data.get('origin')})",
        f"Python: {data.get('python')} | GPU: {gpus}",
        '注意: 临时运行时释放后远端文件将全部丢失，请及时拉取历史记录。',
        '下一步:',
        f'  ai-experiment --machine {machine} task run -c "nvidia-smi"',
        f'  ai-experiment --machine {machine} project add --name <项目名> --path /content/<目录>',
    ]
    return '\n'.join(lines)


def _format_colab_down(data):
    suffix = '机器配置已保留' if not data.get('removed_machine') else '机器配置已移除（本地缓存保留）'
    return f"已释放 Colab 会话 {data.get('session')}（{data.get('machine')}，{suffix}）"


def dispatch(args):
    config = Config.load()
    if args.group == 'task':
        from .cli_tasks import dispatch_tasks
        return dispatch_tasks(args, config)
    if args.group == 'files':
        from .cli_files import dispatch_files
        return dispatch_files(args, config)
    if args.group in {'layer', 'env', 'state'}:
        from .cli_layers import dispatch_layers
        return dispatch_layers(args, config)
    if args.group == 'dev':
        from .cli_dev import dispatch_dev
        return dispatch_dev(args, config)
    if args.group == 'run' and args.action == 'wait':
        from .cli_run_wait import dispatch_run_wait
        return dispatch_run_wait(args, config)
    if args.group == 'service':
        if args.url:
            raise ValueError('Service lifecycle uses the selected workspace, not --url; select it with AI_EXP_DATA_DIR and AI_EXP_PORT')
        manager = service_module()
        if args.action == 'status':
            return manager.service_status(config) or {'running': False}
        if args.action == 'start':
            return manager.start_service(config)
        confirm(args, 'Stop the local workbench service? Remote experiments keep running')
        return {'stopped': manager.stop_service(config)}
    if args.group == 'install-agent':
        from .remote_install import install_agent
        return install_agent(config, read_only=args.read_only)
    if args.group == 'config' and args.action == 'show' and not args.url:
        return {'config_file': str(config.config_file), 'configured': config.configured, 'local_settings': config.local_settings}
    client = client_for(args, config)
    if args.group == 'colab':
        as_json = getattr(args, 'json', False)
        if args.action == 'status':
            data = client.get('/api/colab')
            return data if as_json else _format_colab_status(data)
        if args.action in {'up', 'attach'}:
            long_client = Client(client.url, timeout=420)
            payload = {
                'session': args.session,
                'attach': args.action == 'attach',
                'runs_root': args.runs_root,
            }
            if args.action == 'up':
                payload.update({
                    'gpu': args.gpu,
                    'high_mem': args.high_mem,
                    'keep_on_failure': args.keep_on_failure,
                })
            data = long_client.post('/api/colab/sessions', payload)
            return data if as_json else _format_colab_up(data)
        confirm(args, f'Stop Colab runtime {args.session} and discard remote files?')
        data = client.post('/api/colab/sessions/' + quote(args.session, safe='') + '/stop', {
            'keep_machine': args.keep_machine,
            'force': args.force,
        })
        return data if as_json else _format_colab_down(data)
    if args.group == 'fleet':
        from .cli_overview import build_fleet_overview_data, format_fleet_overview
        raw = client.get('/api/fleet') if args.cached else client.post('/api/fleet')
        overview = build_fleet_overview_data(raw, cached=args.cached)
        return overview if getattr(args, 'json', False) else format_fleet_overview(overview)
    if args.group == 'matrix':
        if args.action == 'overview':
            from .cli_overview import build_matrix_overview_data, format_matrix_overview
            raw = client.get('/api/matrix/cache') if args.cached else client.get('/api/matrix')
            overview = build_matrix_overview_data(
                raw,
                problems_only=args.problems,
                full=args.full,
                task_filter=args.task,
                model_filter=args.model,
                scale_filter=args.scale,
                base_model_filter=args.base_model,
            )
            return overview if getattr(args, 'json', False) else format_matrix_overview(overview, full=args.full)
        if args.action == 'show':
            return client.get('/api/matrix')
        if args.action == 'cached':
            return client.get('/api/matrix/cache')
        if args.action == 'import':
            return client.post('/api/matrix', document(args.file))
        if args.action in ('star','unstar'):
            return client.request('PUT' if args.action == 'star' else 'DELETE', '/api/matrix/stars', document(args.file))
        if args.action == 'targets':
            return client.get('/api/matrix/targets')
        if args.action == 'configure-target':
            return client.request('PUT', '/api/matrix/targets/' + quote(args.device, safe=''),
                                  {**document(args.capabilities), 'project_id':args.project_id})
        if args.action == 'request':
            return client.get('/api/matrix/trials/' + quote(args.request_id, safe=''))
        payload = document(args.file)
        if isinstance(payload, list):
            return client.post('/api/matrix/trials/batch', {'items': payload})
        if isinstance(payload, dict) and 'items' in payload:
            return client.post('/api/matrix/trials/batch', payload)
        return client.post('/api/matrix/trials', payload)
    if args.group == 'run' and args.action == 'results':
        from .cli_tasks import TaskResult
        identities = list(dict.fromkeys(args.run_ids))
        if len(identities) > 100:
            raise ValueError('Read at most 100 distinct runs per request')
        if len(identities) == 1:
            query = {'raw': str(args.raw).lower()}
            if args.task is not None: query['task'] = args.task
            return client.get('/api/runs/' + quote(identities[0], safe='') + '/results?' + urlencode(query))
        result = client.post('/api/runs/results', {'run_ids': identities, 'task': args.task, 'raw': args.raw})
        codes = [item['error']['code'] for item in result['items'] if 'error' in item]
        invalid = {'RUN_NOT_FOUND', 'RESULT_PATH', 'RESULT_TASK', 'RESULT_OPTIONS', 'API_404', 'API_422'}
        return TaskResult(result, exit_code=(3 if any(code not in invalid for code in codes) else 2) if codes else 0)
    from .cli_workbench import dispatch_workbench, NOT_HANDLED
    result = dispatch_workbench(args, client)
    if result is not NOT_HANDLED:
        return result
    from .cli_batch import dispatch_batch
    result = dispatch_batch(args, client)
    if result is not NOT_HANDLED:
        return result
    call = client.request
    group, action = args.group, getattr(args, 'action', None)
    identity = lambda value: quote(value, safe='')
    if group == 'config':
        if action == 'mode':
            if not args.mode_id and not args.file:
                return call('GET', '/api/workbench/mode')
            payload = document(args.file) if args.file else {}
            if args.mode_id:
                payload = {**payload, 'current': args.mode_id}
            return call('PUT', '/api/workbench/mode', payload)
        return call('GET', '/api/settings/local') if action == 'show' else call('PUT', '/api/settings/local', document(args.file))
    if group == 'doctor':
        value = {'health': client.get('/api/health'), 'settings': client.get('/api/settings/local')}
        if args.remote:
            value['connection'] = client.post('/api/connection/probe')
            if not value['connection'].get('connected'):
                raise APIError(502, value)
        return value
    if group == 'api':
        if args.method == 'DELETE' or args.path.rstrip('/').endswith(('/stop', '/pause', '/delete-confirm', '/shutdown')):
            confirm(args, 'Execute ' + args.method + ' ' + args.path + '?')
        return call(args.method, args.path, document(args.file) if args.file else None)
    if group == 'project':
        base = '/api/projects'
        if action == 'list': return select_rows(client.get(base), args, ('id', 'name', 'ssh_alias', 'remote_path', 'is_default'))
        if action == 'add':
            body = {'name': args.name, 'remote_path': args.path}
            if args.alias: body['ssh_alias'] = args.alias
            if args.config_file: body['config'] = document(args.config_file)
            return client.post(base, body)
        base += '/' + identity(args.project_id)
        if action == 'remove':
            confirm(args, 'Remove project ' + args.project_id + ' from favorites?')
            return call('DELETE', base)
        if action == 'update': return call('PATCH', base, document(args.file))
        body = {'refresh': not args.cached} if action == 'schema' else {}
        if action == 'schema' and code_selection(args): body['code'] = code_selection(args)
        return client.post(base + '/' + action, body)
    if group == 'preset':
        base = '/api/projects/' + identity(args.project_id) + '/presets'
        if action == 'list': return select_rows(client.get(base), args, ('id', 'name', 'project_id'))
        if action == 'show':
            preset = next((p for p in client.get(base) if p['id'] == args.preset_id), None)
            if preset is None: raise APIError(404, 'Parameter group not found: ' + args.preset_id)
            return preset
        if action == 'save':
            body = {'name': args.name, 'parameters': document(args.file)}
            return call('PUT' if args.id else 'POST', base + ('/' + identity(args.id) if args.id else ''), body)
        if action == 'import': return client.post(base + '/import', {'document': document(args.file), 'name': args.name})
        base += '/' + identity(args.preset_id)
        if action == 'rename': return call('PATCH', base, {'name': args.name})
        if action == 'delete':
            confirm(args, 'Delete parameter group ' + args.preset_id + '?')
            return call('DELETE', base)
        return client.get(base + '/export?format=' + args.format)
    if group == 'run':
        if action in {'reconfigure', 'reconfigure-status', 'reconfigure-wait'}:
            from .cli_reconfigure import dispatch as dispatch_reconfigure
            return dispatch_reconfigure(args, client, confirm)
        if action == 'list':
            rows = [{**row, 'run_id': row.get('run_id') or row['id']} for row in client.get('/api/runs')]
            return select_rows(rows, args, ('run_id', 'id', 'display_name', 'status', 'project_id', 'gpu_count', 'remote_path'))
        if action == 'request': return client.get('/api/requests/' + identity(args.request_id))
        if action == 'validate':
            body = {'parameters': parameters_for(args, client)}
            if code_selection(args): body['code'] = code_selection(args)
            if body['parameters'].get('resume'): body['resume_ticket'] = body['parameters']['resume']['ticket']
            result = client.post('/api/projects/' + identity(args.project_id) + '/parameters/validate', body)
            result = {key: result[key] for key in ('parameters', 'errors', 'warnings') if key in result}
            if result.get('errors'): raise APIError(422, result)
            return result
        if action == 'retry':
            import copy
            source = client.get('/api/runs/' + identity(args.run_id))
            parameters = copy.deepcopy(source.get('parameters') or {})
            if 'training' not in parameters:
                parameters = {'training': parameters, 'runtime': {'gpu_count': source.get('gpu_count') or 1}}
            parameters.pop('resume', None)
            changes = {}
            for setting in args.set:
                if '=' not in setting:
                    raise ValueError('--set requires NAME=VALUE')
                key, raw_val = setting.split('=', 1)
                try:
                    val = json.loads(raw_val)
                except ValueError:
                    val = raw_val
                old_val = parameters['training'].get(key)
                if old_val != val:
                    changes['training.' + key] = {'from': old_val, 'to': val}
                parameters['training'][key] = val

            target_client = client
            target_project_id = source.get('project_id')
            target_machine = args.to_machine or args.machine
            if args.to_machine and args.to_machine != args.machine:
                from .machines import target as target_machine_cfg
                dest_cfg = target_machine_cfg(config, args.to_machine)
                target_client = Client(service_module().start_service(dest_cfg)['url'])
                dest_projects = target_client.get('/api/projects')
                match = next((p for p in dest_projects if p['id'] == target_project_id), None)
                if match is None:
                    src_name = (source.get('project') or {}).get('name')
                    if not src_name:
                        src_match = next((p for p in client.get('/api/projects') if p['id'] == target_project_id), None)
                        src_name = src_match['name'] if src_match else None
                    if src_name:
                        match = next((p for p in dest_projects if p['name'] == src_name), None)
                if match is None:
                    avail = ', '.join(f"{p['name']}({p['id']})" for p in dest_projects)
                    raise ValueError(f"Project {target_project_id} not found on machine '{args.to_machine}'; available: {avail or 'none'}")
                target_project_id = match['id']
                changes['machine'] = {'from': args.machine or 'default', 'to': args.to_machine}

            if not target_project_id:
                raise ValueError('Original run has no project_id; cannot retry automatically')

            code = code_selection(args)
            if code is None and isinstance(source.get('code'), dict) and source['code'].get('kind'):
                code = {'kind': source['code']['kind'], 'ref': source['code'].get('ref')}
            elif code is not None:
                changes['code'] = {'from': source.get('code'), 'to': code}

            if args.gpu_count is not None:
                old_gpu = (parameters.get('runtime') or {}).get('gpu_count')
                if old_gpu != args.gpu_count:
                    changes['runtime.gpu_count'] = {'from': old_gpu, 'to': args.gpu_count}
                body_schema = {'refresh': False}
                if code:
                    body_schema['code'] = code
                schema = target_client.post('/api/projects/' + identity(target_project_id) + '/schema', body_schema)
                worker = schema.get('integration', {}).get('runtime', {}).get('workers_parameter')
                parameters.setdefault('runtime', {})['gpu_count'] = args.gpu_count
                if worker:
                    parameters['training'][worker] = args.gpu_count

            display_name = args.name or source.get('display_name') or args.run_id
            if args.name and args.name != source.get('display_name'):
                changes['display_name'] = {'from': source.get('display_name'), 'to': args.name}
            mode = 'start' if args.start else 'queue'
            if args.dry_run:
                vbody = {'parameters': parameters}
                if code:
                    vbody['code'] = code
                vresult = target_client.post('/api/projects/' + identity(target_project_id) + '/parameters/validate', vbody)
                if vresult.get('errors'):
                    raise APIError(422, vresult)
                return {
                    'dry_run': True,
                    'source_run_id': args.run_id,
                    'target_machine': target_machine,
                    'project_id': target_project_id,
                    'display_name': display_name,
                    'mode': mode,
                    'changes': changes,
                    'warnings': vresult.get('warnings', []),
                    'parameters': vresult.get('parameters', parameters),
                }
            req_id = args.request_id or str(uuid.uuid4())
            body = {
                'project_id': target_project_id,
                'parameters': parameters,
                'mode': mode,
                'display_name': display_name,
                'request_id': req_id,
            }
            if code:
                body['code'] = code
            print('Request ID: ' + req_id + ' (check with run request if the connection fails)', file=sys.stderr)
            return {**target_client.post('/api/runs', body), 'request_id': req_id, 'source_run_id': args.run_id, 'changes': changes}
        if action in {'start', 'queue', 'resume'}:
            if action == 'resume':
                parameters = client.post('/api/history/' + identity(args.history_id) + '/resume-editor')
                project_id = parameters['project_id']; mode = 'queue' if args.queue else 'start'
            else:
                project_id, mode = args.project_id, action
                parameters = parameters_for(args, client)
            body = {'project_id': project_id, 'parameters': parameters, 'mode': mode,
                    'display_name': args.name or parameters.get('display_name'),
                    'request_id': args.request_id or str(uuid.uuid4())}
            if parameters.get('resume'): body['resume_ticket'] = parameters['resume']['ticket']
            if code_selection(args): body['code'] = code_selection(args)
            print('Request ID: ' + body['request_id'] + ' (check with run request if the connection fails)', file=sys.stderr)
            return {**client.post('/api/runs', body), 'request_id': body['request_id']}
        if action == 'clear-finished':
            confirm(args, 'Hide ended monitor records (history and files remain intact)?')
            payload = {'confirmed': True}
            if args.status:
                payload['statuses'] = args.status
            return client.post('/api/runs/remove-finished', payload)
        base = '/api/runs/' + identity(args.run_id)
        if action == 'show':
            result = client.get(base)
            result = {**result, 'run_id': result.get('run_id') or result['id']}
            return select_rows([result], args, ('run_id', 'id', 'display_name', 'status', 'project_id', 'gpu_count', 'gpu_ids', 'remote_path', 'progress', 'training', 'error'))[0]
        if action == 'log':
            result = client.get(base + '/log?' + urlencode({'offset': args.offset, 'limit': args.limit, 'tail': str(args.tail).lower()}))
            return result if args.json else result['text']
        if action in {'stop', 'pause', 'remove'}:
            confirm(args, action.capitalize() + ' experiment ' + args.run_id + '?')
            return client.post(base + '/' + action, {'confirmed': True, 'pause_queue': getattr(args, 'pause_queue', False)})
        return client.post(base + '/' + action)
    if group == 'queue':
        if action == 'list': return client.get('/api/queue')
        if action == 'order':
            queue = client.get('/api/queue')
            return call('PUT', '/api/queue/order', {'run_ids': args.run_ids, 'revision': queue['revision']})
        if action == 'move':
            source_machine = args.source_machine or args.machine
            if not source_machine:
                inv = client.get('/api/machines')
                source_machine = inv.get('current') or inv.get('primary') or ''
            if not source_machine:
                raise ValueError('Specify --from MACHINE or --machine MACHINE')
            payload = {
                'source_machine': source_machine,
                'target_machine': args.target_machine,
                'run_ids': args.run_ids,
                'position': 'head' if args.head else 'tail',
            }
            if args.project_id:
                payload['project_id'] = args.project_id
            if getattr(args, 'gpu_ids', None):
                payload['gpu_ids'] = args.gpu_ids
            return client.post('/api/fleet/queue/move', payload)
        if action == 'start':
            return client.post('/api/queue/' + identity(args.run_id) + '/start', {'gpu_ids': args.gpu_ids})
        if action == 'remove':
            confirm(args, 'Remove queued experiment ' + args.run_id + '?')
            return call('DELETE', '/api/queue/' + identity(args.run_id))
        if action.startswith('edit-'):
            base = '/api/queue/' + identity(args.run_id) + '/edit'
            body = {'owner': args.owner}
            if action == 'edit-begin': return client.post(base, body)
            if action == 'edit-cancel':
                if args.yes: body['confirmed'] = True
                return call('DELETE', base, body)
            body.update(token=args.token, revision=args.revision, draft=document(args.file))
            return call('PATCH' if action == 'edit-update' else 'POST', base + ('' if action == 'edit-update' else '/save'), body)
        return client.post('/api/queue/' + action)
    if group == 'history':
        if action == 'list':
            path = '/api/history' + ('?include_removed=true' if args.all or args.visibility in {'removed', 'tracking'} else '')
            return select_rows(client.get(path), args, ('id', 'name', 'status', 'visibility', 'sync_status', 'project_id', 'source'))
        if action == 'storage': return client.get('/api/history/storage' + ('?refresh=true' if args.refresh else ''))
        if action == 'order': return client.post('/api/history/order', {'ids': args.history_ids})
        if action == 'import':
            source = {'kind': args.source, 'path': args.path}
            if args.source == 'local': source['path'] = str(Path(args.path).expanduser().resolve())
            if args.alias: source['ssh_alias'] = args.alias
            return client.post('/api/history/import', {'source': source, 'name': args.name})
        if action == 'sync':
            if not args.history_ids: return client.post('/api/history/refresh')
            return [client.post('/api/history/' + identity(value) + '/sync') for value in dict.fromkeys(args.history_ids)]
        if action == 'sync-running': return client.post('/api/history/sync-running')
        if action == 'export':
            if len(args.history_ids) == 1: return client.get('/api/history/' + identity(args.history_ids[0]) + '/export')
            return client.get('/api/history/export?' + urlencode({'ids': args.history_ids}, doseq=True))
        base = '/api/history/' + identity(args.history_id)
        if action == 'show': return client.get(base)
        if action == 'annotate': return call('PATCH', base + '/parameters', {'field': args.field, 'value': args.value})
        if action == 'metrics':
            result = client.get(base + '/metrics')
            records = result['records']
            if args.metric:
                records = [row for row in records if row.get('metric') == args.metric]
                result['metadata'] = {key: value for key, value in result['metadata'].items() if key == args.metric}
            count = len(records)
            if args.limit: records = records[-args.limit:]
            return {**{key: value for key, value in result.items() if key != 'records'}, 'record_count': count,
                    **({} if args.summary else {'records': records})}
        if action == 'resume': return client.post(base + '/resume-editor')
        if action == 'attach-metrics': return client.post(base + '/attach-metrics', {'source_id': args.source_id, 'request_id': args.request_id})
        if action == 'update': return call('PATCH', base, document(args.file))
        if action == 'delete':
            preview = client.post(base + '/delete-preview', {'scope': args.scope})
            if args.dry_run: return preview
            confirm(args, 'Permanently delete: ' + ', '.join(preview['targets']) + '?')
            return client.post(base + '/delete-confirm', {'confirmation_token': preview['confirmation_token']})
        if action == 'remove': return call('DELETE', base)
        return call('PATCH', base, {'name': args.name} if action == 'rename' else {'visibility': 'archived' if action == 'archive' else 'visible'})
    body = document(args.request_file) if args.request_file else {}
    body['history_ids'] = args.history_ids
    if group == 'table':
        if args.template is not None: body['template_id'] = args.template
        if args.baseline is not None: body['baseline_id'] = args.baseline
        if args.differences: body['differences_only'] = True
        result = client.post('/api/analysis/table', body)
        if not args.json:
            for warning in result.get('warnings', []): print('Warning: ' + str(warning), file=sys.stderr)
        return result if args.json else result['markdown']
    if args.metric is not None: body['metric'] = args.metric
    if args.axis is not None: body['x_axis'] = args.axis
    if args.title is not None: body['title'] = args.title
    result = client.post('/api/analysis/plot/png', body)
    for warning in json.loads(getattr(client, 'last_headers', {}).get('X-Experiment-Warnings', '[]')):
        print('Warning: ' + str(warning), file=sys.stderr)
    return result


def main(argv=None):
    # Redirected Windows streams otherwise inherit an ANSI code page.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = parser().parse_args(argv)
    try:
        if args.machine:
            if args.url:
                raise ValueError('--machine and --url select different routing modes')
            from .machines import select_cli, target
            if args.group == 'matrix':
                # Matrix reads every registered machine through the main workspace.
                target(Config.load(), args.machine)
            else:
                select_cli(Config.load(), args.machine)
        if args.group == 'service' and args.action == 'run':
            from .desktop import main as serve
            serve()
            return 0
        if args.group == 'desktop':
            from .native import main as native
            native(smoke_test=args.smoke_test)
            return 0
        if (args.group == 'plot' or args.group == 'history' and args.action == 'export') and not args.output:
            raise ValueError('Binary exports require --output PATH')
        if args.group == 'batch' and getattr(args, 'output', None):
            target = Path(args.output).expanduser()
            source = getattr(args, 'file', None)
            if source and source != '-' and target.resolve() == Path(source).expanduser().resolve():
                raise ValueError('Batch output must not overwrite its input plan')
            if target.exists() and not target.is_file():
                raise ValueError('Batch output must be a file, not a directory or device')
            if target.exists() and not args.force:
                raise ValueError('Output already exists; use a new path or --force')
            if not target.parent.is_dir():
                raise ValueError('Output directory does not exist')
        result = dispatch(args)
        try:
            output(result, args)
        except (OSError, ValueError) as exc:
            if args.group != 'batch' or not getattr(args, 'output', None):
                raise
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
            print('Could not save batch result; report retained on stdout: ' + str(exc), file=sys.stderr)
            return getattr(result, 'exit_code', 0) or 2
        return getattr(result, 'exit_code', 0)
    except ConfirmationRequired as exc:
        print(str(exc), file=sys.stderr); return 5
    except APIError as exc:
        msg = 'API ' + str(exc.status) + ': ' + str(exc.detail)
        if exc.status == 404 and args.group == 'run' and getattr(args, 'run_id', None):
            from .cli_overview import find_machine_hint
            hints = find_machine_hint(Config.load(), run_id=args.run_id)
            if hints:
                msg += ' (found on --machine ' + ', '.join(hints) + ')'
        print(msg, file=sys.stderr)
        if args.group == 'run' and args.action == 'results':
            return 2 if exc.status in {400, 404, 422} else 3 if exc.status >= 500 else 4
        return 4
    except RemoteError as exc:
        label = 'Connection error' if exc.code in {'TASK_CONNECTION', 'RUN_WAIT_CONNECTION'} else (
            'Cloud task error' if args.group in {'task', 'files'} else 'Remote error')
        print(label + ' [' + exc.code + ']: ' + str(exc), file=sys.stderr); return 3
    except (ValueError, KeyError, TypeError) as exc:
        print('Invalid input: ' + str(exc), file=sys.stderr); return 2
    except (OSError, RuntimeError, urllib.error.URLError) as exc:
        print('Connection/service error: ' + str(exc), file=sys.stderr); return 3


if __name__ == '__main__':
    raise SystemExit(main())
