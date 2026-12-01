"""Single-allocation train/eval protocol. Also copied as a dependency-free project helper."""
import csv
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import time

PREFIX = 'AI_EXP_SAME_GPU_EVAL_'
ROLES = ('train', 'eval')
DEFAULT_RESERVE_GIB = 1


def validate(value):
    if not isinstance(value, dict) or set(value) - {'mode', 'stages', 'train_gib', 'eval_gib', 'reserve_gib'}:
        raise ValueError('same_gpu_eval requires a mode, stage count and memory budgets')
    mode = value.get('mode', 'auto')
    if mode not in ('auto', 'serial', 'required'):
        raise ValueError('same_gpu_eval.mode must be auto, serial or required')
    if mode == 'serial':
        return
    if type(value.get('stages')) is not int or not 1 <= value['stages'] <= 256:
        raise ValueError('same_gpu_eval.stages must be 1–256 excluding stage zero')
    for key in ('train_gib', 'eval_gib', 'reserve_gib'):
        n = value.get(key, DEFAULT_RESERVE_GIB if key == 'reserve_gib' else None)
        if type(n) not in (int, float) or not 0 < n <= 1024 or not math.isfinite(n):
            raise ValueError(f'same_gpu_eval.{key} must be finite and positive')


def role():
    """Return serial for unmodified launches; project code selects its train/eval role."""
    return os.environ.get(PREFIX + 'ROLE', 'serial')


def arm_torch(torch, device='cuda:0'):
    """Call before model loading, then guard() between evaluation samples/batches."""
    if role() == 'serial':
        return lambda: None
    assert torch.cuda.device_count() == 1, 'same-GPU evaluation needs exactly one device'
    _, total = torch.cuda.mem_get_info(device)
    cap = float(os.environ[PREFIX + 'CAP_GIB']) * (1 << 30)
    reserve = float(os.environ[PREFIX + 'RESERVE_GIB']) * (1 << 30)
    torch.cuda.set_per_process_memory_fraction(cap / total, device)

    def guard():
        if torch.cuda.mem_get_info(device)[0] < reserve:
            raise RuntimeError(f'Same-GPU total free memory below {reserve / (1 << 30):g} GiB; stopping this experiment only')

    guard()
    # The coordinator verifies both roles armed the allocator before accepting completion.
    (Path(os.environ[PREFIX + 'DIRECTORY']) / f'armed-{role()}').touch(exist_ok=False)
    return guard


def _checked_path(root, path):
    p = (root / path).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        raise ValueError('Checkpoint must already be atomically published inside the run directory')
    return p


class Publisher:
    """Atomic, immutable checkpoint creation is the project's responsibility."""
    def __init__(self):
        if role() != 'train':
            raise RuntimeError('Only training may publish checkpoints')
        self.stream = os.fdopen(int(os.environ[PREFIX + 'FD']), 'w', buffering=1)
        self.root = Path(os.environ[PREFIX + 'RUN']).resolve()
        self.directory = Path(os.environ[PREFIX + 'DIRECTORY'])
        self.count = int(os.environ[PREFIX + 'STAGES']) + 1
        self.next_stage = 0
        self.paths = set()

    def publish(self, stage, checkpoint):
        if type(stage) is not int or stage != self.next_stage or stage >= self.count:
            raise ValueError('Publish immutable checkpoints in order, starting with stage zero')
        p = _checked_path(self.root, checkpoint)
        if p in self.paths:
            raise ValueError('Each stage needs its own immutable checkpoint path')
        marker = self.directory / f'stage-{stage}.json'
        _atomic(marker, {'checkpoint': str(p.relative_to(self.root)), 'published_at': time.time()})
        # Only brief integer notifications, at most 257; they fit even if evaluator lags.
        self.stream.write(f'{stage}\n')
        self.next_stage += 1
        self.paths.add(p)

    def close(self):
        self.stream.close()
        if self.next_stage != self.count:
            raise RuntimeError('Training exited before publishing its complete checkpoint sequence')


def requests():
    """Iterate frozen stage checkpoints. Progress is acknowledged after each evaluation."""
    if role() != 'eval':
        raise RuntimeError('Only evaluation may open checkpoint requests')
    count = int(os.environ[PREFIX + 'STAGES']) + 1
    directory = Path(os.environ[PREFIX + 'DIRECTORY'])
    root = Path(os.environ[PREFIX + 'RUN']).resolve()
    with os.fdopen(int(os.environ[PREFIX + 'FD']), 'r') as stream:
        for stage in range(count):
            if stream.readline().strip() != str(stage):
                raise RuntimeError('Incomplete or unordered checkpoint sequence')
            marker = json.loads((directory / f'stage-{stage}.json').read_text())
            yield stage, _checked_path(root, marker['checkpoint'])
            _atomic(directory / f'evaluated-{stage}.json', {'evaluated_at': time.time()})
        if stream.readline():
            raise RuntimeError('Unexpected checkpoint after final stage')


def _atomic(path, data):
    tmp = path.with_suffix('.part')
    tmp.write_text(json.dumps(data), encoding='utf-8')
    tmp.replace(path)


