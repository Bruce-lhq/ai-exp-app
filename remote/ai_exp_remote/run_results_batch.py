"""Read multiple run result snapshots over one bounded RPC."""
import json

from .run_results import read_results
from .state import AgentError

MAX_RUNS = 100
MAX_RESPONSE_BYTES = 32 * 1024 * 1024


def read_batch(payload):
    runs = payload.get('runs')
    if (not isinstance(runs, list) or not 1 <= len(runs) <= MAX_RUNS
            or any(not isinstance(run, dict) or not isinstance(run.get('run_id'), str)
                   or not run['run_id'] or not isinstance(run.get('path'), str) for run in runs)):
        raise AgentError('RESULT_OPTIONS', 'Provide 1–100 runs with run_id and path')
    def byte_size(value):
        return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
    items = [{**run, 'error': {'code': 'RESULT_BATCH_LIMIT',
              'message': '32 MiB response limit; request this run in a smaller batch'}} for run in runs]
    size, full = byte_size({'items': items}), False
    if size > MAX_RESPONSE_BYTES:
        raise AgentError('RESULT_OPTIONS', 'Batch identity metadata exceeds the response limit')
    for index, run in enumerate(runs):
        identity = {'run_id': run['run_id'], 'path': run['path']}
        if full:
            continue
        else:
            try:
                item = {**identity, **read_results({**payload, 'path': run['path']})}
            except (AgentError, OSError) as exc:
                item = {**identity, 'error': {'code': getattr(exc, 'code', 'RESULT_READ'), 'message': str(exc)}}
            count = byte_size(item) - byte_size(items[index])
            if size + count > MAX_RESPONSE_BYTES:
                full = True
            else:
                size += count
                items[index] = item
    return {'items': items}
