"""Developer utilities for rebuilding and reinstalling the local desktop app."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

from . import platform_runtime


DEFAULT_MACOS_APP = Path.home() / 'Applications' / 'AI Experiment.app'
SCRATCH_ENTRIES = ('freeze', 'build-native', 'ai-experiment.spec')


def add_dev_parser(groups, leaf):
    group = groups.add_parser('dev', help='Developer utilities (local app rebuild and reinstall)')
    commands = group.add_subparsers(dest='action', required=True)
    command = leaf(commands, 'reinstall', 'Rebuild macOS AI Experiment.app, reinstall to ~/Applications, clean scratch, and restart')
    command.add_argument('--repo', help='Path to ai-exp-app source checkout (auto-detected if omitted)')
    command.add_argument('--target', help='Install destination .app path (default: ~/Applications/AI Experiment.app)')
    command.add_argument('--skip-web', action='store_true', help='Skip frontend npm run build')
    command.add_argument('--with-dmg', action='store_true', help='Also build CLI tarball and DMG release artifacts')
    command.add_argument('--keep-scratch', action='store_true', help='Keep temporary PyInstaller .local/ build files')
    command.add_argument('--no-restart', action='store_true', help='Install without launching AI Experiment.app afterwards')
    command.add_argument('--dry-run', action='store_true', help='Show planned build/install steps without executing')
    return group


def _is_repo_root(path):
    return (path / 'scripts' / 'build_macos.py').is_file() and (path / 'pyproject.toml').is_file()


def find_repo(explicit=None):
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        if not _is_repo_root(candidate):
            raise ValueError(f'Not an ai-exp-app checkout (missing scripts/build_macos.py): {candidate}')
        return candidate
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if _is_repo_root(candidate):
            return candidate
    if not getattr(sys, 'frozen', False):
        package_root = Path(__file__).resolve().parents[2]
        if _is_repo_root(package_root):
            return package_root
    raise ValueError('Could not locate ai-exp-app source checkout; run inside the repo or pass --repo PATH')


def resolve_build_python(repo):
    venv_python = repo / '.venv' / 'bin' / 'python'
    if venv_python.is_file():
        return venv_python
    if not getattr(sys, 'frozen', False) and sys.executable:
        return Path(sys.executable)
    raise ValueError(f'No Python environment found for building; expected {venv_python}')


def _build_env():
    env = dict(os.environ)
    parts = [p for p in env.get('PATH', '').split(os.pathsep) if p]
    for extra in ('/opt/homebrew/bin', '/usr/local/bin'):
        if extra not in parts and Path(extra).is_dir():
            parts.insert(0, extra)
    env['PATH'] = os.pathsep.join(parts)
    return env


def _clean_scratch(repo):
    local_dir = repo / '.local'
    removed = []
    for name in SCRATCH_ENTRIES:
        entry = local_dir / name
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
            removed.append(str(entry.relative_to(repo)))
        elif entry.exists() or entry.is_symlink():
            entry.unlink()
            removed.append(str(entry.relative_to(repo)))
    if local_dir.is_dir() and not any(local_dir.iterdir()):
        local_dir.rmdir()
    return removed


def _format_result(data):
    if data.get('dry_run'):
        lines = [
            f"Dry run (repo: {data['repo']})",
            f"  build:  {' '.join(data['build_command'])}",
            f"  target: {data['target']}",
            f"  clean:  {'no (--keep-scratch)' if not data['clean_scratch'] else '.local/ PyInstaller scratch'}",
            f"  launch: {'no (--no-restart)' if not data['restart'] else 'stop old app/service and open target'}",
        ]
        return '\n'.join(lines)
    parts = [f"Reinstalled: {data['target']}"]
    if data.get('restarted'):
        parts.append('restarted')
    if data.get('service_stopped'):
        parts.append('local service refreshed')
    if data.get('cleaned_scratch'):
        parts.append('cleaned ' + ', '.join(data['cleaned_scratch']))
    return ' | '.join(parts)


def dispatch_dev(args, config):
    if args.action != 'reinstall':
        raise ValueError(f'Unknown dev action: {args.action}')
    if sys.platform != 'darwin':
        raise ValueError('dev reinstall is currently supported on macOS only')
    repo = find_repo(args.repo)
    python_exe = resolve_build_python(repo)
    target = Path(args.target).expanduser().resolve() if args.target else (Path.home() / 'Applications' / 'AI Experiment.app')
    if target.suffix != '.app':
        raise ValueError(f'Target must be a .app bundle path: {target}')
    build_cmd = [str(python_exe), str(repo / 'scripts' / 'build_macos.py')]
    if args.skip_web:
        build_cmd.append('--skip-web')
    if not args.with_dmg:
        build_cmd.append('--skip-dmg')

    if args.dry_run:
        data = {
            'ok': True,
            'dry_run': True,
            'repo': str(repo),
            'target': str(target),
            'build_command': build_cmd,
            'skip_web': bool(args.skip_web),
            'with_dmg': bool(args.with_dmg),
            'clean_scratch': not args.keep_scratch,
            'restart': not args.no_restart,
        }
        return data if getattr(args, 'json', False) else _format_result(data)

    try:
        subprocess.run(build_cmd, cwd=repo, env=_build_env(), check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f'macOS app build failed with exit code {exc.returncode}') from exc

    built_app = repo / 'dist' / 'AI Experiment.app'
    if not built_app.is_dir():
        raise RuntimeError(f'Built app bundle not found: {built_app}')

    # Stop only the desktop wrapper and owned local workbench service; never touch run wait / task wait.
    subprocess.run(['pkill', '-x', 'AIExperiment'], check=False)
    service_stopped = False
    try:
        service_stopped = bool(platform_runtime.stop_service(config))
    except Exception:
        service_stopped = False

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()
    shutil.copytree(built_app, target, symlinks=True)

    cleaned = [] if args.keep_scratch else _clean_scratch(repo)

    restarted = False
    if not args.no_restart:
        try:
            subprocess.run(['open', str(target)], check=True)
            restarted = True
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f'Failed to launch {target} (exit code {exc.returncode})') from exc

    data = {
        'ok': True,
        'repo': str(repo),
        'built_app': str(built_app),
        'target': str(target),
        'skip_web': bool(args.skip_web),
        'with_dmg': bool(args.with_dmg),
        'service_stopped': service_stopped,
        'cleaned_scratch': cleaned,
        'restarted': restarted,
    }
    return data if getattr(args, 'json', False) else _format_result(data)