def _smi(gpu, fields):
    result = subprocess.check_output(
        ['nvidia-smi', '-i', str(gpu), '--query-gpu=' + fields, '--format=csv,noheader,nounits'],
        timeout=10, text=True)
    rows = list(csv.reader(result.splitlines(), skipinitialspace=True))
    if len(rows) != 1:
        raise RuntimeError('Could not identify one physical GPU')
    return rows[0]


def device(gpu):
    name, uuid, free = _smi(gpu, 'name,uuid,memory.free')
    if not uuid.startswith('GPU-'):
        raise RuntimeError('Could not resolve the allocated GPU UUID')
    return name, uuid, int(free)


def choose(profile, gpu_ids, *, resumed=False, elastic=False):
    """Capabilities are explicit in the project profile; H100 hardware enables auto mode."""
    if not profile or profile.get('mode') == 'serial':
        return None
    mode = profile.get('mode', 'auto')
    if len(gpu_ids) != 1 or resumed or elastic:
        if mode == 'required':
            raise ValueError('Required same-GPU evaluation needs one fixed GPU and a fresh run')
        return None
    name, uuid, _ = device(gpu_ids[0])
    if mode == 'auto' and 'H100' not in name.upper():
        return None
    return dict({'reserve_gib': DEFAULT_RESERVE_GIB}, **profile, uuid=uuid)


def supervise(spec, helper_source):
    """The managed run's process group owns both workers. Never signal unrelated PIDs."""
    budgets = spec['same_gpu_eval']
    uuid = budgets['uuid']
    reserve_gib = budgets.get('reserve_gib', DEFAULT_RESERVE_GIB)
    total_required = budgets['train_gib'] + budgets['eval_gib'] + reserve_gib
    _, actual, free = device(uuid)
    if actual != uuid or free < math.ceil(total_required * 1024):
        raise RuntimeError(f'Same-GPU evaluation needs at least {total_required:g} GiB free at launch')
    root = Path(spec['run_dir']).resolve()
    directory = Path(spec['launch_log']).parent / 'same-gpu-eval'
    directory.mkdir(exist_ok=False)
    helper = directory / 'workbench_stage_eval.py'
    helper.write_bytes(helper_source)
    read, write = os.pipe()
    processes, logs = {}, {}
    reason = None

    def interrupted(signum, _frame):
        raise InterruptedError(f'Same-GPU launcher received signal {signum}')

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        for name, fd in (('eval', read), ('train', write)):
            env = dict(spec['env'], CUDA_VISIBLE_DEVICES=uuid)
            env.update({PREFIX + k: str(v) for k, v in {
                'ROLE': name, 'FD': fd, 'STAGES': budgets['stages'], 'RUN': root,
                'DIRECTORY': directory, 'CAP_GIB': budgets[name + '_gib'],
                'RESERVE_GIB': reserve_gib, 'HELPER': helper}.items()})
            env['PYTHONPATH'] = str(directory) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
            logs[name] = (directory / f'{name}.log').open('xb') if name == 'eval' else Path(spec['launch_log']).open('ab')
            processes[name] = subprocess.Popen(spec['argv'], cwd=spec['cwd'], env=env,
                                               pass_fds=(fd,), stdin=subprocess.DEVNULL,
                                               stdout=logs[name], stderr=subprocess.STDOUT)
        os.close(read); read = None
        os.close(write); write = None
        _atomic(directory / 'started.json', {'pids': {k: v.pid for k, v in processes.items()}, 'gpu': uuid})
        while any(p.poll() is None for p in processes.values()):
            if any(p.poll() not in (None, 0) for p in processes.values()):
                raise RuntimeError('A same-GPU worker failed; see train/eval logs')
            _, _, free = device(uuid)
            if free < math.ceil(reserve_gib * 1024):
                raise RuntimeError(f'Same-GPU total free memory below {reserve_gib:g} GiB ({free} MiB free)')
            active = next((p for p in processes.values() if p.poll() is None), None)
            if active:
                try:
                    active.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        count = budgets['stages'] + 1
        if any(p.returncode != 0 for p in processes.values()):
            raise RuntimeError('A same-GPU worker failed; see train/eval logs')
        if any(not (directory / f'armed-{k}').exists() for k in ROLES):
            raise RuntimeError('Both project workers must call arm_torch')
        if any(not (directory / f'evaluated-{s}.json').exists() for s in range(count)):
            raise RuntimeError('The evaluator did not acknowledge every frozen stage')
    except (Exception, KeyboardInterrupt) as exc:
        reason = str(exc)
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        for fd in (read, write):
            if fd is not None:
                os.close(fd)
        for p in processes.values():
            if p.poll() is None:
                p.terminate()
        for p in processes.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for f in logs.values():
            f.close()
        _atomic(directory / 'terminal.json', {'exit_codes': {k: p.returncode for k, p in processes.items()}, 'error': reason})
        signal.signal(signal.SIGTERM, previous)
    if reason:
        raise RuntimeError(reason)
