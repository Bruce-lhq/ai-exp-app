import json
from pathlib import Path
import sys

from ai_exp_app import cli, cli_dev


def _make_fake_repo(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'scripts').mkdir(parents=True)
    (repo / 'scripts' / 'build_macos.py').write_text('# stub\n', encoding='utf-8')
    (repo / 'pyproject.toml').write_text('[project]\nname = "ai-exp-app"\n', encoding='utf-8')
    (repo / '.venv' / 'bin').mkdir(parents=True)
    (repo / '.venv' / 'bin' / 'python').write_text('#!/bin/sh\n', encoding='utf-8')
    return repo


def test_dev_reinstall_dry_run_json(tmp_path, monkeypatch, capsys):
    repo = _make_fake_repo(tmp_path)
    target = tmp_path / 'Apps' / 'AI Experiment.app'
    monkeypatch.setattr(cli_dev.sys, 'platform', 'darwin')
    code = cli.main(['dev', 'reinstall', '--repo', str(repo), '--target', str(target), '--skip-web', '--dry-run', '--json'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['ok'] is True
    assert payload['dry_run'] is True
    assert payload['repo'] == str(repo.resolve())
    assert payload['target'] == str(target.resolve())
    assert payload['build_command'] == [
        str(repo.resolve() / '.venv' / 'bin' / 'python'),
        str(repo.resolve() / 'scripts' / 'build_macos.py'),
        '--skip-web',
        '--skip-dmg',
    ]
    assert payload['clean_scratch'] is True
    assert payload['restart'] is True


def test_dev_reinstall_builds_replaces_cleans_and_restarts(tmp_path, monkeypatch, capsys):
    repo = _make_fake_repo(tmp_path)
    target = tmp_path / 'Apps' / 'AI Experiment.app'
    (target / 'Contents').mkdir(parents=True)
    (target / 'Contents' / 'old.txt').write_text('stale', encoding='utf-8')

    calls = []

    def fake_run(cmd, cwd=None, check=False, **_kwargs):
        calls.append((cmd, cwd, check))
        if len(cmd) >= 2 and str(cmd[1]).endswith('build_macos.py'):
            built = repo / 'dist' / 'AI Experiment.app' / 'Contents'
            built.mkdir(parents=True, exist_ok=True)
            (built / 'new.txt').write_text('fresh', encoding='utf-8')
            (repo / '.local' / 'freeze').mkdir(parents=True, exist_ok=True)
            (repo / '.local' / 'build-native').mkdir(parents=True, exist_ok=True)
            (repo / '.local' / 'ai-experiment.spec').write_text('spec', encoding='utf-8')

    monkeypatch.setattr(cli_dev.sys, 'platform', 'darwin')
    monkeypatch.setattr(cli_dev.subprocess, 'run', fake_run)
    monkeypatch.setattr(cli_dev.platform_runtime, 'stop_service', lambda cfg: True)

    code = cli.main(['dev', 'reinstall', '--repo', str(repo), '--target', str(target), '--json'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['ok'] is True
    assert payload['service_stopped'] is True
    assert payload['restarted'] is True
    assert set(payload['cleaned_scratch']) == {'.local/freeze', '.local/build-native', '.local/ai-experiment.spec'}
    assert not (repo / '.local').exists()
    assert (target / 'Contents' / 'new.txt').read_text(encoding='utf-8') == 'fresh'
    assert not (target / 'Contents' / 'old.txt').exists()
    assert calls[0][0][-1] == '--skip-dmg'
    assert calls[1][0] == ['pkill', '-x', 'AIExperiment']
    assert calls[2][0] == ['open', str(target.resolve())]


def test_dev_reinstall_no_restart_and_with_dmg(tmp_path, monkeypatch, capsys):
    repo = _make_fake_repo(tmp_path)
    target = tmp_path / 'Apps' / 'AI Experiment.app'
    calls = []

    def fake_run(cmd, cwd=None, check=False, **_kwargs):
        calls.append(cmd)
        if len(cmd) >= 2 and str(cmd[1]).endswith('build_macos.py'):
            (repo / 'dist' / 'AI Experiment.app').mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(cli_dev.sys, 'platform', 'darwin')
    monkeypatch.setattr(cli_dev.subprocess, 'run', fake_run)
    monkeypatch.setattr(cli_dev.platform_runtime, 'stop_service', lambda cfg: False)

    code = cli.main(['dev', 'reinstall', '--repo', str(repo), '--target', str(target), '--with-dmg', '--no-restart', '--json'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['restarted'] is False
    assert payload['with_dmg'] is True
    assert '--skip-dmg' not in calls[0]
    assert all(cmd[0] != 'open' for cmd in calls)


def test_dev_reinstall_rejects_non_macos(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli_dev.sys, 'platform', 'linux')
    code = cli.main(['dev', 'reinstall', '--repo', str(tmp_path)])
    assert code == 2
    assert 'macOS only' in capsys.readouterr().err
