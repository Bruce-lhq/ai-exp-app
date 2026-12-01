"""CLI commands for layered experiment validation, zip export, 2-level env bindings, and state migration."""
from __future__ import annotations

import json
from pathlib import Path

from .config import Config, migrate_data_dir_to_layered
from .layers import (
    DEFAULT_AUDIT_LAYERS,
    SHAREABLE_LAYERS,
    export_layers,
    init_env_template,
    load_machine_env,
    resolve_effective_env,
    sanitize_env_profile,
    save_machine_env,
    save_project_env,
    validate_layers,
)


def _env_base(config: Config) -> Path:
    return config.data_dir.parent if config.data_dir.name == 'state' else config.data_dir


def extend_parser(group, leaf):
    layer_cmd = group('layer', 'Validate, initialize env templates, and export layered experiment assets')
    v = leaf(layer_cmd, 'validate', 'Check layer manifests, zero cross-layer leakage, and optional env bindings', ('path',))
    v.add_argument('--env-file', help='Optional .env/<profile>.json file to verify asset paths')
    v.add_argument('--verify-sha256', action='store_true', help='Also verify sha256 digests of bound assets')

    e = leaf(layer_cmd, 'export', 'Package selected layers into a clean shareable .zip archive', ('path',))
    e.add_argument('--layers', default=','.join(DEFAULT_AUDIT_LAYERS),
                   help='Comma-separated layers to include (default: code,task,method)')
    e.add_argument('--output', '-o', dest='dest_zip', required=True, help='Destination .zip file path')
    e.add_argument('--no-env-template', action='store_true', help='Do not include .env.example.json in the archive')
    e.add_argument('--project-name', help='Override project name recorded in BUNDLE_MANIFEST.json')

    i = leaf(layer_cmd, 'init-env', 'Generate a .env/<profile>.json template from layer asset requirements', ('path',))
    i.add_argument('--profile', default='local', help='Profile name (default: local)')
    i.add_argument('--output', '-o', help='Write template JSON to this path (default: print to stdout)')
    i.add_argument('--force', action='store_true', help='Overwrite existing output file')

    env_cmd = group('env', 'Manage 2-level machine and project environment bindings')
    es = leaf(env_cmd, 'show', 'Show machine env or effective merged machine+project env')
    es.add_argument('--target-machine', default='default', help='Machine name (default: default)')
    es.add_argument('--project', help='Optional project ID to merge project-level overrides')

    ep = leaf(env_cmd, 'set', 'Save machine-level or project-level env JSON binding')
    ep.add_argument('--target-machine', default='default', help='Machine name (default: default)')
    ep.add_argument('--project', help='Optional project ID for project-level override')
    ep.add_argument('--file', required=True, help='Path to env JSON file')

    ex = leaf(env_cmd, 'export', 'Export a sanitized env template (secrets stripped)')
    ex.add_argument('--target-machine', default='default', help='Machine name (default: default)')
    ex.add_argument('--project', help='Optional project ID to include project overrides')
    ex.add_argument('--output', '-o', help='Write sanitized template JSON to this path')
    ex.add_argument('--force', action='store_true', help='Overwrite existing output file')

    state_cmd = group('state', 'Manage local workbench personal state directory layout')
    sm = leaf(state_cmd, 'migrate', 'Losslessly migrate flat AI Experiment data directory into state/, env/, and cache/')
    sm.add_argument('--data-dir', help='Target data directory (defaults to platform Application Support dir)')


def dispatch_layers(args, config: Config):
    if args.group == 'layer':
        root = Path(args.path).expanduser().resolve()
        if args.action == 'validate':
            env_file = Path(args.env_file).expanduser().resolve() if args.env_file else None
            result = validate_layers(root, env_file=env_file, verify_sha256=bool(args.verify_sha256))
            if not result['ok']:
                class _Result(dict):
                    exit_code = 2
                return _Result(result)
            return result
        if args.action == 'export':
            selected = [part.strip() for part in str(args.layers).split(',') if part.strip()]
            return export_layers(
                root,
                selected,
                Path(args.dest_zip),
                include_env_template=not bool(args.no_env_template),
                project_name=args.project_name,
            )
        if args.action == 'init-env':
            return init_env_template(root, profile=args.profile)

    if args.group == 'env':
        base = _env_base(config)
        machine = getattr(args, 'machine', None) or getattr(args, 'target_machine', 'default')
        if args.action == 'show':
            doc = resolve_effective_env(base, machine, args.project) if args.project else load_machine_env(base, machine)
            return {'machine': machine, 'project': args.project, 'env': doc}
        if args.action == 'set':
            payload = json.loads(Path(args.file).expanduser().read_text(encoding='utf-8'))
            if args.project:
                saved = save_project_env(base, args.project, machine, payload)
                return {'machine': machine, 'project': args.project, 'override': saved,
                        'effective': resolve_effective_env(base, machine, args.project)}
            saved = save_machine_env(base, machine, payload)
            return {'machine': machine, 'env': saved}
        if args.action == 'export':
            doc = resolve_effective_env(base, machine, args.project) if args.project else load_machine_env(base, machine)
            return sanitize_env_profile(doc)

    if args.group == 'state' and args.action == 'migrate':
        target = Path(args.data_dir).expanduser().resolve() if args.data_dir else None
        return migrate_data_dir_to_layered(target)

    raise ValueError(f'Unsupported action: {args.group} {args.action}')
