import hashlib
import json
import zipfile

import pytest

from ai_exp_app.layers import (
    discover_layers,
    export_layers,
    init_env_template,
    merge_env_profiles,
    resolve_effective_env,
    save_machine_env,
    save_project_env,
    validate_layers,
)


def _make_sample_project(root):
    (root / 'code').mkdir(parents=True)
    (root / 'code' / 'layer.json').write_text(json.dumps({
        'schema_version': 1, 'layer': 'code', 'id': 'demo-code',
    }), encoding='utf-8')
    (root / 'code' / 'train.py').write_text('print("ok")\n', encoding='utf-8')

    (root / 'task').mkdir(parents=True)
    data_file = root / 'external_assets' / 'trace.json'
    data_file.parent.mkdir(parents=True)
    data_file.write_text('{"ok": true}\n', encoding='utf-8')
    data_sha = hashlib.sha256(data_file.read_bytes()).hexdigest()
    (root / 'task' / 'layer.json').write_text(json.dumps({
        'schema_version': 1,
        'layer': 'task',
        'id': 'demo-task',
        'requires': {'assets': {'data': {'trace-v2': {'sha256': data_sha}}}},
    }), encoding='utf-8')
    (root / 'task' / 'task.json').write_text(json.dumps({
        'benchmark': 'trace', 'asset_id': 'trace-v2',
    }), encoding='utf-8')

    (root / 'method').mkdir(parents=True)
    (root / 'method' / 'layer.json').write_text(json.dumps({
        'schema_version': 1, 'layer': 'method', 'id': 'demo-method',
    }), encoding='utf-8')
    (root / 'method' / 'model.json').write_text(json.dumps({'rank': 8}), encoding='utf-8')

    (root / '.env').mkdir(parents=True)
    (root / '.env' / 'local.json').write_text(json.dumps({
        'schema_version': 1,
        'profile': 'local',
        'assets': {'data': {'trace-v2': str(data_file)}, 'weights': {}},
        'runtime': {'output_root': str(root / 'runs')},
    }), encoding='utf-8')
    return data_file


def test_discover_validate_and_export_layers(tmp_path):
    project = tmp_path / 'proj'
    _make_sample_project(project)

    layers = discover_layers(project)
    assert set(layers) == {'code', 'task', 'method'}

    result = validate_layers(project, env_file=project / '.env' / 'local.json', verify_sha256=True)
    assert result['ok'] is True
    assert result['env_checked'] is True

    template = init_env_template(project)
    assert 'trace-v2' in template['assets']['data']

    out_zip = tmp_path / 'share-advisor.zip'
    exported = export_layers(project, ['code', 'task', 'method'], out_zip, include_env_template=True)
    assert exported['ok'] is True
    assert exported['layers'] == ['code', 'task', 'method']

    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert 'code/train.py' in names
        assert 'task/task.json' in names
        assert 'method/model.json' in names
        assert 'BUNDLE_MANIFEST.json' in names
        assert '.env.example.json' in names
        assert not any(name.startswith('.env/') for name in names)


def test_validate_catches_cross_layer_leakage_and_relative_paths(tmp_path):
    project = tmp_path / 'proj'
    _make_sample_project(project)
    # Inject a relative path leak into task.json
    (project / 'task' / 'task.json').write_text(json.dumps({
        'manifest_path': '../posttrain-v2-data/trace.manifest.json.gz',
    }), encoding='utf-8')
    # Inject forbidden cross-layer key into method/layer.json
    (project / 'method' / 'layer.json').write_text(json.dumps({
        'schema_version': 1, 'layer': 'method', 'id': 'demo-method', 'code_dir': '../code',
    }), encoding='utf-8')

    result = validate_layers(project)
    assert result['ok'] is False
    assert any('manifest_path' in err for err in result['errors'])
    assert any('code_dir' in err for err in result['errors'])


def test_two_level_machine_and_project_env_merge(tmp_path):
    save_machine_env(tmp_path, 'a100', {
        'assets': {
            'data': {'trace-v2': '/data/trace.gz'},
            'weights': {'llama3': '/models/llama3'},
        },
        'runtime': {'python': '/opt/py', 'output_root': '/runs'},
    })
    save_project_env(tmp_path, 'posttrain-v2', 'a100', {
        'runtime': {'output_root': '/runs/posttrain-v2'},
    })
    effective = resolve_effective_env(tmp_path, 'a100', 'posttrain-v2')
    assert effective['assets']['data']['trace-v2'] == '/data/trace.gz'
    assert effective['assets']['weights']['llama3'] == '/models/llama3'
    assert effective['runtime']['python'] == '/opt/py'
    assert effective['runtime']['output_root'] == '/runs/posttrain-v2'

    direct = merge_env_profiles({'assets': {'data': {'a': '/1'}}}, {'assets': {'data': {'b': '/2'}}})
    assert direct['assets']['data'] == {'a': '/1', 'b': '/2'}


