"""Freeze history selections and execute reviewed batches through existing APIs."""
import json
import math
import time
from urllib.parse import quote

from .client import APIError
from .cli_workbench import NOT_HANDLED

_ACTIONS = {'select', 'delete', 'archive', 'remove', 'restore'}
_ACTIVE = {'running', 'external_running', 'stopping', 'queued', 'starting'}


def register(commands, leaf):
    command = leaf(commands, 'select', 'Freeze exact history IDs and source identities in a selection manifest', export=True)
    command.add_argument('history_ids', nargs='*')
    command.add_argument('--search')
    command.add_argument('--status')
    command.add_argument('--project')
    command.add_argument('--visibility', choices=['visible', 'archived', 'removed', 'tracking'])
    command.add_argument('--all', action='store_true', help='Explicitly include all records, including removed and tracking histories')
    command.add_argument('--tag', action='append', default=[], help='Require this tag; repeat to require multiple tags')
    command.add_argument('--source', choices=['local', 'remote'])
    command.add_argument('--where', action='append', default=[], metavar='KEY=JSON_OR_TEXT', help='Match an exact parameter value; repeat for AND conditions')
    command.add_argument('--limit', type=int, help='Limit discovery output; truncated selections cannot be changed or deleted')
    command = leaf(commands, 'delete', 'Preview every frozen target, then execute the saved deletion plan', export=True, dangerous=True)
    command.add_argument('--file', required=True)
    command.add_argument('--scope', choices=['local', 'remote', 'both'], help='Preview scope (default local); execution must match the saved scope')
    command.add_argument('--dry-run', action='store_true', help='Create a deletion plan with the backend confirmation tokens; never delete')
    for action in ('archive', 'remove', 'restore'):
        command = leaf(commands, action, 'Apply history visibility changes to a frozen selection; keep files', export=True)
        command.add_argument('--file', required=True)


def _path(identity):
    return '/api/history/' + quote(identity, safe='')


def _error(exc):
    return {'status': exc.status, 'detail': exc.detail} if isinstance(exc, APIError) else {'detail': str(exc)}


def _failure(report):
    from .cli_batch import BatchResult
    report['counts'] = {key: len(report[key]) for key in ('deleted', 'completed', 'failed', 'not_attempted') if key in report}
    report['summary'] = ('Batch stopped: ' + str(len(report.get('deleted', report.get('completed', []))))
                         + ' confirmed completed, ' + str(len(report.get('failed', [])))
                         + ' failed checks or actions; inspect failed entries before continuing')
    return BatchResult(report, exit_code=4)


def _item(record):
    return {key: record.get(key) for key in ('id', 'name', 'source', 'status', 'run_id', 'project_id')}


def _parameter(record, field):
    parameters = record.get('parameters') or {}
    for values in (parameters, parameters.get('training') or {}, parameters.get('runtime') or {}):
        if field in values:
            return values[field]
    return _MISSING


_MISSING = object()


