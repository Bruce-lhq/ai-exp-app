"""Managed cloud programs: submit once and block on the cloud's result stream."""
import argparse
import base64
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import time
import uuid

from .locking import FileLock

MAX_INPUT_BYTES = 32 * 1024 * 1024
CONNECTION_KEYS = ('connection_mode', 'ssh_alias', 'ssh_config_file', 'remote_agent', 'remote_python',
                   'remote_root', 'remote_state_dir', 'remote_tasks_root')


class TaskParser(argparse.ArgumentParser):
    @staticmethod
    def _hoist_machine(tokens):
        """Allow --machine NAME anywhere before -- so AI/users don't hit positional arg traps."""
        hoisted = []
        rest = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok == '--machine' and i + 1 < len(tokens):
                hoisted.extend([tok, tokens[i + 1]])
                i += 2
            elif tok.startswith('--machine='):
                hoisted.append(tok)
                i += 1
            else:
                rest.append(tok)
                i += 1
        return hoisted + rest

    def parse_args(self, args=None, namespace=None):
        values = list(sys.argv[1:] if args is None else args)
        if '--' in values:
            boundary = values.index('--')
            prefix = self._hoist_machine(values[:boundary])
            if any(prefix[i:i + 2] == ['task', 'run'] for i in range(len(prefix) - 1)):
                result = super().parse_args(prefix, namespace)
                if result.group == 'task' and result.action == 'run':
                    result.script_args = values[boundary + 1:]
                    return result
            return super().parse_args(prefix + values[boundary:], namespace)
        return super().parse_args(self._hoist_machine(values), namespace)


class TaskResult(dict):
    def __init__(self, value, exit_code=0):
        super().__init__(value)
        self.exit_code = exit_code


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('Must be a finite positive number of seconds')
    return number


def extend_parser(group, leaf):
    commands = group('task', 'Run cloud programs without local polling; foreground by default')
    run = leaf(commands, 'run', 'Upload and execute once; wait for verified results unless --background')
    run.add_argument('script', nargs='?', help='Local .py/.sh script path, or - to read script from stdin')
    inline = run.add_mutually_exclusive_group()
    inline.add_argument('-c', '--code', dest='inline_code', help='Inline Python script to execute on the cloud without creating a local file')
    inline.add_argument('--sh', dest='inline_sh', help='Inline bash script to execute on the cloud without creating a local file')
    run.add_argument('--input', action='append', default=[], metavar='FILE', help='Attach a regular file under its basename; repeat for more files')
    run.add_argument('--put', action='append', default=[], metavar='SRC:DEST',
                     help='Deploy a local file to an absolute cloud filename before running; replaces regular files and keeps them after cleanup')
    run.add_argument('--project', help='Registered project ID or unique name; select its cloud host and Python environment')
    run.add_argument('--interpreter', help='Override the project/configured cloud interpreter; .sh defaults to bash')
    run.add_argument('--env', action='append', default=[], metavar='KEY=VALUE',
                     help='Literal environment override; repeat for more variables; AI_EXP_TASK_* is reserved')
    run.add_argument('--background', action='store_true', help='Exit after cloud acceptance; use task wait ID when results are needed')
    run.add_argument('--keep-remote', action='store_true', help='Keep the cloud program, inputs and results')
    run.add_argument('--remote-dir', help='New dedicated cloud directory; requires --keep-remote')
    run.add_argument('--task-id', help='Fixed identity for an unchanged submission retry')
    run.add_argument('--no-log-tail', action='store_true', help='Omit inline task.log tail from the completion receipt')
    run.set_defaults(script_args=[])
    run.epilog = 'Pass script arguments after --. The task process does not start the local workbench service.'
    wait = leaf(commands, 'wait', 'Block until one or more tasks finish, receive results, then clean temporary files')
    wait.add_argument('task_ids', nargs='+', metavar='TASK_ID')
    wait.add_argument('--no-log-tail', action='store_true', help='Omit inline task.log tail from the completion receipt')
    for command in (run, wait):
        command.add_argument('--output', '-o', dest='result_dir', help='Local results directory; defaults to workspace/tasks/ID/results')
    cancel = leaf(commands, 'cancel', 'Stop the specified cloud task; use wait to retrieve its result', ('task_id',), dangerous=True)
    for command in (run, wait, cancel):
        command.add_argument('--reconnect-timeout', type=positive_seconds, default=180,
                             help='Automatic disconnection recovery budget in seconds, not a task runtime limit (default 180)')
    listing = leaf(commands, 'list', 'List local task receipts without connecting to the cloud')
    listing.add_argument('--limit', type=int, default=20)
    listing.add_argument('--compact', action='store_true', help='Return compact summary rows (table in text mode, essential fields with --json)')
    listing.add_argument('--state', choices=('prepared', 'starting', 'running', 'succeeded', 'complete', 'failed', 'cancelled', 'unknown'),
                         help='Filter saved state; complete is an alias for succeeded (no live cloud query)')
    from .cli_files import timestamp
    listing.add_argument('--since', type=timestamp, help='Created at/after ISO date (UTC) or timestamp with timezone; filter before limit')
    leaf(commands, 'show', 'Read the last saved local receipt, not a live cloud query', ('task_id',))


