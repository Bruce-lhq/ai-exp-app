"""Local API endpoints for layered experiment inspection, zip sharing, and 2-level env bindings."""
from __future__ import annotations

from pathlib import Path
from fastapi import APIRouter, HTTPException

from .config import Config
from .layers import (
    DEFAULT_AUDIT_LAYERS,
    SHAREABLE_LAYERS,
    discover_layers,
    export_layers,
    init_env_template,
    load_machine_env,
    load_project_env,
    resolve_effective_env,
    sanitize_env_profile,
    save_machine_env,
    save_project_env,
    validate_layers,
)


def _env_base(config: Config) -> Path:
    return config.data_dir.parent if config.data_dir.name == 'state' else config.data_dir


def create_router(store, config: Config) -> APIRouter:
    router = APIRouter()

    @router.get('/api/layers/workspaces')
    def list_workspaces():
        saved = store.get('system', 'layer_workspaces') or {'items': []}
        items = list(saved.get('items') or [])
        seen = {item.get('path') for item in items if isinstance(item, dict)}
        # Include any registered local project paths that exist on this machine
        for project in store.list('projects'):
            path_str = str(project.get('local_path') or project.get('path') or '').strip()
            if path_str and path_str not in seen:
                candidate = Path(path_str).expanduser()
                if candidate.is_dir():
                    items.append({
                        'name': project.get('name') or candidate.name,
                        'path': str(candidate.resolve()),
                        'source': 'project',
                    })
                    seen.add(path_str)
        return {
            'workspaces': items,
            'default_export_dir': str((Path.home() / 'Downloads').resolve()),
            'shareable_layers': list(SHAREABLE_LAYERS),
            'default_audit_layers': list(DEFAULT_AUDIT_LAYERS),
        }

    @router.post('/api/layers/inspect')
    def inspect_workspace(body: dict):
        raw_path = str(body.get('path') or '').strip()
        if not raw_path:
            raise HTTPException(422, 'path is required')
        root = Path(raw_path).expanduser().resolve()
        if not root.is_dir():
            raise HTTPException(404, f'目录不存在：{root}')
        env_raw = str(body.get('env_file') or '').strip()
        env_file = Path(env_raw).expanduser().resolve() if env_raw else None
        result = validate_layers(root, env_file=env_file, verify_sha256=bool(body.get('verify_sha256')))
        # Remember valid workspace for quick selection next time
        if result.get('layers'):
            saved = store.get('system', 'layer_workspaces') or {'items': []}
            existing = [item for item in (saved.get('items') or []) if isinstance(item, dict) and item.get('path') != str(root)]
            existing.insert(0, {'name': root.name, 'path': str(root), 'source': 'recent'})
            store.put('system', 'layer_workspaces', {'items': existing[:20]})
        return {
            **result,
            'project_name': root.name,
            'default_output': str((Path.home() / 'Downloads' / f'{root.name}-share.zip').resolve()),
            'env_template': init_env_template(root),
        }

    @router.post('/api/layers/export')
    def export_workspace(body: dict):
        raw_path = str(body.get('path') or '').strip()
        raw_output = str(body.get('output') or '').strip()
        layers = body.get('layers') or []
        if not raw_path:
            raise HTTPException(422, 'path is required')
        if not raw_output:
            raise HTTPException(422, 'output zip path is required')
        if not isinstance(layers, list) or not layers:
            raise HTTPException(422, '至少选择一个要分享的分层')
        root = Path(raw_path).expanduser().resolve()
        if not root.is_dir():
            raise HTTPException(404, f'目录不存在：{root}')
        try:
            return export_layers(
                root,
                layers,
                Path(raw_output),
                include_env_template=bool(body.get('include_env_template', True)),
                project_name=str(body.get('project_name') or root.name).strip() or root.name,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f'导出失败：{exc}') from exc

    @router.get('/api/env/{machine}')
    def get_machine_env(machine: str, project: str | None = None, sanitized: bool = False):
        base = _env_base(config)
        try:
            doc = resolve_effective_env(base, machine, project) if project else load_machine_env(base, machine)
            if sanitized:
                doc = sanitize_env_profile(doc)
            return {
                'machine': machine,
                'project': project,
                'env': doc,
                'has_project_override': bool(project and load_project_env(base, project, machine) is not None),
            }
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.put('/api/env/{machine}')
    def put_machine_env(machine: str, body: dict):
        base = _env_base(config)
        try:
            saved = save_machine_env(base, machine, body)
            return {'machine': machine, 'env': saved}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.put('/api/env/{machine}/projects/{project}')
    def put_project_env(machine: str, project: str, body: dict):
        base = _env_base(config)
        try:
            saved = save_project_env(base, project, machine, body)
            effective = resolve_effective_env(base, machine, project)
            return {'machine': machine, 'project': project, 'override': saved, 'effective': effective}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return router
