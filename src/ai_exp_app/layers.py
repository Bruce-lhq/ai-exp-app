"""Layered experiment asset discovery, zero-leakage validation, 2-level env binding, and zip export."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import zipfile

SCHEMA_VERSION = 1
SHAREABLE_LAYERS = ('code', 'task', 'method', 'plan', 'workbench', 'assets', 'artifacts')
DEFAULT_AUDIT_LAYERS = ('code', 'task', 'method')
ALL_VALID_LAYER_KINDS = SHAREABLE_LAYERS

FORBIDDEN_LAYER_JSON_KEYS = {
    'other_layers', 'layers', 'mounts', 'code_dir', 'task_dir', 'method_dir',
    'plan_dir', 'workbench_dir', 'env_file', 'machine', 'ssh_alias',
}
FORBIDDEN_FILE_NAMES = {
    'config.local.json', 'app.sqlite3', 'app.sqlite3-wal', 'app.sqlite3-shm',
    'machines.json', 'desktop-token', 'service.json', '.env', 'secrets.env',
}
FORBIDDEN_SUFFIXES = ('.pem', '.key', '.p12', '.sqlite3')
EXCLUDED_DIR_NAMES = {
    '.env', '.git', '.pytest_cache', '__pycache__', '.mypy_cache', '.ruff_cache',
    '.venv', 'venv', 'node_modules',
}
EXCLUDED_FILE_NAMES = {'.DS_Store', 'Thumbs.db'}
PATH_LIKE_KEYS = {
    'manifest_path', 'data_path', 'weights_path', 'model_path', 'base_model_path',
    'output_dir', 'runs_root', 'cache_dir', 'data_root',
}
ABSOLUTE_PATH_RE = re.compile(r'^(/Users/|/home/|/root/|/mnt/|/srv/|/data/|/Volumes/|[A-Za-z]:\\)')


def _read_json(path: Path) -> dict:
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{path} must contain a JSON object')
    return data


def _write_json_atomic(path: Path, payload: dict, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if mode is not None and os.name != 'nt':
        tmp.chmod(mode)
    tmp.replace(path)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _dir_stats(root: Path) -> tuple[int, int]:
    file_count = 0
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]
        for name in filenames:
            if name in EXCLUDED_FILE_NAMES:
                continue
            p = Path(dirpath) / name
            if p.is_file():
                file_count += 1
                try:
                    total_bytes += p.stat().st_size
                except OSError:
                    pass
    return file_count, total_bytes


def discover_layers(root: Path, mounts: dict[str, Path] | None = None) -> dict[str, dict]:
    """Discover present layers under a workspace root or standalone single-layer directory."""
    resolved = Path(root).expanduser().resolve()
    found: dict[str, dict] = {}
    if not resolved.exists():
        return found

    # Case 1: root itself is a standalone single layer directory
    root_manifest = resolved / 'layer.json'
    if root_manifest.is_file():
        meta = _read_json(root_manifest)
        kind = str(meta.get('layer') or '').strip()
        if kind in ALL_VALID_LAYER_KINDS:
            files, size_bytes = _dir_stats(resolved)
            found[kind] = {
                'layer': kind,
                'path': str(resolved),
                'has_manifest': True,
                'manifest': meta,
                'files': files,
                'size_bytes': size_bytes,
                'standalone': True,
            }
            return found

    # Case 2: workspace containing standard layer subdirectories
    for kind in SHAREABLE_LAYERS:
        candidate = (mounts or {}).get(kind)
        layer_dir = Path(candidate).expanduser().resolve() if candidate else (resolved / kind)
        if not layer_dir.is_dir():
            continue
        manifest_path = layer_dir / 'layer.json'
        manifest = _read_json(manifest_path) if manifest_path.is_file() else None
        files, size_bytes = _dir_stats(layer_dir)
        found[kind] = {
            'layer': kind,
            'path': str(layer_dir),
            'has_manifest': manifest is not None,
            'manifest': manifest,
            'files': files,
            'size_bytes': size_bytes,
            'standalone': False,
        }
    return found


def collect_required_assets(layers: dict[str, dict]) -> dict[str, dict[str, dict]]:
    """Aggregate all logical asset requirements declared in layer.json files."""
    required: dict[str, dict[str, dict]] = {'data': {}, 'weights': {}}
    for info in layers.values():
        manifest = info.get('manifest')
        if not isinstance(manifest, dict):
            continue
        req = manifest.get('requires')
        if not isinstance(req, dict):
            continue
        assets = req.get('assets')
        if not isinstance(assets, dict):
            continue
        for category in ('data', 'weights'):
            entries = assets.get(category)
            if not isinstance(entries, dict):
                continue
            for asset_id, spec in entries.items():
                if not isinstance(asset_id, str) or not asset_id.strip():
                    continue
                spec_dict = dict(spec) if isinstance(spec, dict) else {}
                existing = required[category].get(asset_id, {})
                merged = {**existing, **spec_dict}
                required[category][asset_id] = merged
    return required


def init_env_template(root: Path, profile: str = 'local', mounts: dict[str, Path] | None = None) -> dict:
    """Build a sanitized .env/<profile>.json template from discovered layer requirements."""
    layers = discover_layers(root, mounts=mounts)
    required = collect_required_assets(layers)
    return {
        'schema_version': SCHEMA_VERSION,
        'profile': profile,
        'assets': {
            'data': {asset_id: f'<PATH_TO_DATA:{asset_id}>' for asset_id in sorted(required['data'])},
            'weights': {asset_id: f'<PATH_TO_WEIGHTS:{asset_id}>' for asset_id in sorted(required['weights'])},
        },
        'runtime': {
            'python': '<PATH_TO_PYTHON>',
            'output_root': '<PATH_TO_OUTPUT_ROOT>',
            'cache_root': '<PATH_TO_CACHE_ROOT>',
        },
    }


def merge_env_profiles(machine_env: dict | None, project_env: dict | None) -> dict:
    """Two-level deterministic merge: machine-wide shared bindings + optional project overrides."""
    base = machine_env if isinstance(machine_env, dict) else {}
    over = project_env if isinstance(project_env, dict) else {}
    merged: dict = {
        'schema_version': SCHEMA_VERSION,
        'profile': over.get('profile') or base.get('profile') or 'default',
        'assets': {'data': {}, 'weights': {}},
        'runtime': {},
        'environment': {},
    }
    for source in (base, over):
        assets = source.get('assets')
        if isinstance(assets, dict):
            for category in ('data', 'weights'):
                entries = assets.get(category)
                if isinstance(entries, dict):
                    for k, v in entries.items():
                        if isinstance(k, str) and isinstance(v, str) and v.strip():
                            merged['assets'][category][k] = v.strip()
        runtime = source.get('runtime')
        if isinstance(runtime, dict):
            for k, v in runtime.items():
                if isinstance(k, str) and v is not None and v != '':
                    merged['runtime'][k] = v
        env_vars = source.get('environment')
        if isinstance(env_vars, dict):
            for k, v in env_vars.items():
                if isinstance(k, str) and isinstance(v, str):
                    merged['environment'][k] = v
    if not merged['environment']:
        merged.pop('environment', None)
    return merged


def sanitize_env_profile(profile: dict) -> dict:
    """Strip secrets/credentials from an env profile so it can be shared as a cluster template."""
    cleaned = merge_env_profiles(profile, None)
    cleaned.pop('environment', None)
    return cleaned


def _scan_json_for_path_leaks(obj, prefix: str, errors: list[str], file_rel: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_path = f'{prefix}.{k}' if prefix else str(k)
            if isinstance(v, str):
                if k in PATH_LIKE_KEYS and (v.startswith('../') or '..\\' in v or ABSOLUTE_PATH_RE.match(v)):
                    errors.append(f'{file_rel}: {key_path} contains non-portable path {v!r}; use logical asset ID + .env/')
            else:
                _scan_json_for_path_leaks(v, key_path, errors, file_rel)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_json_for_path_leaks(item, f'{prefix}[{idx}]', errors, file_rel)


def validate_layers(
    root: Path,
    *,
    env_file: Path | None = None,
    verify_sha256: bool = False,
    mounts: dict[str, Path] | None = None,
) -> dict:
    """Validate layer manifests, zero cross-layer leakage, secret hygiene, and optional env bindings."""
    resolved = Path(root).expanduser().resolve()
    layers = discover_layers(resolved, mounts=mounts)
    errors: list[str] = []
    warnings: list[str] = []

    if not layers:
        errors.append(f'No layers found under {resolved}')
        return {'ok': False, 'root': str(resolved), 'layers': {}, 'errors': errors, 'warnings': warnings}

    for kind, info in layers.items():
        layer_dir = Path(info['path'])
        manifest = info.get('manifest')
        if manifest is None:
            warnings.append(f'{kind}: missing layer.json manifest')
        else:
            if manifest.get('schema_version') != SCHEMA_VERSION:
                errors.append(f'{kind}/layer.json: schema_version must be {SCHEMA_VERSION}')
            if manifest.get('layer') != kind:
                errors.append(f'{kind}/layer.json: layer field {manifest.get("layer")!r} does not match directory {kind!r}')
            if not isinstance(manifest.get('id'), str) or not manifest['id'].strip():
                errors.append(f'{kind}/layer.json: missing non-empty id')
            forbidden_keys = sorted(set(manifest.keys()) & FORBIDDEN_LAYER_JSON_KEYS)
            if forbidden_keys:
                errors.append(
                    f'{kind}/layer.json: cross-layer or machine fields forbidden: {", ".join(forbidden_keys)}'
                )
            _scan_json_for_path_leaks(manifest, '', errors, f'{kind}/layer.json')

        # Secret & path-leakage scan inside shareable non-blob layers
        for dirpath, dirnames, filenames in os.walk(layer_dir):
            if '.env' in dirnames:
                errors.append(f'{kind}: forbidden .env/ directory inside shareable layer at {Path(dirpath) / ".env"}')
                dirnames.remove('.env')
            dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]
            for name in filenames:
                if name in EXCLUDED_FILE_NAMES:
                    continue
                file_path = Path(dirpath) / name
                rel = str(file_path.relative_to(layer_dir))
                if name in FORBIDDEN_FILE_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
                    errors.append(f'{kind}/{rel}: forbidden personal/secret file inside shareable layer')
                if kind in ('task', 'method', 'plan') and name.endswith('.json') and name != 'layer.json':
                    try:
                        parsed = json.loads(file_path.read_text(encoding='utf-8'))
                    except (OSError, ValueError) as exc:
                        errors.append(f'{kind}/{rel}: invalid JSON ({exc})')
                        continue
                    _scan_json_for_path_leaks(parsed, '', errors, f'{kind}/{rel}')

    required_assets = collect_required_assets(layers)
    env_checked = False
    if env_file is not None:
        env_path = Path(env_file).expanduser().resolve()
        if not env_path.is_file():
            errors.append(f'env file not found: {env_path}')
        else:
            env_checked = True
            env_doc = _read_json(env_path)
            bound_assets = env_doc.get('assets') if isinstance(env_doc.get('assets'), dict) else {}
            for category in ('data', 'weights'):
                cat_map = bound_assets.get(category) if isinstance(bound_assets.get(category), dict) else {}
                for asset_id, spec in required_assets[category].items():
                    target = cat_map.get(asset_id)
                    if not isinstance(target, str) or not target.strip():
                        errors.append(f'env missing required {category} asset binding: {asset_id}')
                        continue
                    target_path = Path(target).expanduser()
                    if not target_path.exists():
                        errors.append(f'env {category} asset {asset_id} does not exist: {target}')
                        continue
                    expected_sha = spec.get('sha256')
                    if verify_sha256 and expected_sha and target_path.is_file():
                        actual_sha = _sha256_file(target_path)
                        if actual_sha != expected_sha:
                            errors.append(
                                f'env {category} asset {asset_id} sha256 mismatch: expected {expected_sha}, got {actual_sha}'
                            )

    return {
        'ok': not errors,
        'root': str(resolved),
        'layers': {k: {fk: fv for fk, fv in v.items() if fk != 'manifest'} for k, v in layers.items()},
        'required_assets': required_assets,
        'env_checked': env_checked,
        'errors': errors,
        'warnings': warnings,
    }


def export_layers(
    root: Path,
    selected: list[str] | tuple[str, ...],
    output_zip: Path,
    *,
    include_env_template: bool = True,
    mounts: dict[str, Path] | None = None,
    project_name: str | None = None,
) -> dict:
    """Package selected layers into a clean shareable .zip archive (excluding .env/ and caches)."""
    resolved = Path(root).expanduser().resolve()
    layers = discover_layers(resolved, mounts=mounts)
    chosen = [item.strip() for item in selected if isinstance(item, str) and item.strip()]
    if not chosen:
        raise ValueError('At least one layer must be selected for export')
    invalid = [item for item in chosen if item not in SHAREABLE_LAYERS]
    if invalid:
        raise ValueError('Unknown layer(s): ' + ', '.join(invalid))
    missing = [item for item in chosen if item not in layers]
    if missing:
        raise ValueError('Selected layer(s) not present in project: ' + ', '.join(missing))

    out_path = Path(output_zip).expanduser().resolve()
    if out_path.suffix.lower() != '.zip':
        out_path = out_path.with_suffix('.zip')
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix('.zip.tmp')

    selected_meta = {k: layers[k] for k in chosen}
    required_assets = collect_required_assets(selected_meta)
    exported_files = 0
    exported_bytes = 0

    try:
        with zipfile.ZipFile(tmp_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            for kind in chosen:
                layer_dir = Path(layers[kind]['path'])
                for dirpath, dirnames, filenames in os.walk(layer_dir):
                    dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
                    for name in sorted(filenames):
                        if name in EXCLUDED_FILE_NAMES or name in FORBIDDEN_FILE_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
                            continue
                        src = Path(dirpath) / name
                        if not src.is_file():
                            continue
                        rel = src.relative_to(layer_dir).as_posix()
                        arcname = f'{kind}/{rel}'
                        zf.write(src, arcname)
                        exported_files += 1
                        exported_bytes += src.stat().st_size

            bundle_manifest = {
                'schema_version': SCHEMA_VERSION,
                'project': project_name or resolved.name,
                'created_at': datetime.now(timezone.utc).isoformat(),
                'layers': chosen,
                'required_assets': required_assets,
            }
            zf.writestr('BUNDLE_MANIFEST.json', json.dumps(bundle_manifest, ensure_ascii=False, indent=2) + '\n')

            if include_env_template:
                template = init_env_template(resolved, profile='local', mounts=mounts)
                # Restrict template to assets actually required by the exported layers
                template['assets'] = {
                    'data': {k: f'<PATH_TO_DATA:{k}>' for k in sorted(required_assets['data'])},
                    'weights': {k: f'<PATH_TO_WEIGHTS:{k}>' for k in sorted(required_assets['weights'])},
                }
                zf.writestr('.env.example.json', json.dumps(template, ensure_ascii=False, indent=2) + '\n')
        tmp_path.replace(out_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    return {
        'ok': True,
        'output': str(out_path),
        'project': project_name or resolved.name,
        'layers': chosen,
        'files': exported_files,
        'uncompressed_bytes': exported_bytes,
        'zip_bytes': out_path.stat().st_size,
        'include_env_template': include_env_template,
    }


# ---------------------------------------------------------------------------
# App-level env binding store (machine-wide + optional project override)
# ---------------------------------------------------------------------------

def env_store_dir(root: Path) -> Path:
    return Path(root).expanduser().resolve() / 'env'


def machine_env_path(root: Path, machine: str) -> Path:
    safe = _safe_id(machine, 'machine')
    return env_store_dir(root) / f'{safe}.env.json'


def project_env_path(root: Path, project: str, machine: str) -> Path:
    safe_project = _safe_id(project, 'project')
    safe_machine = _safe_id(machine, 'machine')
    return env_store_dir(root) / 'projects' / safe_project / f'{safe_machine}.env.json'


def _safe_id(value: str, label: str) -> str:
    text = str(value or '').strip()
    if not text or not re.fullmatch(r'[A-Za-z0-9_.-]+', text) or text in {'.', '..'}:
        raise ValueError(f'Invalid {label} identifier: {value!r}')
    return text


def load_machine_env(root: Path, machine: str) -> dict:
    path = machine_env_path(root, machine)
    if not path.is_file():
        return merge_env_profiles({'profile': machine}, None)
    return merge_env_profiles(_read_json(path), None)


def save_machine_env(root: Path, machine: str, payload: dict) -> dict:
    normalized = merge_env_profiles({**payload, 'profile': payload.get('profile') or machine}, None)
    _write_json_atomic(machine_env_path(root, machine), normalized, mode=0o600)
    return normalized


def load_project_env(root: Path, project: str, machine: str) -> dict | None:
    path = project_env_path(root, project, machine)
    if not path.is_file():
        return None
    return _read_json(path)


def save_project_env(root: Path, project: str, machine: str, payload: dict) -> dict:
    normalized = merge_env_profiles(payload, None)
    _write_json_atomic(project_env_path(root, project, machine), normalized, mode=0o600)
    return normalized


def resolve_effective_env(root: Path, machine: str, project: str | None = None) -> dict:
    machine_doc = load_machine_env(root, machine)
    project_doc = load_project_env(root, project, machine) if project else None
    return merge_env_profiles(machine_doc, project_doc)