def validate_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}', value):
        raise ValueError('Task ID must use 1–96 letters, numbers, underscores or hyphens')
    return value


def save_receipt(path, value, *, preserve_terminal=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.parent / 'receipt.lock', blocking=True):
        if preserve_terminal and path.exists():
            latest = read_receipt(path)
            if latest.get('state') in {'succeeded', 'failed', 'cancelled'}:
                value = {**latest, 'cancel_requested': value.get('cancel_requested', False),
                         'last_cancel_request_at': value['updated_at']}
        _write_receipt(path, value)
    return value


def _write_receipt(path, value):
    fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name != 'nt':
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_receipt(path, config=None):
    if not path.is_file() or path.is_symlink():
        msg = 'No local task receipt: ' + path.parent.name
        if config is not None:
            from .cli_overview import find_machine_hint
            hints = find_machine_hint(config, task_id=path.parent.name)
            if hints:
                msg += ' (found on --machine ' + ', '.join(hints) + ')'
        raise ValueError(msg)
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('task_id') != path.parent.name:
        raise ValueError('Invalid local task receipt')
    return value


def put_paths(value):
    source, separator, suffix = value.rpartition(':/')
    target = '/' + suffix
    normalized = '/' + PurePosixPath(target).as_posix().lstrip('/')
    if (not separator or not source or normalized == '/' or target.endswith('/') or '\0' in target
            or '\\' in target or '..' in target.split('/')):
        raise ValueError('--put requires SRC:/absolute/cloud/filename (not a directory or .. path)')
    return Path(source).expanduser(), normalized