def test_layers_api_and_env_endpoints(tmp_path):
    from fastapi.testclient import TestClient
    from ai_exp_app.app import create_app

    project = tmp_path / 'proj'
    _make_sample_project(project)
    app = create_app(tmp_path / 'appdata')
    headers = {'Origin': 'http://testserver'}
    with TestClient(app) as client:
        client.get('/')
        inspected = client.post('/api/layers/inspect', json={'path': str(project)}, headers=headers)
        assert inspected.status_code == 200
        payload = inspected.json()
        assert payload['ok'] is True
        assert set(payload['layers']) == {'code', 'task', 'method'}

        out_zip = tmp_path / 'api-share.zip'
        exported = client.post('/api/layers/export', json={
            'path': str(project),
            'layers': ['code', 'method'],
            'output': str(out_zip),
            'include_env_template': True,
        }, headers=headers)
        assert exported.status_code == 200
        assert out_zip.is_file()

        put_m = client.put('/api/env/a100', json={
            'assets': {'weights': {'llama3': '/srv/models/llama3'}},
            'runtime': {'output_root': '/srv/runs'},
        }, headers=headers)
        assert put_m.status_code == 200
        put_p = client.put('/api/env/a100/projects/ptv2', json={
            'runtime': {'output_root': '/srv/runs/ptv2'},
        }, headers=headers)
        assert put_p.status_code == 200
        eff = client.get('/api/env/a100?project=ptv2').json()
        assert eff['env']['assets']['weights']['llama3'] == '/srv/models/llama3'
        assert eff['env']['runtime']['output_root'] == '/srv/runs/ptv2'


def test_cli_layers_and_state_migration(tmp_path, monkeypatch, capsys):
    from ai_exp_app.cli import main as cli_main
    from ai_exp_app.config import Config, migrate_data_dir_to_layered

    project = tmp_path / 'proj'
    _make_sample_project(project)
    appdata = tmp_path / 'flat_app'
    appdata.mkdir()
    (appdata / 'app.sqlite3').write_text('db', encoding='utf-8')
    (appdata / 'config.local.json').write_text(json.dumps({'remote_runs_root': '/srv/runs'}), encoding='utf-8')
    (appdata / 'gpu_downloads').mkdir()
    (appdata / 'gpu_downloads' / 'x.txt').write_text('cache', encoding='utf-8')

    monkeypatch.setenv('AI_EXP_DATA_DIR', str(appdata))
    out_zip = tmp_path / 'cli-share.zip'
    assert cli_main(['layer', 'validate', str(project), '--json']) == 0
    assert cli_main(['layer', 'export', str(project), '--layers', 'code,task', '--output', str(out_zip), '--json']) == 0
    assert out_zip.is_file()

    migrated = migrate_data_dir_to_layered(appdata)
    assert migrated['migrated'] is True
    assert (appdata / 'state' / 'app.sqlite3').is_file()
    assert (appdata / 'cache' / 'gpu_downloads' / 'x.txt').is_file()
    assert (appdata / 'env').is_dir()

    loaded = Config.load(appdata)
    assert loaded.data_dir == (appdata / 'state').resolve()
    assert loaded.cache_root == (appdata / 'cache' / 'gpu_downloads').resolve()
    assert loaded.env_root == (appdata / 'env').resolve()


def test_remote_workbench_subdir_and_env_file_placeholder(tmp_path):
    from ai_exp_remote.projects import inspect_project, integration
    from ai_exp_remote.launcher import build_launch

    proj = tmp_path / 'layered_proj'
    (proj / 'workbench').mkdir(parents=True)
    (proj / 'workbench' / 'workbench.project.json').write_text(json.dumps({
        'version': 1,
        'command': ['{python}', 'code/train.py', '--env-file', '{env_file}', '--output', '{run_dir}'],
        'parameters': [{'name': 'steps', 'type': 'integer', 'default': 1, 'flag': '--steps'}],
    }), encoding='utf-8')

    info = inspect_project({'path': str(proj)})
    assert info['supported'] is True
    profile = integration(proj)
    assert '{env_file}' in profile['command']

    run_dir = tmp_path / 'run1'
    attempt_dir = tmp_path / 'attempt1'
    launch = build_launch(
        {'python': 'python3'},
        {
            'run_id': 'r1',
            'remote_path': str(run_dir),
            'attempt_dir': str(attempt_dir),
            'snapshot': {'path': str(proj)},
            'env_profile': {'schema_version': 1, 'assets': {'data': {'d1': '/data/d1'}}},
            'schema': {'integration': profile, 'fields': [{'key': 'steps', 'flags': ['--steps'], 'kind': 'integer'}]},
            'parameters': {'training': {'steps': 5}, 'runtime': {'gpu_count': 1}},
            'gpu_count': 1,
        },
        [0],
    )
    assert (attempt_dir / 'env.json').is_file()
    assert launch['env']['EXP_ENV_FILE'] == str(attempt_dir / 'env.json')
    assert str(attempt_dir / 'env.json') in launch['argv']