def _select(args, client):
    filters = {key: getattr(args, key) for key in ('search', 'status', 'project', 'visibility', 'all', 'tag', 'source', 'where')}
    has_filter = any(filters.values())
    if args.history_ids and has_filter:
        raise ValueError('Use explicit history IDs or selection filters, not both')
    if not args.history_ids and not has_filter:
        raise ValueError('Provide history IDs, a selection filter, or explicit --all')
    if args.search is not None and not args.search.strip():
        raise ValueError('--search cannot be empty')
    if any(not tag for tag in args.tag):
        raise ValueError('--tag cannot be empty')
    if args.limit is not None and args.limit < 1:
        raise ValueError('--limit must be positive')
    if len(set(args.history_ids)) != len(args.history_ids):
        raise ValueError('Duplicate history IDs')
    conditions = {}
    for condition in args.where:
        key, separator, raw = condition.partition('=')
        if not separator or not key or key in conditions:
            raise ValueError('--where requires a unique KEY=VALUE')
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        conditions[key] = json.dumps(value, sort_keys=True, allow_nan=False)
    include_removed = args.all or args.history_ids or args.visibility in {'removed', 'tracking'}
    records = client.get('/api/history' + ('?include_removed=true' if include_removed else ''))
    if args.history_ids:
        by_id = {record['id']: record for record in records}
        missing = [identity for identity in args.history_ids if identity not in by_id]
        if missing:
            raise ValueError('History IDs not found: ' + ', '.join(missing))
        selected = [by_id[identity] for identity in args.history_ids]
    else:
        selected = []
        for record in records:
            if args.search:
                text = json.dumps([record.get(key) for key in ('id', 'name', 'display_name', 'notes', 'tags', 'source')], ensure_ascii=False).casefold()
                if args.search.casefold() not in text: continue
            if args.status and record.get('status') != args.status: continue
            if args.project and record.get('project_id') != args.project: continue
            if args.visibility and record.get('visibility', 'visible') != args.visibility: continue
            if args.source and record.get('source', {}).get('kind') != args.source: continue
            if any(tag not in (record.get('tags') or []) for tag in args.tag): continue
            values = {key: _parameter(record, key) for key in conditions}
            if any(values[key] is _MISSING or json.dumps(values[key], sort_keys=True, allow_nan=False) != value
                   for key, value in conditions.items()): continue
            selected.append(record)
    total = len(selected)
    selected = selected[:args.limit] if args.limit is not None else selected
    return {'kind': 'history-selection', 'version': 1, 'created_at': time.time(),
            'summary': f'Selected {len(selected)} of {total} matching histories',
            'counts': {'selected': len(selected), 'matched': total},
            'filters': {'history_ids': args.history_ids} if args.history_ids else filters,
            'count': len(selected), 'total_matches': total, 'truncated': len(selected) < total,
            'items': [_item(record) for record in selected]}


def _manifest(value, kind):
    if not isinstance(value, dict) or value.get('kind') != kind or type(value.get('version')) is not int or value['version'] != 1:
        raise ValueError('Expected a version 1 ' + kind + ' manifest')
    items = value.get('items')
    if not isinstance(items, list) or not items:
        raise ValueError('The manifest must contain at least one history')
    seen = set()
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id']
                or not isinstance(item.get('name'), str) or not isinstance(item.get('source'), dict)
                or item['source'].get('kind') not in {'local', 'remote'}
                or not isinstance(item['source'].get('path'), str) or not item['source']['path']):
            raise ValueError('Each manifest item needs an ID, name and original source identity')
        if item['id'] in seen:
            raise ValueError('Duplicate history IDs in manifest')
        seen.add(item['id'])
    if kind == 'history-selection':
        if value.get('truncated') is not False or type(value.get('total_matches')) is not int or value['total_matches'] != len(items):
            raise ValueError('Truncated or incomplete selections cannot be changed; select the complete intended set')
    else:
        scope = value.get('scope')
        if scope not in {'local', 'remote', 'both'}:
            raise ValueError('Invalid deletion scope')
        tokens = set()
        for item in items:
            preview = item.get('preview')
            if (not isinstance(preview, dict) or preview.get('scope') != scope
                    or not isinstance(preview.get('confirmation_token'), str) or not preview['confirmation_token']
                    or not isinstance(preview.get('targets'), list) or not preview['targets']
                    or any(not isinstance(path, str) or not path for path in preview['targets'])
                    or type(preview.get('bytes')) is not int or preview['bytes'] < 0
                    or type(preview.get('expires_at')) not in {int, float} or not math.isfinite(preview['expires_at'])):
                raise ValueError('Invalid backend deletion preview for ' + item['id'])
            if preview['confirmation_token'] in tokens:
                raise ValueError('Duplicate deletion confirmation tokens')
            tokens.add(preview['confirmation_token'])
    return items


def _precheck(items, client, deleting=False):
    """Check the full set before any mutation; the API checks again per deletion."""
    failures = []
    try:
        runs = client.get('/api/runs') if deleting else []
    except (APIError, OSError, RuntimeError) as exc:
        return [{'id': None, **_error(exc)}]
    by_run = {record['id']: record for record in runs}
    for item in items:
        try:
            current = client.get(_path(item['id']))
            if current.get('source') != item['source']:
                raise APIError(409, 'History source changed; select and review again')
            run = by_run.get(current.get('run_id') or item['id'])
            if deleting and (run or current).get('status') in _ACTIVE:
                raise APIError(409, 'History is running or queued')
            if deleting and item.get('preview', {}).get('expires_at', float('inf')) <= time.time():
                raise APIError(409, 'Deletion preview expired; review a new plan')
        except (APIError, OSError, RuntimeError) as exc:
            failures.append({'id': item['id'], **_error(exc)})
    return failures