def build_spec(args, project=None):
    from .task_project import validate_environment
    environment = {}
    for item in getattr(args, 'env', []):
        key, separator, value = item.partition('=')
        if not separator:
            raise ValueError('--env requires KEY=VALUE')
        environment[key] = value
    validate_environment(environment)
    if args.remote_dir and not args.keep_remote:
        raise ValueError('--remote-dir requires --keep-remote; temporary tasks always use the configured cloud ROOT')
    if args.remote_dir and (not args.remote_dir.startswith('/') or '\0' in args.remote_dir):
        raise ValueError('--remote-dir must be an absolute cloud path')
    if args.interpreter and ('\0' in args.interpreter or '\n' in args.interpreter or not args.interpreter.strip()):
        raise ValueError('--interpreter must be an existing cloud executable')

    inline_code = getattr(args, 'inline_code', None)
    inline_sh = getattr(args, 'inline_sh', None)
    script_arg = getattr(args, 'script', None)
    if (inline_code is not None or inline_sh is not None) and script_arg is not None:
        raise ValueError('Cannot combine a script file with -c/--code or --sh')
    if inline_code is None and inline_sh is None and script_arg is None:
        raise ValueError('Provide a script path, -c CODE, --sh CMD, or - for stdin')

    files, names, total = [], set(), 0

    def encode_bytes(raw: bytes):
        nonlocal total
        total += len(raw)
        if total > MAX_INPUT_BYTES:
            raise ValueError('Task program, inputs and --put files exceed the 32 MiB upload limit')
        return {'data': base64.b64encode(raw).decode('ascii'), 'sha256': hashlib.sha256(raw).hexdigest()}

    def read(path):
        if path.is_symlink() or not path.is_file():
            raise ValueError('Task inputs must be regular files, not links: ' + str(path))
        with path.open('rb') as stream:
            raw = stream.read(MAX_INPUT_BYTES - total + 1)
        return encode_bytes(raw)

    if inline_code is not None:
        script_name = 'inline.py'
        names.add(script_name)
        files.append({'name': script_name, **encode_bytes((inline_code + ('\n' if not inline_code.endswith('\n') else '')).encode('utf-8'))})
    elif inline_sh is not None:
        script_name = 'inline.sh'
        names.add(script_name)
        files.append({'name': script_name, **encode_bytes((inline_sh + ('\n' if not inline_sh.endswith('\n') else '')).encode('utf-8'))})
    elif script_arg == '-':
        raw_stdin = sys.stdin.read()
        script_name = 'stdin.sh' if (args.interpreter and 'sh' in Path(args.interpreter).name) else 'stdin.py'
        names.add(script_name)
        files.append({'name': script_name, **encode_bytes(raw_stdin.encode('utf-8'))})
    else:
        script = Path(script_arg).expanduser()
        if script.suffix not in {'.py', '.sh'} and not args.interpreter:
            raise ValueError('Specify --interpreter for scripts other than .py or .sh')
        script_name = script.name
        if script_name in {'outputs', 'task.log', '.task-owner.json'}:
            raise ValueError('Duplicate or reserved input filename: ' + script_name)
        if '\\' in script_name or ':' in script_name or '\0' in script_name:
            raise ValueError('Invalid input filename: ' + script_name)
        names.add(script_name)
        files.append({'name': script_name, **read(script)})

    for path in (Path(item).expanduser() for item in args.input):
        if path.name in names or path.name in {'outputs', 'task.log', '.task-owner.json'}:
            raise ValueError('Duplicate or reserved input filename: ' + path.name)
        if '\\' in path.name or ':' in path.name or '\0' in path.name:
            raise ValueError('Invalid input filename: ' + path.name)
        names.add(path.name)
        files.append({'name': path.name, **read(path)})
    puts, destinations = [], set()
    for value in getattr(args, 'put', []):
        source, destination = put_paths(value)
        if destination in destinations:
            raise ValueError('Duplicate --put destination: ' + destination)
        destinations.add(destination)
        puts.append({'path': destination, **read(source), 'mode': source.stat().st_mode & 0o777})
    if len(files) + len(puts) > 10000:
        raise ValueError('Task input bundle has more than 10000 files')
    for destination in destinations:
        if any(str(parent) in destinations for parent in PurePosixPath(destination).parents):
            raise ValueError('--put files conflict with a destination parent directory')
    if any('\0' in value for value in args.script_args):
        raise ValueError('Script arguments cannot contain a null character')
    spec = {'script': script_name, 'files': files, 'args': args.script_args,
            'interpreter': args.interpreter, 'keep_remote': args.keep_remote,
            'remote_dir': args.remote_dir}
    if puts:
        spec['put'] = puts
    if project:
        spec['project'] = {key: project[key] for key in
                           ('id', 'name', 'path', 'python', 'fallback_python', 'environment', 'integration') if key in project}
    if environment:
        spec['environment'] = environment
    return spec


