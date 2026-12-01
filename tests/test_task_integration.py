"""Exercise the packaged Linux task agent through actual CLI subprocesses.

All cloud paths are temporary local-mode directories. No network or GPU is used.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

import ai_exp_app
import ai_exp_remote
from ai_exp_app.config import Config
from ai_exp_app.db import Store
from ai_exp_app.remote_install import build_agent


pytestmark = pytest.mark.skipif(not sys.platform.startswith('linux'),
                                reason='Packaged remote supervisor requires Linux process identity')


class TaskWorkspace:
    def __init__(self, root):
        self.root = root
        self.cloud = root / 'cloud'
        self.cloud.mkdir()
        self.data = root / 'workspace'
        self.data.mkdir()
        self.agent = build_agent(self.cloud / 'agent.pyz')
        self.config = Config(self.data, self.data / 'cache', config_file=root / 'config.json')
        self.config.save_local_settings({
            'connection_mode': 'local', 'ssh_alias': 'isolated-test',
            'remote_agent': str(self.agent), 'remote_python': sys.executable,
            'remote_root': str(self.cloud), 'remote_state_dir': str(self.cloud / 'state'),
            'remote_tasks_root': str(self.cloud / 'tasks'),
        })
        # An enclosing real-cloud test task must not leak its own agent or paths here.
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('AI_EXP_')}
        self.env.update(
            AI_EXP_DATA_DIR=str(self.data), AI_EXP_CONFIG_FILE=str(self.config.config_file),
            AI_EXP_CACHE_ROOT=str(self.data / 'cache'),
            PYTHONPATH=os.pathsep.join(str(Path(module.__file__).resolve().parent.parent)
                                      for module in (ai_exp_app, ai_exp_remote)),
        )

    def script(self, name, content):
        path = self.root / name
        path.write_text(textwrap.dedent(content), encoding='utf-8')
        return path

    def invoke(self, *arguments, expected=0):
        database = self.data / 'app.sqlite3'
        before = database.read_bytes() if database.exists() else None
        completed = subprocess.run([sys.executable, '-m', 'ai_exp_app.cli', 'task', *map(str, arguments)],
                                   cwd=self.root, env=self.env, capture_output=True, text=True, timeout=45)
        assert completed.returncode == expected, (completed.stdout, completed.stderr)
        after = database.read_bytes() if database.exists() else None
        assert after == before, 'task created or changed the workspace database'
        assert not any((self.data / name).exists() for name in ('service.json', 'service.lock')), \
            'task started the polling workbench service'
        return json.loads(completed.stdout) if completed.stdout.strip() else None

    def receipt(self, task_id):
        return json.loads((self.data / 'tasks' / task_id / 'receipt.json').read_text())

    def remote_receipt(self, task_id):
        return json.loads((self.cloud / 'state/tasks' / task_id / 'task.json').read_text())


@pytest.fixture
def tasks(tmp_path):
    return TaskWorkspace(tmp_path)


def test_foreground_upload_input_args_result_and_cleanup(tasks):
    script = tasks.script('process.py', '''
        import json, os, sys
        from pathlib import Path
        value = json.loads(Path('input.json').read_text())
        result = {'value': value['value'] + int(sys.argv[1]), 'literal': sys.argv[2]}
        (Path(os.environ['AI_EXP_TASK_OUTPUT']) / 'result.json').write_text(json.dumps(result))
        print('foreground complete')
    ''')
    attached = tasks.root / 'input.json'
    attached.write_text('{"value": 4}')
    output = tasks.root / 'received'
    result = tasks.invoke('run', script, '--task-id', 'foreground', '--input', attached,
                          '--output', output, '--', '3', '$(literal argument)')
    assert result['state'] == 'succeeded' and result['exit_code'] == 0
    assert result['connection_attempts'] == 1 and result['results_verified']
    assert json.loads((output / 'outputs/result.json').read_text()) == {
        'value': 7, 'literal': '$(literal argument)'}
    assert 'foreground complete' in (output / 'task.log').read_text()
    assert result['cleaned'] and not Path(result['remote_dir']).exists()
    assert tasks.remote_receipt('foreground')['acknowledged']
    assert tasks.invoke('wait', 'foreground')['cleaned']
    # A cleaned cloud receipt alone cannot stand in for missing local results.
    tasks.invoke('wait', 'foreground', '--output', tasks.root / 'missing-copy', expected=3)
    restored = tasks.invoke('wait', 'foreground')
    assert Path(restored['output']) == output
    assert restored['results_verified']


def test_put_is_ready_for_program_survives_cleanup_and_retry_preserves_changes(tasks):
    source = tasks.script('deploy.py', 'value = 42\n')
    source.chmod(0o751)
    target = tasks.cloud / 'project with spaces' / 'nested' / 'module:version.py'
    script = tasks.script('use_deployed.py', '''
        import os, sys
        from pathlib import Path
        target = Path(sys.argv[1])
        assert target.read_text() == 'value = 42\\n'
        target.write_text('changed by program')
        with target.with_name('launches.txt').open('a') as stream:
            stream.write('ran\\n')
        (Path(os.environ['AI_EXP_TASK_OUTPUT']) / 'result.txt').write_text('deployment ready')
    ''')
    arguments = ('run', script, '--task-id', 'put-once', '--put', str(source) + ':' + str(target), '--', target)
    result = tasks.invoke(*arguments)
    assert result['state'] == 'succeeded' and result['results_verified'] and result['cleaned']
    assert result['connection_attempts'] == 1
    assert not Path(result['remote_dir']).exists()
    assert result['put'][0]['path'] == str(target) and result['put'][0]['status'] == 'done'
    assert target.read_text() == 'changed by program' and target.stat().st_mode & 0o777 == 0o751
    assert (Path(result['output']) / 'outputs/result.txt').read_text() == 'deployment ready'
    retried = tasks.invoke(*arguments)
    assert retried['digest'] == result['digest'] and retried['cleaned'] and retried['results_verified']
    assert target.read_text() == 'changed by program'
    assert target.with_name('launches.txt').read_text() == 'ran\n'


def test_registered_project_venv_symlink_and_explicit_interpreter_override(tasks):
    project = tasks.cloud / 'registered project'
    python = project / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    Store(tasks.data / 'app.sqlite3').put('projects', 'project-id', {
        'id': 'project-id', 'name': 'Registered project', 'ssh_alias': 'isolated-project',
        'remote_path': str(project), 'config': {},
    })
    script = tasks.script('interpreter.py', '''
        import os, sys
        from pathlib import Path
        (Path(os.environ['AI_EXP_TASK_OUTPUT']) / 'interpreter.txt').write_text(sys.executable)
    ''')
    inferred = tasks.invoke('run', script, '--task-id', 'project-venv', '--project', 'Registered project')
    assert inferred['state'] == 'succeeded' and inferred['interpreter_source'] == 'project_venv'
    assert inferred['interpreter'] == str(python)
    assert inferred['project']['id'] == 'project-id'
    assert tasks.receipt('project-venv')['connection']['ssh_alias'] == 'isolated-project'
    assert (Path(inferred['output']) / 'outputs/interpreter.txt').read_text() == str(python)
    overridden = tasks.invoke('run', script, '--task-id', 'project-override', '--project', 'project-id',
                              '--interpreter', sys.executable)
    assert overridden['state'] == 'succeeded' and overridden['interpreter_source'] == 'explicit'
    assert overridden['interpreter'] == sys.executable
    assert (Path(overridden['output']) / 'outputs/interpreter.txt').read_text() == sys.executable


def test_nonzero_program_still_returns_diagnostics_and_cleans(tasks):
    script = tasks.script('failure.sh', '''
        printf 'failure diagnostic\n'
        printf 'partial result' > "$AI_EXP_TASK_OUTPUT/partial.txt"
        exit 7
    ''')
    result = tasks.invoke('run', script, '--task-id', 'failure', expected=6)
    output = Path(result['output'])
    assert result['state'] == 'failed' and result['exit_code'] == 7
    assert result['results_verified'] and result['cleaned']
    assert 'failure diagnostic' in (output / 'task.log').read_text()
    assert (output / 'outputs/partial.txt').read_text() == 'partial result'
    assert not Path(result['remote_dir']).exists()


def test_background_returns_before_completion_then_wait_receives_same_task(tasks):
    gate = tasks.root / 'release-background'
    script = tasks.script('background.py', '''
        import os, sys, time
        from pathlib import Path
        deadline = time.monotonic() + 20
        while not Path(sys.argv[1]).exists():
            if time.monotonic() > deadline:
                raise SystemExit('test release did not arrive')
            time.sleep(.05)
        (Path(os.environ['AI_EXP_TASK_OUTPUT']) / 'result.txt').write_text('background completed')
    ''')
    submitted = tasks.invoke('run', script, '--task-id', 'background', '--background', '--', gate)
    assert submitted['state'] in {'starting', 'running'}
    assert not submitted.get('results_verified')
    assert Path(submitted['remote_dir']).is_dir()
    assert tasks.remote_receipt('background')['state'] in {'starting', 'running'}
    gate.write_text('release')
    received = tasks.invoke('wait', 'background')
    assert received['task_id'] == submitted['task_id']
    assert received['digest'] == submitted['digest']
    assert received['connection_attempts'] == 1 and received['cleaned']
    assert (Path(received['output']) / 'outputs/result.txt').read_text() == 'background completed'


def test_keep_remote_requires_explicit_flag_and_preserves_program(tasks):
    script = tasks.script('kept.py', '''
        import os
        from pathlib import Path
        (Path(os.environ['AI_EXP_TASK_OUTPUT']) / 'kept.txt').write_text('keep me')
    ''')
    remote = tasks.cloud / 'new-parent' / 'nested' / 'saved-program'
    tasks.invoke('run', script, '--remote-dir', remote, expected=2)
    assert not (tasks.cloud / 'new-parent').exists()
    result = tasks.invoke('run', script, '--task-id', 'kept', '--keep-remote', '--remote-dir', remote)
    assert result['keep_remote'] and not result['cleaned']
    assert (remote / script.name).read_text() == script.read_text()
    assert (remote / 'outputs/kept.txt').read_text() == 'keep me'
    assert (Path(result['output']) / 'outputs/kept.txt').read_text() == 'keep me'
    tasks.invoke('run', script, '--task-id', 'different', '--keep-remote', '--remote-dir', remote, expected=3)
    assert (remote / 'outputs/kept.txt').read_text() == 'keep me'


@pytest.mark.parametrize('drop_event', ['accepted', 'data'])
def test_lost_task_session_recovers_without_reexecution(tasks, drop_event):
    dropped = tasks.root / 'dropped-once'
    connections = tasks.root / 'connections.txt'
    # This wrapper interrupts only the isolated task channel. The detached
    # supervisor keeps running, exactly as it does when an SSH session disappears.
    wrapper = tasks.script('drop-channel', f'''\
        #!{sys.executable}
        import json, os, subprocess, sys
        from pathlib import Path
        marker = Path({str(dropped)!r})
        with Path({str(connections)!r}).open('a') as log:
            log.write('session\\n')
        if marker.exists():
            os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])
        process = subprocess.Popen([{sys.executable!r}, *sys.argv[1:]],
                                   stdin=sys.stdin, stdout=subprocess.PIPE, stderr=sys.stderr)
        for line in process.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if json.loads(line).get('type') == {drop_event!r}:
                marker.write_text('dropped')
                process.terminate()
                process.wait(timeout=5)
                raise SystemExit(77)
        raise SystemExit(process.wait())
    ''')
    wrapper.chmod(0o700)
    tasks.config.save_local_settings({'remote_python': str(wrapper)})
    script = tasks.script('once.py', '''
        import os
        from pathlib import Path
        output = Path(os.environ['AI_EXP_TASK_OUTPUT'])
        with (output / 'counter.txt').open('a') as stream:
            stream.write('executed\\n')
        (output / 'payload.bin').write_bytes(bytes(range(256)) * 10000)
    ''')
    result = tasks.invoke('run', script, '--task-id', 'disconnect-' + drop_event,
                          '--interpreter', sys.executable, '--reconnect-timeout', '20')
    output = Path(result['output'])
    assert result['connection_attempts'] == 2
    assert connections.read_text().splitlines() == ['session', 'session']
    assert (output / 'outputs/counter.txt').read_text().splitlines() == ['executed']
    assert hashlib.sha256((output / 'outputs/payload.bin').read_bytes()).digest() == hashlib.sha256(
        bytes(range(256)) * 10000).digest()
    assert result['results_verified'] and result['cleaned']
    assert not Path(result['remote_dir']).exists()
