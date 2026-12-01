"""Wait for an existing experiment without starting the polling workbench service."""
import json
import os
import re
import sys
import time
from argparse import Namespace

from .cli_tasks import CONNECTION_KEYS, TaskResult
from .db import read_document
from .locking import FileLock
from .transport.task_results import atomic_json, safe_path


def initial_receipt(config, run_id):
    database = config.data_dir / 'app.sqlite3'
    run = read_document(database, 'runs', run_id) or {}
    pending = read_document(database, 'submissions', run_id) if not run else None
    if run.get('external'):
        raise ValueError('run wait requires a platform-managed experiment; external processes have no verified completion result')
    payload = (pending or {}).get('payload', {})
    if payload.get('run_id') != run_id:
        payload = {}
    settings = config.local_settings
    source = {key: settings[key] for key in CONNECTION_KEYS}
    source['remote_agent'] = os.environ.get('AI_EXP_REMOTE_AGENT', source['remote_agent'])
    source['ssh_alias'] = run.get('ssh_alias') or ((pending or {}).get('alias') if payload else None) or source['ssh_alias']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', source['ssh_alias']) or source['ssh_alias'].startswith('-'):
        raise ValueError('Invalid experiment SSH alias')
    expected = {key: run[key] for key in ('project_id', 'remote_path', 'created_at') if run.get(key) is not None}
    if not expected.get('remote_path') and run.get('run_dir'):
        expected['remote_path'] = run['run_dir']
    if not expected.get('project_id') and payload.get('project_id'):
        expected['project_id'] = payload['project_id']
    return {'version': 1, 'run_id': run_id, 'fixed_source': source,
            'expected': expected, 'created_at': time.time(), 'complete': False}


def public_receipt(record, path):
    return {**record.get('run', {'run_id': record['run_id']}), 'receipt': str(path),
            'wait_complete': record.get('complete', False), 'last_event': record.get('last_event'),
            'connection_attempts': record.get('connection_attempts', 0)}


def dispatch_run_wait(args, config):
    if args.url:
        raise ValueError('run wait uses workspace cloud settings directly; --url is not supported')
    ids = list(dict.fromkeys(args.run_ids))
    if len(ids) > 100:
        raise ValueError('Wait for at most 100 distinct experiments per command')
    for identity in ids:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', identity):
            raise ValueError('Run ID must use 1–100 letters, numbers, underscores or hyphens')
    if len(ids) > 1:
        from .cli_run_wait_batch import wait_many
        return wait_many(args, config, ids)
    return wait_one(Namespace(**{**vars(args), 'run_id': ids[0]}), config)


def wait_one(args, config, *, reconnect_budget=None, stop_event=None):
    folder = safe_path(config.data_dir / 'run-waits' / args.run_id)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(folder / 'wait.lock'):
            return wait_locked(args, config, folder / 'receipt.json',
                               reconnect_budget=reconnect_budget, stop_event=stop_event)
    except BlockingIOError as exc:
        raise RuntimeError('Another local command is already waiting for experiment ' + args.run_id) from exc


def prepare_wait(config, run_id, path):
    if path.exists():
        if path.is_symlink():
            raise ValueError('Run wait receipt must not be a symbolic link')
        record = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(record, dict) or record.get('run_id') != run_id:
            raise ValueError('Invalid run wait receipt identity')
        if record.get('complete'):
            # A new invocation follows the current attempt after a later resume.
            # Interrupted waits retain their cursor and finish the original attempt.
            record.pop('cursor', None)
            record.pop('run', None)
    else:
        record = initial_receipt(config, run_id)
    record.update(complete=False, last_event='prepared', updated_at=time.time())
    record.pop('error', None)
    atomic_json(path, record)
    print('Waiting for experiment ' + run_id + '; local receipt: ' + str(path), file=sys.stderr)

    def event(frame):
        run = frame.get('run')
        if run is not None:
            if not isinstance(run, dict) or (run.get('run_id') or run.get('id')) != run_id:
                raise ValueError('Cloud experiment identity does not match the waiting receipt')
            record['run'] = run
            for key in ('project_id', 'remote_path', 'created_at'):
                if run.get(key) is not None:
                    record['expected'].setdefault(key, run[key])
        if 'cursor' in frame:
            record['cursor'] = frame['cursor']
            if isinstance(frame['cursor'], dict) and frame['cursor'].get('state_dir') is not None:
                record['expected'].setdefault('state_dir', frame['cursor']['state_dir'])
        if frame['type'] == 'connecting':
            record['connection_attempts'] = frame['attempt']
        if frame['type'] == 'disconnected':
            record['error'] = frame.get('error')
        elif frame['type'] in {'accepted', 'bound', 'complete'}:
            record.pop('error', None)
        record.update(last_event=frame['type'], updated_at=time.time())
        atomic_json(path, record)

    request = {'version': 1, 'run_id': run_id, 'expected': record['expected']}
    if 'cursor' in record:
        request['cursor'] = record['cursor']
    settings = {**record['fixed_source'], '_task_state_dir': str(config.data_dir / 'tasks')}
    return record, request, settings, event


def finish_wait(record, path, result):
    record.update(complete=True, connection_attempts=result.get('connection_attempts', record.get('connection_attempts', 0)))
    atomic_json(path, record)
    return TaskResult(public_receipt(record, path), 0 if result.get('success') is True else 6)


def interrupt_wait(record, path):
    record.update(last_event='interrupted', updated_at=time.time())
    atomic_json(path, record)
    return TaskResult(public_receipt(record, path), 130)


def fail_wait(record, path, exc):
    record.update(last_event='error', error=str(exc), updated_at=time.time())
    atomic_json(path, record)


def wait_locked(args, config, path, *, reconnect_budget=None, stop_event=None):
    from .transport.run_wait import wait_run
    record, request, settings, event = prepare_wait(config, args.run_id, path)
    try:
        options = {}
        if reconnect_budget is not None: options['reconnect_budget'] = reconnect_budget
        if stop_event is not None: options['stop_event'] = stop_event
        result = wait_run(settings, request, on_event=event, reconnect_timeout=args.reconnect_timeout, **options)
        event({'type': 'complete', 'run': result})
    except KeyboardInterrupt:
        print('Stopped waiting; the experiment continues. Resume with run wait ' + args.run_id, file=sys.stderr)
        return interrupt_wait(record, path)
    except Exception as exc:
        fail_wait(record, path, exc)
        if isinstance(exc, ValueError):
            raise RuntimeError('Experiment wait result could not be verified: ' + str(exc)) from exc
        raise
    return finish_wait(record, path, result)