def spec_digest(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def public_receipt(record):
    return {key: value for key, value in record.items() if key not in {'connection', 'spec'}}


def _attach_log_tail(payload, result_dir, args):
    if getattr(args, 'background', False) or getattr(args, 'no_log_tail', False):
        return payload
    from .cli_overview import tail_file_text
    tail = tail_file_text(Path(result_dir) / 'task.log')
    if tail:
        return {**payload, 'log_tail': tail}
    return payload


def _format_task_list_compact(rows):
    from .cli_overview import format_age
    if not rows:
        return '(no tasks)'
    now = time.time()
    lines = [f"{'TASK_ID':<32} | {'STATE':<10} | {'EXIT':<4} | {'AGE':<5} | {'SCRIPT':<18} | OUTPUT"]
    for r in rows:
        tid = str(r.get('task_id') or '')[:32]
        st = str(r.get('state') or '')[:10]
        ec = '-' if r.get('exit_code') is None else str(r.get('exit_code'))
        age = format_age(r.get('updated_at') or r.get('created_at'), now)
        script = str(r.get('script') or '')[:18]
        out = str(r.get('verified_output') or r.get('output') or '')
        lines.append(f"{tid:<32} | {st:<10} | {ec:<4} | {age:<5} | {script:<18} | {out}")
    return '\n'.join(lines)


def dispatch_tasks(args, config):
    if args.url:
        raise ValueError('Task commands use workspace connection settings directly; --url is not supported')
    root = config.data_dir / 'tasks'
    if args.action == 'list':
        if args.limit < 1:
            raise ValueError('--limit must be positive')
        paths = sorted(root.glob('*/receipt.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        state = getattr(args, 'state', None)
        if state == 'complete': state = 'succeeded'
        since = getattr(args, 'since', None)
        rows = []
        for path in paths:
            record = read_receipt(path)
            if state and record.get('state') != state: continue
            if since is not None and (record.get('created_at') is None or record['created_at'] < since): continue
            rows.append(public_receipt(record))
            if len(rows) == args.limit: break
        if getattr(args, 'compact', False):
            if getattr(args, 'json', False):
                return [{k: r[k] for k in ('task_id', 'state', 'exit_code', 'script', 'created_at', 'updated_at', 'output') if k in r} for r in rows]
            return _format_task_list_compact(rows)
        return rows
    from .transport.tasks import execute_task
    if args.action == 'wait':
        ids = list(dict.fromkeys(validate_id(tid) for tid in args.task_ids))
        if len(ids) > 1:
            if args.result_dir:
                raise ValueError('--output cannot be shared across multiple task IDs in one wait')
            return _wait_many_tasks(args, config, root, ids, execute_task)
        task_id = ids[0]
    else:
        task_id = validate_id((args.task_id or uuid.uuid4().hex) if args.action == 'run' else args.task_id)
    folder = root / task_id
    receipt = folder / 'receipt.json'
    if args.action == 'show':
        return public_receipt(read_receipt(receipt, config=config))
    if args.action == 'cancel':
        from .cli import confirm
        record = read_receipt(receipt, config=config)
        confirm(args, 'Stop cloud task ' + task_id + '?')
        settings = {**record['connection'], '_task_state_dir': str(root)}
        result = execute_task(settings, {'version': 1, 'action': 'cancel', 'task_id': task_id,
                                         'expected_digest': record['digest']},
                              None, reconnect_timeout=args.reconnect_timeout)
        record = read_receipt(receipt, config=config)
        record.update(result)
        record.update(last_event='cancel_requested', updated_at=time.time())
        record = save_receipt(receipt, record, preserve_terminal=True)
        return public_receipt(record)
    if args.action == 'wait' and not receipt.exists():
        read_receipt(receipt, config=config)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(folder / 'receive.lock'):
            return _run_or_wait(args, config, task_id, receipt, execute_task)
    except BlockingIOError as exc:
        raise RuntimeError('Another local command is already submitting or waiting for task ' + task_id) from exc


def _wait_many_tasks(args, config, root, task_ids, execute_task):
    from concurrent.futures import ThreadPoolExecutor
    from .transport.ssh import RemoteError

    for tid in task_ids:
        read_receipt(root / tid / 'receipt.json', config=config)

    def wait_one(tid):
        folder = root / tid
        receipt = folder / 'receipt.json'
        try:
            with FileLock(folder / 'receive.lock'):
                res = _run_or_wait(args, config, tid, receipt, execute_task)
            return {'task_id': tid, 'wait_exit_code': res.exit_code, **dict(res)}
        except (RemoteError, OSError, RuntimeError, ValueError) as exc:
            return {'task_id': tid, 'state': 'unknown', 'wait_exit_code': 3, 'error': str(exc)}

    with ThreadPoolExecutor(max_workers=min(8, len(task_ids))) as pool:
        results = list(pool.map(wait_one, task_ids))

    counts = {'total': len(results), 'succeeded': 0, 'failed': 0, 'unknown': 0, 'interrupted': 0}
    for row in results:
        code = row.get('wait_exit_code', 3)
        if code == 0:
            counts['succeeded'] += 1
        elif code == 6:
            counts['failed'] += 1
        elif code == 130:
            counts['interrupted'] += 1
        else:
            counts['unknown'] += 1
    if counts['interrupted']:
        agg = 130
    elif counts['unknown']:
        agg = 3
    elif counts['failed']:
        agg = 6
    else:
        agg = 0
    return TaskResult({
        'complete': counts['unknown'] == 0 and counts['interrupted'] == 0,
        'exit_code': agg,
        'counts': counts,
        'tasks': results,
    }, agg)


def _run_or_wait(args, config, task_id, receipt, execute_task):
    record = read_receipt(receipt, config=config) if receipt.exists() else None
    project, spec = None, None
    if args.action == 'run':
        selector = getattr(args, 'project', None)
        if record is not None:
            project = record.get('project')
            if selector is not None and (not project or selector not in {
                    record.get('project_selector'), project['id'], project['name']}):
                raise ValueError('Task ID already belongs to a different project; use task wait for its original result')
        elif selector is not None:
            from .task_project import select_project
            project = select_project(config, selector)
        spec = build_spec(args, project)
    if record is not None:
        if spec is not None and record['digest'] != spec_digest(spec):
            raise ValueError('Task ID already belongs to different program contents or arguments')
    elif args.action == 'wait':
        read_receipt(receipt, config=config)
    else:
        settings = config.local_settings
        connection = {key: settings[key] for key in CONNECTION_KEYS}
        connection['remote_agent'] = os.environ.get('AI_EXP_REMOTE_AGENT', connection['remote_agent'])
        if project:
            connection['ssh_alias'] = project['ssh_alias']
        record = {'version': 1, 'task_id': task_id, 'digest': spec_digest(spec), 'state': 'prepared',
                  'created_at': time.time(), 'connection': connection,
                  'script': spec['script'], 'keep_remote': spec['keep_remote']}
        if project:
            record.update(project=project, project_selector=getattr(args, 'project', None))
        if spec.get('put'):
            record['put'] = [{**{key: item[key] for key in ('path', 'sha256')}, 'status': 'pending'}
                             for item in spec['put']]
    result_dir = Path(args.result_dir).expanduser().absolute() if args.result_dir else Path(
        record.get('verified_output') or record.get('output') or receipt.parent / 'results')
    if result_dir.is_symlink() or (result_dir.exists() and not result_dir.is_dir()):
        raise ValueError('--output must be a local directory, not a file or symlink')
    record['output'] = str(result_dir)
    if not getattr(args, 'background', False):
        record['results_verified'] = False
    record['updated_at'] = time.time()
    save_receipt(receipt, record)
    print('Task ID: ' + task_id + ' (use task wait with this ID to receive the original result)', file=sys.stderr)

    def event(value):
        task = value.get('task', {})
        if task.get('task_id', task_id) != task_id or task.get('digest', record['digest']) != record['digest']:
            raise ValueError('Cloud task identity does not match the saved receipt')
        record.update(task)
        record.update(last_event=value['type'], updated_at=time.time())
        if value['type'] == 'verified':
            record.update(files=value['files'], manifest_digest=value['manifest_digest'],
                          results_verified=True, verified_output=str(result_dir))
        if value['type'] == 'connecting':
            record['connection_attempts'] = value['attempt']
        if value['type'] == 'disconnected':
            record['connection_error'] = value.get('error')
        elif value['type'] == 'accepted':
            record.pop('connection_error', None)
        save_receipt(receipt, record)

    request = {'version': 1, 'action': args.action, 'task_id': task_id,
               'background': bool(getattr(args, 'background', False)),
               'expected_digest': record['digest']}
    if spec is not None:
        request['spec'] = spec
    settings = {**record['connection'], '_task_state_dir': str(receipt.parent.parent)}
    try:
        result = execute_task(settings, request, result_dir, on_event=event,
                              reconnect_timeout=args.reconnect_timeout)
    except KeyboardInterrupt:
        record.update(last_event='interrupted', updated_at=time.time())
        save_receipt(receipt, record)
        print('Stopped waiting; the cloud task is not cancelled. Resume with task wait ' + task_id, file=sys.stderr)
        return TaskResult(public_receipt(record), 130)
    except ValueError as exc:
        raise RuntimeError('Task result transfer did not complete: ' + str(exc)) from exc
    record.update(result)
    record['updated_at'] = time.time()
    save_receipt(receipt, record)
    failed = record.get('exit_code') not in (None, 0)
    payload = _attach_log_tail(public_receipt(record), result_dir, args)
    return TaskResult(payload, 6 if failed else 0)