def dispatch(args, client):
    if args.group != 'batch' or args.action not in _ACTIONS:
        return NOT_HANDLED
    if args.action == 'select':
        return _select(args, client)
    from .cli import confirm, document
    value = document(args.file)
    previewing = args.action == 'delete' and args.dry_run
    kind = 'history-selection' if args.action != 'delete' or previewing else 'history-deletion'
    items = _manifest(value, kind)
    scope = (args.scope or 'local') if previewing else value.get('scope')
    if args.action == 'delete' and not previewing and args.scope is not None and args.scope != scope:
        raise ValueError('Execution scope must match the reviewed deletion plan')
    failures = _precheck(items, client, deleting=args.action == 'delete')
    if failures:
        return _failure({'kind': 'history-batch-result', 'operation': args.action, 'stage': 'precheck',
                         'count': len(items), 'deleted': [], 'completed': [], 'failed': failures,
                         'not_attempted': [item['id'] for item in items]})
    if previewing:
        planned, failures = [], []
        for item in items:
            try:
                preview = client.post(_path(item['id']) + '/delete-preview', {'scope': scope})
                planned.append({**item, 'preview': preview})
            except (APIError, OSError, RuntimeError) as exc:
                failures.append({'id': item['id'], **_error(exc)})
        failures.extend({'id': item['id'], 'status': 409, 'detail': 'Preview expired while preparing the batch; use a smaller selection'}
                        for item in planned if item['preview']['expires_at'] <= time.time())
        plan = {'kind': 'history-deletion', 'version': 1, 'scope': scope, 'created_at': time.time(),
                'summary': f'Review {len(planned)} histories for {scope} deletion; nothing deleted',
                'counts': {'selected': len(planned), 'bytes': sum(item['preview']['bytes'] for item in planned)},
                'count': len(planned), 'total_bytes': sum(item['preview']['bytes'] for item in planned), 'items': planned}
        if failures:
            # Failed output must not masquerade as an executable partial plan.
            return _failure({'kind': 'history-deletion-preview-failed', 'version': 1, 'scope': scope,
                             'count': len(items), 'deleted': [], 'failed': failures, 'not_attempted': [item['id'] for item in items],
                             'items': [{**item, 'preview': {key: value for key, value in item['preview'].items()
                                                          if key != 'confirmation_token'}} for item in planned]})
        _manifest(plan, 'history-deletion')
        return plan
    if args.action == 'delete':
        confirm(args, f"Permanently delete the {scope} targets in this reviewed plan ({len(items)} histories)?")
        expired = [item for item in items if item['preview']['expires_at'] <= time.time()]
        if expired:
            return _failure({'kind': 'history-batch-result', 'operation': 'delete', 'stage': 'precheck',
                             'count': len(items), 'deleted': [], 'failed': [{'id': item['id'], 'status': 409, 'detail': 'Deletion preview expired; review a new plan'} for item in expired],
                             'not_attempted': [item['id'] for item in items]})
    completed = []
    key = 'deleted' if args.action == 'delete' else 'completed'
    for index, item in enumerate(items):
        try:
            if args.action == 'delete':
                result = client.post(_path(item['id']) + '/delete-confirm', {'confirmation_token': item['preview']['confirmation_token']})
            elif args.action == 'remove':
                result = client.request('DELETE', _path(item['id']))
            else:
                result = client.request('PATCH', _path(item['id']), {'visibility': 'archived' if args.action == 'archive' else 'visible'})
            completed.append({'id': item['id'], 'name': item['name'], 'result': result})
        except (APIError, OSError, RuntimeError) as exc:
            return _failure({'kind': 'history-batch-result', 'operation': args.action, 'scope': scope,
                             'count': len(items), key: completed, 'failed': [{'id': item['id'], **_error(exc),
                                                        'may_have_deleted': args.action == 'delete'}],
                             'not_attempted': [remaining['id'] for remaining in items[index + 1:]]})
    return {'kind': 'history-batch-result', 'operation': args.action, 'scope': scope,
            'summary': f'{args.action}: {len(completed)} histories completed',
            'count': len(items), key: completed, 'failed': [], 'not_attempted': [],
            'counts': {key: len(completed), 'failed': 0, 'not_attempted': 0}}
