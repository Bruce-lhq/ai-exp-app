"""Shared source streams retain independent cloud bindings and partial receipts."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import json
import sys
import threading
import time
import uuid

from .cli_run_wait import (fail_wait, finish_wait, initial_receipt, interrupt_wait,
                           prepare_wait, public_receipt)
from .cli_tasks import TaskResult
from .locking import FileLock
from .transport.ssh import RemoteError
from .transport.task_results import atomic_json, safe_path
from .transport.wait_budget import ReconnectBudget


def wait_many(args, config, ids):
    # Reject known invalid input before starting any waits; existing receipts keep
    # their frozen source even if the current workspace configuration has changed.
    for identity in ids:
        path = safe_path(config.data_dir / 'run-waits' / identity / 'receipt.json')
        if not path.exists():
            initial_receipt(config, identity)
    budget, stopped = ReconnectBudget(args.reconnect_timeout), threading.Event()
    path = safe_path(config.data_dir / 'run-waits' / 'batches' / uuid.uuid4().hex / 'receipt.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = {identity: {'run_id': identity, 'status': 'waiting', 'success': False,
                      'exit_code': None, 'wait_exit_code': None, 'wait_complete': False,
                      'receipt': str(config.data_dir / 'run-waits' / identity / 'receipt.json'),
                      'failure_reason': None} for identity in ids}
    created_at = time.time()
    save_lock = threading.Lock()

    def save(interrupted=False):
        codes = [row['wait_exit_code'] for row in rows.values()]
        exit_code = (130 if interrupted or 130 in codes else None if None in codes
                     else 3 if 3 in codes else 6 if 6 in codes else 0)
        result = {'runs': [rows[identity] for identity in ids],
                  'complete': all(row['wait_complete'] for row in rows.values()),
                  'exit_code': exit_code, 'receipt': str(path),
                  'counts': {'total': len(ids), 'succeeded': codes.count(0), 'failed': codes.count(6),
                             'unknown': codes.count(3), 'interrupted': codes.count(130), 'pending': codes.count(None)},
                  'reconnect_budget': budget.snapshot(), 'created_at': created_at, 'updated_at': time.time()}
        atomic_json(path, result)
        return TaskResult(result, exit_code or 0)

    def update(identity, result):
        row = {**result, 'wait_exit_code': result.exit_code}
        row.setdefault('exit_code', None)
        row.setdefault('status', 'unknown')
        row.setdefault('success', False)
        row['failure_reason'] = (None if result.exit_code == 0 else result.get('error') or
                                 ('Local waiting interrupted' if result.exit_code == 130 else
                                  'Experiment ended with status ' + row['status']
                                  + ' (exit code ' + str(row['exit_code']) + ')'))
        with save_lock:
            rows[identity] = row
            save()

    def unknown(identity, receipt, exc):
        previous = {}
        try:
            if receipt.is_file() and not receipt.is_symlink():
                record = json.loads(receipt.read_text(encoding='utf-8'))
                if record.get('run_id') == identity:
                    previous = public_receipt(record, receipt)
        except (OSError, ValueError, AttributeError):
            pass
        update(identity, TaskResult({**previous, 'run_id': identity, 'receipt': str(receipt),
               'last_known_status': previous.get('status'), 'status': 'unknown',
               'exit_code': None, 'success': False, 'wait_complete': False,
               'error': str(exc), 'error_code': getattr(exc, 'code', type(exc).__name__)}, 3))

    def worker(group):
        from .transport.run_wait import wait_runs
        settings = group[0][3]
        bindings = {request['run_id']: (receipt, record, event)
                    for receipt, record, request, _, event in group}

        def fail(identity, exc):
            receipt, record, _ = bindings.pop(identity)
            try:
                fail_wait(record, receipt, exc)
            except OSError as write_error:
                exc = write_error
            unknown(identity, receipt, exc)

        def receive(identity, frame):
            if identity not in bindings:
                return False
            receipt, record, event = bindings[identity]
            kind = frame['type']
            try:
                if kind == 'error':
                    raise RemoteError(frame.get('code', 'RUN_WAIT_ERROR'),
                                      frame.get('message', 'Experiment wait failed'))
                event(frame)
                if kind == 'complete':
                    result = {**frame['run'], 'connection_attempts': frame.get(
                        'connection_attempts', frame['run'].get('connection_attempts', record.get('connection_attempts', 0)))}
                    update(identity, finish_wait(record, receipt, result))
                    del bindings[identity]
            except Exception as exc:
                fail(identity, exc)
                return False

        try:
            wait_runs(settings, [item[2] for item in group], on_event=receive,
                      reconnect_budget=budget, stop_event=stopped)
        except KeyboardInterrupt:
            for identity, (receipt, record, _) in bindings.items():
                update(identity, interrupt_wait(record, receipt))
            return
        except Exception as exc:
            for identity in tuple(bindings):
                fail(identity, exc)
            return
        for identity in tuple(bindings):
            fail(identity, ValueError('Shared wait ended without an outcome for this experiment'))

    save()
    print('Waiting for ' + str(len(ids)) + ' experiments; aggregate receipt: ' + str(path), file=sys.stderr)
    interrupted = False
    with ExitStack() as locks:
        groups = {}
        executor = None
        try:
            for identity in ids:
                receipt = safe_path(config.data_dir / 'run-waits' / identity / 'receipt.json')
                try:
                    receipt.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        locks.enter_context(FileLock(receipt.parent / 'wait.lock'))
                    except BlockingIOError as exc:
                        raise RuntimeError('Another local command is already waiting for experiment ' + identity) from exc
                    record, request, settings, event = prepare_wait(config, identity, receipt)
                    source = json.dumps(settings, sort_keys=True)
                    groups.setdefault(source, []).append((receipt, record, request, settings, event))
                except Exception as exc:
                    unknown(identity, receipt, exc)
            if groups:
                executor = ThreadPoolExecutor(max_workers=len(groups), thread_name_prefix='run-wait-source')
                futures = [executor.submit(worker, group) for group in groups.values()]
                for future in as_completed(futures):
                    future.result()
        except KeyboardInterrupt:
            interrupted = True
            stopped.set()
        except BaseException:
            stopped.set()
            raise
        finally:
            # Keep receipt locks until all local readers have persisted cursors.
            if executor:
                executor.shutdown(wait=True)
        if interrupted:
            for row in rows.values():
                if row['wait_exit_code'] is None:
                    row.update(wait_exit_code=130, failure_reason='Interrupted before waiting started')
        return save(interrupted)
