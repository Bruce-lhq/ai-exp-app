"""Cloud metadata scans run as managed tasks; searches use local indexes only."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

from . import cli_tasks, file_scan
from .transport.task_results import Results, atomic_json


def nonnegative(value):
    number = int(value)
    if not 0 <= number <= 2**63 - 1:
        raise argparse.ArgumentTypeError('Must be a nonnegative 64-bit integer')
    return number


def timestamp(value):
    try:
        date = datetime.fromisoformat(value)
        if len(value) == 10:
            date = date.replace(tzinfo=timezone.utc)
        if date.tzinfo is None:
            raise ValueError('Include a timezone, for example 2026-11-07T00:00:00+08:00')
        return date.timestamp()
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use an ISO 8601 date or timestamp with timezone: ' + str(exc)) from exc


def extend_parser(group, leaf):
    commands = group('files', 'Index cloud file metadata once and search locally without SSH')
    index = leaf(commands, 'index', 'Scan explicit cloud roots through a managed task and save the complete metadata index')
    find = leaf(commands, 'find', 'Search the local cloud-file index; does not connect unless --refresh is given')
    find.epilog = 'Result item fields: size_bytes (bytes), modified_at (Unix epoch seconds), modified_iso (UTC ISO 8601).'
    for command in (index, find):
        command.add_argument('--root', action='append', default=[], required=command is index,
                             help='Absolute cloud subtree; repeat for a union')
        command.add_argument('--exclude', action='append', default=[], help='Subtract this cloud subtree; repeat to exclude more')
        command.add_argument('--include-all', action='store_true',
                             help='Scan .venv, __pycache__, .git and node_modules too; find requires --refresh, and --exclude still applies')
    index.add_argument('--background', action='store_true', help='Return after cloud acceptance; use files wait TASK_ID to receive and index')
    wait = leaf(commands, 'wait', 'Receive the original index task and install its local index', ('task_id',))
    for command in (index, find, wait):
        command.add_argument('--reconnect-timeout', type=cli_tasks.positive_seconds, default=180,
                             help='Connection recovery budget in seconds for scans, not a scan runtime limit')
    find.add_argument('--index', dest='index_id', help='Use this snapshot ID from files index/wait')
    find.add_argument('--refresh', action='store_true', help='Scan the explicit --root scope in the foreground before searching')
    find.add_argument('--name', help='Case-sensitive filename glob, e.g. *.pt; quote wildcard patterns')
    find.add_argument('--path', help='Case-sensitive glob against the complete cloud path')
    find.add_argument('--type', dest='kind', choices=['file', 'directory', 'symlink', 'other'])
    find.add_argument('--min-size', type=nonnegative, help='Minimum size in bytes, inclusive')
    find.add_argument('--max-size', type=nonnegative, help='Maximum size in bytes, inclusive')
    find.add_argument('--modified-after', type=timestamp, help='Inclusive ISO timestamp with timezone; bare date means UTC midnight')
    find.add_argument('--modified-before', type=timestamp, help='Inclusive ISO timestamp with timezone; bare date means UTC midnight')
    find.add_argument('--limit', type=nonnegative, default=100, help='Positive result limit (default 100); full index remains saved')
    find.add_argument('--offset', type=nonnegative, default=0, help='Skip matches in ascending cloud-path order')


def result(value):
    return cli_tasks.TaskResult(value, 0 if value.get('coverage_complete') else 3)


def _install(config, task_id, receipt, connection):
    if receipt.get('state') != 'succeeded' or not receipt.get('results_verified'):
        return cli_tasks.TaskResult({**receipt, 'indexed': False, 'next_command': 'ai-experiment files wait ' + task_id},
                                   getattr(receipt, 'exit_code', 0) or 3)
    from .file_index import import_index
    output = Path(receipt.get('verified_output') or receipt['output'])
    installed = import_index(config.data_dir / 'file-indexes', output, task_id, connection)
    return result({**installed, 'task_id': task_id, 'indexed': True,
                   'coverage_complete': installed['complete']})


def _scan(args, config):
    task_id = uuid.uuid4().hex
    scope = {'version': 1, 'roots': file_scan.normalize_paths(args.root),
             'excludes': file_scan.normalize_paths(args.exclude), 'include_all': args.include_all}
    if not scope['roots']:
        raise ValueError('Specify at least one --root; no implicit whole-system scan')
    folder = config.data_dir / 'file-indexes' / 'jobs' / task_id
    folder.mkdir(parents=True)
    settings = config.local_settings
    connection = {key: settings[key] for key in cli_tasks.CONNECTION_KEYS}
    atomic_json(folder / 'job.json', {'task_id': task_id, 'connection': connection})
    atomic_json(folder / 'scope.json', scope)
    task = SimpleNamespace(group='task', action='run', url=None, task_id=task_id,
                           script=str(Path(file_scan.__file__).resolve()), input=[str(folder / 'scope.json')],
                           script_args=['scope.json'], interpreter=None, keep_remote=False, remote_dir=None,
                           background=getattr(args, 'background', False), result_dir=None,
                           reconnect_timeout=args.reconnect_timeout)
    print('File index task: ' + task_id + ' (resume with ai-experiment files wait ' + task_id + ')', file=sys.stderr)
    receipt = cli_tasks.dispatch_tasks(task, config)
    if task.background or getattr(receipt, 'exit_code', 0):
        return cli_tasks.TaskResult({**receipt, 'indexed': False,
                                   'next_command': 'ai-experiment files wait ' + task_id},
                                   getattr(receipt, 'exit_code', 0))
    return _install(config, task_id, receipt, connection)


def _wait(args, config):
    task_id = cli_tasks.validate_id(args.task_id)
    job_path = config.data_dir / 'file-indexes' / 'jobs' / task_id / 'job.json'
    if not job_path.is_file():
        raise ValueError('No local file-index job: ' + task_id)
    job = json.loads(job_path.read_text(encoding='utf-8'))
    if job.get('task_id') != task_id:
        raise ValueError('File-index job identity does not match')
    receipt = cli_tasks.read_receipt(config.data_dir / 'tasks' / task_id / 'receipt.json')
    # Re-importing a verified, already received index never reconnects to the cloud.
    if receipt.get('results_verified') and receipt.get('state') == 'succeeded':
        output = receipt.get('verified_output') or receipt['output']
        received = Results(output, task_id)
        try:
            verified = received.already_verified(receipt.get('manifest_digest'), receipt.get('files'))
        finally:
            received.close()
        if verified:
            return _install(config, task_id, receipt, job['connection'])
    task = SimpleNamespace(group='task', action='wait', task_id=task_id, url=None,
                           result_dir=None, reconnect_timeout=args.reconnect_timeout)
    receipt = cli_tasks.dispatch_tasks(task, config)
    return _install(config, task_id, receipt, job['connection'])


def dispatch_files(args, config):
    if args.url:
        raise ValueError('File indexes use this workspace and its cloud settings; --url is not supported')
    if args.action == 'index':
        return _scan(args, config)
    if args.action == 'wait':
        return _wait(args, config)
    if args.limit < 1:
        raise ValueError('--limit must be positive')
    for lower, upper, label in ((args.min_size, args.max_size, 'size'),
                                (args.modified_after, args.modified_before, 'modification time')):
        if lower is not None and upper is not None and lower > upper:
            raise ValueError('Minimum ' + label + ' must not exceed maximum')
    roots, excludes = file_scan.normalize_paths(args.root), file_scan.normalize_paths(args.exclude)
    index_id = args.index_id
    if args.include_all and not args.refresh:
        raise ValueError('--include-all requires --refresh when searching; it cannot recover unindexed files offline')
    if args.refresh:
        if index_id or not roots:
            raise ValueError('--refresh requires explicit --root and cannot be combined with --index')
        indexed = _scan(args, config)
        if not indexed.get('indexed'):
            return indexed
        index_id = indexed['snapshot_id']
    from .file_index import find_files
    found = find_files(config.data_dir / 'file-indexes', connection=config.local_settings,
                       index_id=index_id, roots=roots, excludes=excludes, name=args.name, path=args.path,
                       kind=args.kind, min_size=args.min_size, max_size=args.max_size,
                       modified_after=args.modified_after, modified_before=args.modified_before,
                       limit=args.limit, offset=args.offset)
    return result(found)
