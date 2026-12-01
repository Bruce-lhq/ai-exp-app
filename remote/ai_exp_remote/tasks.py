"""Detached one-shot tasks with a blocking, acknowledged result channel."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

from .config import settings as configured_settings
from .runner import alive, execute_attempt, identity, stop_attempt
from .state import AgentError, atomic_json
from .tasks_files import LINE_LIMIT, canonical_digest, decode_spec, manifest, stream_files
from .tasks_project import executable, resolve_environment, resolve_interpreter
from . import tasks_put

TERMINAL = {'succeeded', 'failed', 'cancelled', 'unknown'}
HANDSHAKE_TIMEOUT = 30


def record_dir(settings, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', task_id):
        raise AgentError('TASK_ID', 'Invalid task ID')
    root = Path(settings['remote_state_dir']).expanduser().resolve() / 'tasks'
    root.mkdir(parents=True, exist_ok=True)
    folder = root / task_id
    if folder.is_symlink():
        raise AgentError('TASK_PATH', 'Task record must not be a symbolic link')
    return folder


@contextlib.contextmanager
def locked(folder, name='record.lock'):
    import fcntl
    with (Path(folder) / name).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_record(folder):
    try:
        return json.loads((Path(folder) / 'task.json').read_text())
    except FileNotFoundError as exc:
        raise AgentError('TASK_NOT_FOUND', 'Task does not exist; wait never submits a new task') from exc


def public(task):
    return {key: task[key] for key in (
        'task_id', 'digest', 'state', 'remote_dir', 'keep_remote', 'created_at', 'ended_at',
        'exit_code', 'process_exit_code', 'error', 'inputs_cleaned', 'cleaned', 'manifest_digest',
        'cancel_requested', 'cleanup_error', 'put', 'interpreter', 'interpreter_source') if key in task}


def workspace(task):
    path = Path(task['remote_dir'])
    if path.is_symlink() or not path.is_dir():
        raise AgentError('TASK_DIRECTORY_CHANGED', 'Task directory is missing or replaced')
    stat = path.stat()
    if [stat.st_dev, stat.st_ino] != task['workspace_identity']:
        raise AgentError('TASK_DIRECTORY_CHANGED', 'Task directory identity has changed')
    owner_path = path / '.task-owner.json'
    if owner_path.is_symlink():
        raise AgentError('TASK_DIRECTORY_CHANGED', 'Task directory ownership marker was replaced')
    try:
        owner = json.loads(owner_path.read_text())
    except (OSError, ValueError) as exc:
        raise AgentError('TASK_DIRECTORY_CHANGED', 'Task directory ownership cannot be verified') from exc
    if owner != {'task_id': task['task_id'], 'digest': task['digest']}:
        raise AgentError('TASK_DIRECTORY_CHANGED', 'Task directory ownership does not match')
    return path


def supervisor_command(folder):
    agent = Path(sys.argv[0]).resolve()
    if agent.suffix == '.pyz':
        return [sys.executable, str(agent), 'task-supervise', str(folder)]
    return [sys.executable, '-m', 'ai_exp_remote.tasks', 'supervise', str(folder)]


def submit(settings, task_id, spec):
    decoded, puts = decode_spec(spec)
    digest = canonical_digest(spec)
    folder = record_dir(settings, task_id)
    folder.mkdir(exist_ok=True)
    with locked(folder):
        if (folder / 'task.json').exists():
            task = read_record(folder)
            if task['digest'] != digest:
                raise AgentError('TASK_CONFLICT', 'This task ID belongs to different inputs')
        else:
            if (folder / 'created').exists():
                raise AgentError('TASK_STATE_MISSING', 'Task identity exists but its state is missing; refusing to replay')
            (folder / 'created').touch(exist_ok=False)
            root = Path(settings.get('remote_tasks_root') or settings['remote_root']).expanduser().resolve()
            root.mkdir(parents=True, exist_ok=True)
            work = Path(spec.get('remote_dir') or str(root / ('.ai-exp-task-' + task_id)))
            if work.is_symlink() or work.exists():
                raise AgentError('TASK_DIRECTORY_EXISTS', 'Task needs a new dedicated directory')
            work = work.resolve()
            work.mkdir(mode=0o700, parents=True)
            stat = work.stat()
            task = dict(task_id=task_id, digest=digest, state='starting', remote_dir=str(work),
                        keep_remote=spec.get('keep_remote', False), created_at=time.time(),
                        workspace_identity=[stat.st_dev, stat.st_ino], inputs=list(decoded), cleaned=False)
            if puts:
                task['put'] = [{'path': item['path'], 'sha256': item['sha256'], 'size': len(item['data']),
                                'mode': item['mode'], 'status': 'pending'} for item in puts]
            atomic_json(work / '.task-owner.json', {'task_id': task_id, 'digest': digest})
            atomic_json(folder / 'task.json', task)
            try:
                for name, data in decoded.items():
                    target = work / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open('xb') as stream:
                        stream.write(data)
                (work / 'outputs').mkdir()
                (work / 'task.log').touch()
                interpreter, source = resolve_interpreter(settings, spec, check_commands=False)
                environment = {**os.environ, **resolve_environment(spec, interpreter, work),
                               'AI_EXP_TASK_ID': task_id, 'AI_EXP_TASK_DIR': str(work),
                               'AI_EXP_TASK_OUTPUT': str(work / 'outputs')}
                if '/' not in interpreter:
                    search_path = os.pathsep.join(str(work / entry) for entry in
                                                  environment.get('PATH', os.defpath).split(os.pathsep))
                    executable(interpreter, search_path=search_path)
                task.update(interpreter=interpreter, interpreter_source=source)
                atomic_json(folder / 'task.json', task)
                tasks_put.validate_targets(puts, work, folder.parent)
                for item, status in zip(puts, task.get('put', [])):
                    status['status'] = 'writing'
                    atomic_json(folder / 'task.json', task)
                    try:
                        status['mode'] = tasks_put.put_file(item)
                    except Exception as exc:
                        status.update(status='failed', error=str(exc))
                        raise
                    status['status'] = 'done'
                    atomic_json(folder / 'task.json', task)
                atomic_json(folder / 'spec.json', {'argv': [interpreter, str(work / spec['script']), *spec.get('args', [])],
                            'cwd': str(work), 'env': environment, 'launch_log': str(work / 'task.log')})
                # Persist task identity before launching. A missing handshake never triggers a replay.
                subprocess.Popen(supervisor_command(folder), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            except Exception as exc:
                atomic_json(folder / 'exit.json', {'exit_code': -1, 'error': str(exc), 'at': time.time()})
                task.update(state='failed', exit_code=-1, error=str(exc), ended_at=time.time())
                atomic_json(folder / 'task.json', task)
    # An accepted background task must have an independently running owner.
    deadline = time.monotonic() + HANDSHAKE_TIMEOUT
    while True:
        task = read_record(folder)
        if task['state'] == 'unknown':
            raise AgentError('TASK_STATE_UNKNOWN', task.get('error', 'Task execution state is unknown'))
        if (folder / 'supervisor.json').exists() or task['state'] in TERMINAL:
            if sys.platform.startswith('linux') and task['state'] not in TERMINAL:
                supervisor = json.loads((folder / 'supervisor.json').read_text())
                if not supervisor or not alive(supervisor):
                    if (folder / 'exit.json').exists():
                        return finalize(folder)
                    raise AgentError('TASK_STATE_UNKNOWN', 'Task supervisor disappeared without exit evidence; keep the original task ID')
            if task['state'] in TERMINAL and 'files' not in task:
                finalize(folder)
            return read_record(folder)
        if time.monotonic() >= deadline:
            raise AgentError('TASK_START_UNKNOWN', 'Supervisor handshake is missing; keep the original task ID')
        time.sleep(0.05)


def remove_inputs(task):
    if task['keep_remote']:
        return
    work = workspace(task)
    for name in task['inputs']:
        target = work
        for part in Path(name).parts:
            target /= part
            if target.is_symlink():
                target.unlink()
                break
        else:
            if target.is_file():
                target.unlink()
    task['inputs_cleaned'] = True


def finalize(folder):
    folder = Path(folder)
    with locked(folder):
        task = read_record(folder)
        if 'files' in task or task.get('cleaned'):
            return task
        ended = json.loads((folder / 'exit.json').read_text())
        code = ended['exit_code']
        task.update(exit_code=code, ended_at=ended.get('at', time.time()),
                    state='cancelled' if task.get('cancel_requested') else 'succeeded' if code == 0 else 'failed')
        if ended.get('error'):
            task['error'] = ended['error']
        work = workspace(task)
        try:
            remove_inputs(task)
            files = manifest(work)
        except Exception as exc:
            # Preserve the execution outcome and return diagnostics even for invalid output paths.
            task.update(state='failed', process_exit_code=code, exit_code=-1, error=str(exc))
            log = work / 'task.log'
            if log.is_symlink():
                log.unlink()
            elif log.is_dir():
                shutil.rmtree(log)
            with log.open('ab') as stream:
                stream.write(('\nTask result error: ' + str(exc) + '\n').encode('utf-8'))
            files = manifest(work, log_only=True)
        task.update(files=files, manifest_digest=canonical_digest(files))
        atomic_json(folder / 'task.json', task)
        (folder / 'spec.json').unlink(missing_ok=True)
        return task


def supervise(folder):
    folder = Path(folder)
    with locked(folder):
        marker = folder / 'supervisor-started'
        if marker.exists():
            return
        marker.touch(exist_ok=False)
        task = read_record(folder)
        if task['state'] in TERMINAL:
            return
        task['state'] = 'running'
        atomic_json(folder / 'task.json', task)
        atomic_json(folder / 'supervisor.json', identity(os.getpid()))
    # execute_attempt owns the process, identity, log and durable exit evidence.
    execution = threading.Thread(target=execute_attempt, args=(folder / 'spec.json',))
    execution.start()
    signaled_at = None
    while execution.is_alive():
        execution.join(0.2)
        if not (folder / 'cancel-requested').exists() or not (folder / 'identity.json').exists():
            continue
        process = json.loads((folder / 'identity.json').read_text())
        if process and signaled_at is None:
            stop_attempt(process)
            signaled_at = time.monotonic()
        elif process and signaled_at is not None and time.monotonic() - signaled_at >= 5 and alive(process):
            if process['pgid'] != process['pid']:
                raise AgentError('IDENTITY_MISMATCH', 'Refusing to stop a non-independent task group')
            os.killpg(process['pgid'], signal.SIGKILL)
    if (folder / 'exit.json').exists():
        finalize(folder)


def await_task(folder):
    folder = Path(folder)
    while True:
        task = read_record(folder)
        if task['state'] in TERMINAL or 'files' in task:
            if task['state'] == 'unknown':
                raise AgentError('TASK_STATE_UNKNOWN', task.get('error', 'Task execution state is unknown'))
            return task if 'files' in task else finalize(folder)
        if (folder / 'exit.json').exists():
            return finalize(folder)
        handshake = folder / 'supervisor.json'
        supervisor = json.loads(handshake.read_text()) if handshake.exists() else None
        if sys.platform.startswith('linux') and (
                supervisor and not alive(supervisor) or
                not supervisor and time.time() - task['created_at'] > HANDSHAKE_TIMEOUT):
            # Reconcile late exit evidence before declaring an interrupted startup unknown.
            with locked(folder):
                task = read_record(folder)
                if (folder / 'exit.json').exists() or task['state'] in TERMINAL:
                    continue
                task.update(state='unknown', error='Task supervisor disappeared without exit evidence; never automatically rerun')
                atomic_json(folder / 'task.json', task)
            raise AgentError('TASK_STATE_UNKNOWN', task['error'])
        time.sleep(0.2)


def cancel(folder):
    folder = Path(folder)
    if not folder.is_dir():
        raise AgentError('TASK_NOT_FOUND', 'Task does not exist')
    with locked(folder):
        task = read_record(folder)
        if task['state'] not in TERMINAL:
            task['cancel_requested'] = True
            atomic_json(folder / 'task.json', task)
            (folder / 'cancel-requested').touch()
        return task


def acknowledge(folder, digest):
    with locked(folder):
        task = read_record(folder)
        if digest != task.get('manifest_digest'):
            raise AgentError('TASK_ACK', 'Result acknowledgement does not match the frozen manifest')
        if task.get('cleaned') or task['keep_remote']:
            return task
        if not task.get('acknowledged'):
            work = workspace(task)
            if manifest(work, log_only=bool(task.get('process_exit_code') is not None)) != task['files']:
                raise AgentError('TASK_FILE_CHANGED', 'Task results changed before cleanup; preserving them')
            # Persist before deleting: a lost connection cannot make a partial cleanup ambiguous.
            task['acknowledged'] = True
            atomic_json(folder / 'task.json', task)
        work = Path(task['remote_dir'])
        if work.exists() or work.is_symlink():
            if work.is_symlink() or not work.is_dir():
                raise AgentError('TASK_DIRECTORY_CHANGED', 'Acknowledged task directory was replaced')
            stat = work.stat()
            if [stat.st_dev, stat.st_ino] != task['workspace_identity']:
                raise AgentError('TASK_DIRECTORY_CHANGED', 'Acknowledged task directory identity changed')
            shutil.rmtree(work)
        task['cleaned'] = True
        atomic_json(folder / 'task.json', task)
        for name in ('identity.json', 'supervisor.json', 'exit.json', 'spec.json', 'cancel-requested'):
            (Path(folder) / name).unlink(missing_ok=True)
        return task


def read_line(reader):
    line = reader.readline(LINE_LIMIT + 1)
    if len(line) > LINE_LIMIT:
        raise AgentError('TASK_INPUT', 'Task protocol line is too large')
    if not line:
        return None
    try:
        value = json.loads(line)
    except ValueError as exc:
        raise AgentError('TASK_PROTOCOL', 'Task protocol requires JSON lines') from exc
    if not isinstance(value, dict):
        raise AgentError('TASK_PROTOCOL', 'Task protocol messages must be objects')
    return value


def serve(request, reader, writer, settings=None):
    settings = settings or configured_settings()
    if request.get('version') != 1 or request.get('action') not in {'run', 'wait', 'cancel'}:
        raise AgentError('TASK_PROTOCOL', 'Unsupported task request')
    folder = record_dir(settings, request.get('task_id'))
    expected = request.get('expected_digest')
    if request['action'] != 'run' and expected is not None and read_record(folder)['digest'] != expected:
        raise AgentError('TASK_CONFLICT', 'Task does not match the saved input identity')
    def send(value):
        writer.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n')
        writer.flush()
    if request['action'] == 'cancel':
        send({'type': 'cancelled', 'task': public(cancel(folder))})
        return
    task = submit(settings, request['task_id'], request.get('spec')) if request['action'] == 'run' else read_record(folder)
    send({'type': 'accepted', 'task': public(task)})
    if request.get('background'):
        return
    await_task(folder)
    # Serialize transfers/cleanup, never the execution or its completion monitoring.
    with locked(folder, 'transfer.lock'):
        task = read_record(folder)
        if task.get('acknowledged') and not task.get('cleaned'):
            task = acknowledge(folder, task['manifest_digest'])
        if task.get('cleaned'):
            send({'type': 'complete', 'task': public(task), 'files': task['files']})
            return
        work = workspace(task)
        send({'type': 'manifest', 'task': public(task), 'files': task['files'], 'manifest_digest': task['manifest_digest']})
        stream_files(work, task['files'], request.get('resume', {}), send)
        send({'type': 'end', 'manifest_digest': task['manifest_digest']})
        ack = read_line(reader)
        if ack is None:
            return  # A dropped result channel cannot authorize cleanup.
        if ack.get('type') != 'ack':
            raise AgentError('TASK_ACK', 'Expected a result acknowledgement')
        task = acknowledge(folder, ack.get('manifest_digest'))
        send({'type': 'complete', 'task': public(task), 'files': task['files']})


def main():
    try:
        request = read_line(sys.stdin)
        if request is None:
            return
        serve(request, sys.stdin, sys.stdout)
    except (BrokenPipeError, ConnectionResetError):
        return
    except Exception as exc:
        try:
            sys.stdout.write(json.dumps({'type': 'error', 'code': getattr(exc, 'code', 'TASK_ERROR'),
                                        'message': str(exc)}, ensure_ascii=False) + '\n')
            sys.stdout.flush()
        except BrokenPipeError:
            pass


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'supervise':
        supervise(sys.argv[2])
    else:
        main()
