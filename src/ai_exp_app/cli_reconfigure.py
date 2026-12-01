"""Move a managed run between physical GPUs without changing its identity."""
import argparse
import sys
import uuid
from urllib.parse import quote

from .cli_tasks import TaskResult

TERMINAL = {'ready', 'failed', 'source_completed'}


def physical_gpus(value):
    try:
        values = [int(item) for item in value.split(',')]
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use comma-separated physical GPU numbers, for example 3 or 0,1') from exc
    if not values or any(item < 0 for item in values) or len(values) != len(set(values)):
        raise argparse.ArgumentTypeError('GPU numbers must be distinct nonnegative integers')
    return values


def wait_seconds(value):
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Wait timeout must be an integer') from exc
    if not 1 <= number <= 86400:
        raise argparse.ArgumentTypeError('Wait timeout must be between 1 and 86400 seconds')
    return number


def extend_parser(commands, leaf):
    command = leaf(commands, 'reconfigure', 'Move a managed run to physical GPUs while preserving its identity', ('run_id',), dangerous=True)
    command.add_argument('--gpu-ids', required=True, type=physical_gpus, help='Comma-separated physical GPU numbers; GPU count stays unchanged')
    command.add_argument('--dry-run', action='store_true', help='Check placement and recovery without stopping the experiment')
    command.add_argument('--refresh-code', action='store_true', help='Explicitly snapshot the registered project code again; retain original parameters and attempts')
    command.add_argument('--background', action='store_true', help='Return after the cloud has accepted the durable move')
    command.add_argument('--request-id', help='Reuse this ID for an unchanged retry')
    command.add_argument('--wait-timeout', type=wait_seconds, default=1800, help='Cloud-side wait limit in seconds; expiry does not stop migration (default 1800)')
    leaf(commands, 'reconfigure-status', 'Read the cloud state of an existing physical GPU move', ('operation_id',))
    command = leaf(commands, 'reconfigure-wait', 'Wait on the cloud for an existing move; never resubmit it', ('operation_id',))
    command.add_argument('--wait-timeout', type=wait_seconds, default=1800)


def result(value):
    phase = value.get('phase')
    code = 6 if phase == 'failed' else 3 if value.get('wait_timed_out') else 0
    return TaskResult(value, code)


def wait_for(client, identity, timeout):
    previous = getattr(client, 'timeout', None)
    if previous is not None:
        client.timeout = max(previous, timeout + 60)
    try:
        return result(client.post('/api/reconfigurations/' + quote(identity, safe='') + '/wait', {'timeout_s': timeout}))
    except KeyboardInterrupt:
        print('Stopped waiting; the cloud move continues. Resume with run reconfigure-wait ' + identity, file=sys.stderr)
        return TaskResult({'operation_id': identity, 'wait_interrupted': True}, 130)
    finally:
        if previous is not None:
            client.timeout = previous


def submit(client, run_id, body):
    previous = getattr(client, 'timeout', None)
    if previous is not None:
        client.timeout = max(previous, 240)
    try:
        return client.post('/api/runs/' + quote(run_id, safe='') + '/reconfigure', body)
    finally:
        if previous is not None:
            client.timeout = previous


def dispatch(args, client, confirm):
    if args.action == 'reconfigure-status':
        return result(client.get('/api/reconfigurations/' + quote(args.operation_id, safe='')))
    if args.action == 'reconfigure-wait':
        return wait_for(client, args.operation_id, args.wait_timeout)
    body = {'gpu_ids': args.gpu_ids, 'dry_run': args.dry_run, 'refresh_code': args.refresh_code}
    if args.dry_run:
        return submit(client, args.run_id, body)
    confirm(args, 'Save and restart experiment ' + args.run_id + ' on GPU(s) ' + ','.join(map(str, args.gpu_ids)) + '?')
    identity = args.request_id or str(uuid.uuid4())
    body.update(confirmed=True, request_id=identity)
    print('Reconfiguration ID: ' + identity + ' (recover with run reconfigure-status / reconfigure-wait)', file=sys.stderr)
    value = submit(client, args.run_id, body)
    if value.get('operation_id') != identity:
        raise RuntimeError('Cloud move receipt does not match the request ID')
    if args.background or value.get('phase') in TERMINAL:
        return result(value)
    return wait_for(client, identity, args.wait_timeout)
