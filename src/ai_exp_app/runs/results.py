"""Group result reads by cloud host while preserving caller order and partial errors."""
from fastapi import HTTPException


def validate_options(task, raw):
    if not isinstance(raw, bool) or task is not None and (not isinstance(task, str) or not task or raw):
        raise HTTPException(422, 'Use a nonempty --task name without --raw')


def unavailable(identity, task):
    names = ['results.json'] if task is not None else ['results.json', 'metrics.jsonl', 'run.json']
    return {'run_id': identity, 'path': None, 'files': {
        name: {'status': 'missing', 'reason': 'run_directory_unavailable',
               **({'requested_task': task, 'available_tasks': []} if task is not None else {})}
        for name in names}}


def read_many(store, default_alias, remote, body):
    ids, task, raw = body.get('run_ids'), body.get('task'), body.get('raw', False)
    validate_options(task, raw)
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
            or any(not isinstance(identity, str) or not identity.strip() for identity in ids)):
        raise HTTPException(422, 'Provide 1–100 nonempty run_ids')
    ids = list(dict.fromkeys(ids))
    results, groups = {}, {}
    for identity in ids:
        run = store.get('runs', identity)
        if run is None:
            results[identity] = {'run_id': identity, 'error': {'code': 'RUN_NOT_FOUND', 'message': 'Run does not exist'}}
            continue
        path = run.get('remote_path') or run.get('run_dir')
        if not path:
            results[identity] = unavailable(identity, task)
            continue
        groups.setdefault(run.get('ssh_alias') or default_alias(), []).append({'run_id': identity, 'path': path})
    for alias, runs in groups.items():
        try:
            response = remote(alias, 'run_results_batch', {'runs': runs, 'task': task, 'raw': raw})
            items = response.get('items') if isinstance(response, dict) else None
            if (not isinstance(items, list) or len(items) != len(runs)
                    or any(not isinstance(item, dict) or item.get('run_id') != run['run_id']
                           for item, run in zip(items, runs))):
                raise HTTPException(502, 'Cloud returned mismatched batch result identities')
            results.update((item['run_id'], item) for item in items)
        except HTTPException as exc:
            for run in runs:
                results[run['run_id']] = {**run, 'error': {'code': 'API_' + str(exc.status_code), 'message': str(exc.detail)}}
    items = [results[identity] for identity in ids]
    count = sum('error' in item for item in items)
    return {'items': items, 'error_count': count, 'complete': count == 0}


def matrix_files(store, default_alias, remote, body):
    requested = body.get('files')
    if not isinstance(requested, list) or not 1 <= len(requested) <= 16:
        raise HTTPException(422, 'Expected 1–16 registered result files')
    allowed = {'results.json', 'trials.json', *(f'gpu-{i}.json' for i in range(16))}
    entries = []
    alias = default_alias()
    for item in requested:
        if not isinstance(item, dict) or item.get('name') not in allowed:
            raise HTTPException(422, 'Unexpected Matrix source file')
        run = store.get('runs', item.get('run_id')) or {}
        project = item.get('project_id')
        if (not project or run.get('project_id') != project or run.get('ssh_alias', alias) != alias
                or not run.get('remote_path')):
            raise HTTPException(422, 'Matrix run registration does not match this workspace')
        entries.append(dict(run_id=item['run_id'], project_id=project, path=run['remote_path'],
                            attempt_id=run.get('attempt_id'), name=item['name'], known=item.get('known')))
    return remote(alias, 'matrix_result_files', {'files':entries})
