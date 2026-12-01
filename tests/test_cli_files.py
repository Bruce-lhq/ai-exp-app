"""Named file commands use managed tasks for scans and local metadata for queries."""
import hashlib
import json
from pathlib import Path

import pytest

from ai_exp_app import cli, cli_tasks
from ai_exp_app.config import Config
from ai_exp_app.file_scan import scan
from ai_exp_app.transport.task_results import Results, digest


@pytest.fixture
def files_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path / 'workspace'))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.json'))
    monkeypatch.setattr(cli, 'client_for', lambda *_: pytest.fail('File command started the polling service'))
    cloud = tmp_path / 'cloud'
    cloud.mkdir()
    (cloud / 'model.pt').write_bytes(b'model')
    (cloud / 'train.log').write_text('training')
    calls, submitted = [], {}

    def execute(args, config):
        calls.append(args.action)
        task_id = args.task_id
        receipt = config.data_dir / 'tasks' / task_id / 'receipt.json'
        if args.action == 'run':
            assert not args.keep_remote and args.remote_dir is None
            assert Path(args.script).name == 'file_scan.py'
            submitted[task_id] = json.loads(Path(args.input[0]).read_text())
            record = dict(version=1, task_id=task_id, state='running', connection=config.local_settings,
                          output=str(receipt.parent / 'results'), results_verified=False)
        else:
            record = cli_tasks.read_receipt(receipt)
        if not getattr(args, 'background', False):
            output = Path(record['output'])
            scan(submitted[task_id], output / 'outputs', task_id)
            (output / 'task.log').write_text('scan complete')
            files = [{'name': str(path.relative_to(output)), 'size': path.stat().st_size,
                      'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
                     for path in sorted(output.rglob('*')) if path.is_file()]
            with_results = Results(output, task_id)
            try:
                with_results.manifest({'files': files, 'manifest_digest': digest(files)})
                with_results.verify(digest(files))
            finally:
                with_results.close()
            record.update(state='succeeded', exit_code=0, cleaned=True, results_verified=True,
                          verified_output=str(output), files=files, manifest_digest=digest(files))
        cli_tasks.save_receipt(receipt, record)
        return cli_tasks.TaskResult(cli_tasks.public_receipt(record))

    monkeypatch.setattr(cli_tasks, 'dispatch_tasks', execute)

    def invoke(*args):
        code = cli.main(['files', *map(str, args)])
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else None, captured.err

    return invoke, calls, cloud, submitted


def test_index_then_widen_filters_without_cloud_or_service(files_cli):
    invoke, calls, cloud, _ = files_cli
    code, indexed, _ = invoke('index', '--root', cloud, '--json')
    assert code == 0 and indexed['coverage_complete']
    first = invoke('find', '--name', '*.pt', '--limit', 1, '--json')[1]
    assert first['items'][0]['path'] == str(cloud / 'model.pt')
    second = invoke('find', '--type', 'file', '--min-size', 6)[1]
    assert [row['path'] for row in second['items']] == [str(cloud / 'train.log')]
    all_files = invoke('find', '--type', 'file')[1]
    assert all_files['total'] == 2 and calls == ['run']


def test_background_wait_imports_and_repeated_wait_is_local(files_cli):
    invoke, calls, cloud, _ = files_cli
    code, pending, _ = invoke('index', '--root', cloud, '--background')
    assert code == 0 and pending['task_id'] and not pending.get('indexed')
    assert invoke('find')[0] == 2
    code, indexed, _ = invoke('wait', pending['task_id'])
    assert code == 0 and indexed['snapshot_id'] == pending['task_id']
    assert invoke('wait', pending['task_id'])[0] == 0
    assert invoke('find', '--index', pending['task_id'])[1]['total'] == 3
    assert calls == ['run', 'wait']


def test_interrupted_scan_retains_id_and_resumes_original_index(files_cli, monkeypatch):
    invoke, calls, cloud, _ = files_cli
    original = cli_tasks.dispatch_tasks

    def interrupt(args, config):
        args.background = True
        receipt = original(args, config)
        return cli_tasks.TaskResult({**receipt, 'last_event': 'interrupted'}, 130)

    monkeypatch.setattr(cli_tasks, 'dispatch_tasks', interrupt)
    code, pending, _ = invoke('index', '--root', cloud)
    assert code == 130 and not pending['indexed']
    assert invoke('find')[0] == 2
    monkeypatch.setattr(cli_tasks, 'dispatch_tasks', original)
    code, installed, _ = invoke('wait', pending['task_id'])
    assert code == 0 and installed['snapshot_id'] == pending['task_id']
    assert calls == ['run', 'wait']


def test_unverified_result_cannot_be_imported(files_cli, monkeypatch):
    invoke, _, cloud, _ = files_cli
    original = cli_tasks.dispatch_tasks

    def unverified(args, config):
        receipt = original(args, config)
        return cli_tasks.TaskResult({**receipt, 'results_verified': False})

    monkeypatch.setattr(cli_tasks, 'dispatch_tasks', unverified)
    code, pending, _ = invoke('index', '--root', cloud)
    assert code == 3 and not pending['indexed']
    assert invoke('find')[0] == 2


def test_explicit_refresh_adds_new_files_and_scope_requires_coverage(files_cli):
    invoke, calls, cloud, _ = files_cli
    invoke('index', '--root', cloud)
    (cloud / 'new.pt').write_bytes(b'new')
    assert invoke('find', '--name', 'new.pt')[1]['total'] == 0
    assert invoke('find', '--root', cloud, '--name', 'new.pt', '--refresh')[1]['total'] == 1
    assert invoke('find', '--root', cloud.parent)[0] == 2
    assert calls == ['run', 'run']


def test_scan_defaults_and_include_all_refresh_are_visible_to_offline_search(files_cli):
    invoke, calls, cloud, submitted = files_cli
    library = cloud / '.venv' / 'checkpoint.py'
    library.parent.mkdir()
    library.write_text('library')
    code, indexed, _ = invoke('index', '--root', cloud)
    assert code == 0 and indexed['internal_excludes'] == [str(library.parent)]
    assert not submitted[indexed['task_id']]['include_all']
    assert invoke('find', '--name', '*checkpoint*')[1]['total'] == 0
    assert invoke('find', '--root', library.parent)[0] == 2
    code, found, _ = invoke('find', '--root', cloud, '--refresh', '--include-all', '--name', '*checkpoint*')
    assert code == 0 and found['items'][0]['path'] == str(library)
    assert found['items'][0]['modified_iso'].endswith('Z')
    assert found['internal_excludes'] == [] and calls == ['run', 'run']
    # The new index can be queried offline, without repeating an inclusion flag.
    assert invoke('find', '--root', library.parent)[1]['total'] == 2
    assert calls == ['run', 'run']


@pytest.mark.parametrize('arguments', [
    ('index', '--root', 'relative'),
    ('find', '--min-size', '-1'),
    ('find', '--min-size', '9', '--max-size', '1'),
    ('find', '--modified-after', 'yesterday'),
    ('find', '--modified-after', '2026-11-07T00:00:00'),
    ('find', '--modified-after', '2026-11-08', '--modified-before', '2026-11-07'),
    ('find', '--limit', '0'),
    ('find', '--refresh'),
    ('find', '--root', '/cloud', '--refresh', '--index', 'old'),
    ('find', '--include-all'),
])
def test_invalid_options_never_launch_scan(files_cli, arguments):
    invoke, calls, _, _ = files_cli
    try:
        code, _, _ = invoke(*arguments)
    except SystemExit as exc:
        code = exc.code
    assert code == 2 and calls == []


def test_find_requires_index_and_old_host_index_is_not_reused(files_cli):
    invoke, calls, cloud, _ = files_cli
    assert invoke('find')[0] == 2
    old = invoke('index', '--root', cloud)[1]
    Config.load().save_local_settings({'ssh_alias': 'other'})
    assert invoke('find')[0] == 2
    assert invoke('find', '--index', old['snapshot_id'])[0] == 2
    assert calls == ['run']


def test_partial_scan_reports_missing_root_without_claiming_empty_complete(files_cli):
    invoke, calls, cloud, _ = files_cli
    code, indexed, _ = invoke('index', '--root', cloud / 'missing')
    assert code == 3 and not indexed['coverage_complete']
    code, found, _ = invoke('find')
    assert code == 3 and found['total'] == 0 and not found['coverage_complete']
    assert found['errors'] and calls == ['run']
