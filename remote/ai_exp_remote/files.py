from pathlib import Path
from contextlib import closing
import json
import math
import os
import hashlib
import stat
from statistics import median
from .bar_progress import reported_progress
from .universal_progress import ACTIVE_STATUSES, log_progress, protocol_progress, read_stage_milestones, stage_plan_progress
from .projects import directory
from .state import AgentError, atomic_json
from .metric_history import iter_metric_lines, combined_attempts, has_metric_history, metric_elapsed_reliable
from .curves import DIAGNOSTIC_EVENTS, ALIASES, COSINES, DETAIL, UPDATE_NAMES, finite, update_cosines, layer_curve

ALLOWED = {'args.json','metrics.jsonl','train.log','launch.log','environment.json','run.json','meta.json','model_config.json','final_ca_stats.json','final_ca_stats_eval.log','metrics_history.json','metrics_history.jsonl','matrix.json','progress.json'}
MATRIX_FILE_LIMIT = 2 * 1024 * 1024
PROGRESS_CACHE_VERSION = 5

def ca_window_metrics(values):
    # Same window mean as the local reader and plot_metric.py.
    result = {}
    for name, suffixes in {'R_min': ('Rmin', 'R_min'), 'R_mean': ('Rmean', 'R_mean'),
                           'update_rms': ('update_rms',),
                           'ca_update_rms': ('update_rms',)}.items():
        if name in values: continue
        direct = next((values[key] for key in suffixes if key in values), None)
        samples = [value for key, value in values.items()
                   if key.startswith('ca/') and '/S' not in key and key.rsplit('/', 1)[-1] in suffixes
                   and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)]
        if isinstance(direct, (int, float)) and not isinstance(direct, bool) and math.isfinite(direct):
            result[name] = direct
        elif samples:
            result[name] = sum(samples) / len(samples)
    return result

def _has_mismatched_tqdm_plan(run):
    remote_path = run.get('remote_path')
    if not remote_path or not run.get('attempt_id'):
        return False
    plan_file = Path(remote_path) / 'tqdm-progress.json'
    try:
        st = plan_file.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 32768:
            return False
        plan = json.loads(plan_file.read_bytes())
        return isinstance(plan, dict) and plan.get('attempt_id') is not None and plan.get('attempt_id') != run.get('attempt_id')
    except (OSError, ValueError):
        return False


def run_progress(run, cache_root=None, terminal=False):
    result = _cached_progress(run, cache_root, terminal)
    if not terminal and run.get('status') in ACTIVE_STATUSES:
        proto = protocol_progress(run)
        if proto:
            return {**result, **proto}
        if not result.get('progress_timing'):
            staged = stage_plan_progress(run)
            if staged:
                return {**result, **staged}
            reported = reported_progress(run)
            if reported:
                return {**result, **reported}
            if not _has_mismatched_tqdm_plan(run):
                logged = log_progress(run)
                if logged:
                    return {**result, **logged}
    return result


def _with_terminal_milestones(run, result):
    if run.get('status') == 'completed' and 'milestones' not in result:
        ms = read_stage_milestones(run)
        if ms:
            return {
                **result,
                'milestones': {
                    'completed': ms['completed'],
                    'total': ms['total'],
                    'elapsed_at_stage': ms['elapsed_at_stage'],
                    'last_at': ms['last_at'],
                },
            }
    return result


def _cached_progress(run, cache_root, terminal):
    """Reuse unchanged progress across the short-lived SSH RPC processes.

    terminal=True：终态 run 的指标永不变化，缓存存在时直接返回，不再逐 run 统计远端
    文件签名（689 个终态 run × 2 次 CephFS stat 曾把 status 拖过 12s 超时线）。
    """
    if cache_root is None:
        result = _read_run_progress(run)
        return _with_terminal_milestones(run, result) if terminal else result
    if terminal:
        terminal_key = [run.get('status'), run.get('attempt_id')]
        cached_path = Path(cache_root) / (hashlib.sha256(str(run['remote_path']).encode()).hexdigest() + '.json')
        try:
            cached = json.loads(cached_path.read_text())
            if (cached.get('version') == PROGRESS_CACHE_VERSION and cached.get('terminal_key') == terminal_key
                    and isinstance(cached.get('result'), dict)):
                return cached['result']
        except (OSError, ValueError, AttributeError):
            pass
        result = _with_terminal_milestones(run, _read_run_progress(run))
        try:
            atomic_json(cached_path, {'version': PROGRESS_CACHE_VERSION, 'terminal_key': terminal_key,
                                      'result': result})
        except OSError:
            pass
        return result
    root = Path(run['remote_path'])
    def signature():
        values = []
        for name in ('args.json', 'metrics.jsonl'):
            stat = (root / name).stat()
            values.append([stat.st_ino, stat.st_size, stat.st_mtime_ns])
        return [PROGRESS_CACHE_VERSION, run['status'], values, run.get('attempt_id'), run.get('attempt_started_at')]
    try:
        before = signature()
    except OSError:
        return _read_run_progress(run)
    cached_path = Path(cache_root) / (hashlib.sha256(str(root).encode()).hexdigest() + '.json')
    try:
        cached = json.loads(cached_path.read_text())
        if cached.get('signature') == before and isinstance(cached.get('result'), dict):
            return cached['result']
    except (OSError, ValueError, AttributeError):
        pass
    result = _read_run_progress(run)
    try:
        if signature() == before:
            atomic_json(cached_path, {'version': PROGRESS_CACHE_VERSION, 'signature': before, 'result': result})
    except OSError:
        pass  # A missing or unwritable performance cache must not hide progress.
    return result


def _stage_timing(root, run, evaluations, boundaries):
    """Use the last scored prediction in each completed stage as its wall-clock boundary."""
    identity = root / 'identity.json'
    try:
        if identity.is_symlink() or identity.stat().st_size > 1024 * 1024:
            return None
        data = json.loads(identity.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    order = data.get('order') or data.get('tasks')
    if not isinstance(order, list) or not order or not all(isinstance(t, str) and t and '/' not in t and '\x00' not in t for t in order):
        return None
    started = run.get('attempt_started_at')
    if not finite(started):
        return None
    last = max((s for s in boundaries if s in evaluations and 0 < s <= len(order)), default=0)
    ends = []
    for stage in range(max(0, last - 3), last + 1):
        task = evaluations.get(stage)
        if task not in order or (stage == 0 and task != order[-1]) or (stage and stage not in boundaries):
            ends.clear()
            continue
        artifact = root / f'predictions-stage{stage}-{task}.json'
        try:
            stamp = artifact.lstat()
            if not stat.S_ISREG(stamp.st_mode) or stamp.st_mtime < started:
                ends.clear()
                continue
        except OSError:
            ends.clear()
            continue
        if ends and stamp.st_mtime <= ends[-1]:
            ends.clear()
        ends.append(stamp.st_mtime)
    if last and not ends:
        return None
    periods = [b - a for a, b in zip(ends, ends[1:])]
    return {'completed': last, 'total': len(order), 'last_at': ends[-1] if ends else None,
            'seconds_per_stage': median(periods) if periods else None,
            'longest_stage': max(periods, default=None)}


GENERIC_AXES = (
    ('step', ('max_steps', 'total_steps', 'num_train_steps', 'train_steps', 'steps', 'num_steps'),
     ('step', 'global_step', 'optimizer_step', 'iter', 'iteration'),
     ('total_steps', 'max_steps', 'progress_total')),
    ('epoch', ('epochs', 'num_train_epochs', 'max_epochs', 'num_epochs'),
     ('epoch',),
     ('total_epochs', 'max_epochs')),
    ('sample', ('total_samples', 'max_samples', 'num_samples'),
     ('samples_seen', 'processed_samples', 'samples'),
     ('total_samples', 'max_samples')),
)


def _fmt_axis_num(value):
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return str(int(value))
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def _generic_metrics_estimate(run, args, generic_state, metrics_mtime):
    if run.get('status') not in ACTIVE_STATUSES:
        return None, None
    params = run.get('parameters') or {}
    if isinstance(params, dict) and isinstance(params.get('training'), dict):
        params = params['training']
    elif not isinstance(params, dict):
        params = {}
    arg_map = args if isinstance(args, dict) else {}
    started = run.get('attempt_started_at')

    for axis_name, target_keys, _, _ in GENERIC_AXES:
        state = generic_state[axis_name]
        latest = state['latest']
        if latest is None:
            continue
        axis_target = state['inline_target']
        if axis_target is None:
            for src in (arg_map, params):
                val = next((src[k] for k in target_keys if finite(src.get(k)) and src[k] > 0), None)
                if val is not None:
                    axis_target = float(val)
                    break
        if axis_target is None or axis_target <= 0:
            continue

        val = latest['value']
        progress = f'{axis_name} {_fmt_axis_num(val)}/{_fmt_axis_num(axis_target)}'
        finished = val >= axis_target
        eta_seconds = None
        if not finished:
            first = state['first']
            if (first is not None and latest['elapsed_s'] is not None and first['elapsed_s'] is not None
                    and val > first['value'] and latest['elapsed_s'] > first['elapsed_s']):
                rate = (val - first['value']) / (latest['elapsed_s'] - first['elapsed_s'])
                if rate > 0:
                    eta_seconds = (axis_target - val) / rate
            elif (first is not None and latest['ts'] is not None and first['ts'] is not None
                    and val > first['value'] and latest['ts'] > first['ts']):
                rate = (val - first['value']) / (latest['ts'] - first['ts'])
                if rate > 0:
                    eta_seconds = (axis_target - val) / rate
            elif val > 0 and finite(started) and metrics_mtime > started:
                elapsed = metrics_mtime - started
                if elapsed > 0:
                    eta_seconds = elapsed * (axis_target - val) / val
        estimate = {
            'eta_seconds': round(eta_seconds, 2) if eta_seconds is not None and finite(eta_seconds) else None,
            'observed_at': float(metrics_mtime),
            'scope': 'run',
            'source': 'metrics',
            'finished': finished,
        }
        return progress, {'estimate': estimate}
    return None, None


def _read_run_progress(run):
    """Read current-attempt metrics and timing together, without frozen history scans."""
    root = Path(run['remote_path'])
    try:
        args = json.loads((root/'args.json').read_text())
    except (OSError, ValueError):
        args = {}
    target = args.get('max_tokens') if isinstance(args, dict) else None
    target = int(target) if finite(target) and target > 0 else None
    first_train, first_eval, latest = None, None, None
    training = dict(tokens_seen=None, target_tokens=target, step=None, loss=None, ppl=None, val_count=0)
    observed = False
    stage_evaluations, stage_boundaries = {}, set()
    stage_run = target is None and run.get('status') == 'running' and finite(run.get('attempt_started_at'))
    attempts = run.get('attempts') or []
    first_line = attempts[-1].get('source_index') if attempts and isinstance(attempts[-1], dict) else None
    first_line = first_line if type(first_line) is int else 0
    generic_state = {name: {'first': None, 'latest': None, 'inline_target': None} for name, _, _, _ in GENERIC_AXES}

    def number(values, *keys):
        return next((values[key] for key in keys if finite(values.get(key))), None)

    def reset_generic():
        for state in generic_state.values():
            state['first'] = None
            state['latest'] = None
            state['inline_target'] = None

    def reset_attempt():
        nonlocal first_train, first_eval, latest
        first_train, first_eval, latest = None, None, None
        training.update(tokens_seen=None, step=None, loss=None, ppl=None, val_count=0)
        reset_generic()

    metrics_path = root / 'metrics.jsonl'
    try:
        metrics_mtime = metrics_path.stat().st_mtime
        with metrics_path.open(errors='replace') as stream:
            for line_number, line in enumerate(stream):
                try: item = json.loads(line)
                except ValueError: continue
                if not isinstance(item, dict): continue
                event = item.get('event', item.get('type'))
                if isinstance(event, str): event = event.lower()
                if event == 'start':
                    observed = True
                    reset_attempt()
                    stage_evaluations.clear()
                    stage_boundaries.clear()
                    continue
                stage = item.get('stage')
                if stage_run and line_number >= first_line and type(stage) is int and stage >= 0:
                    for key in item:
                        parts = key.split('/')
                        if len(parts) == 3 and parts[0] in ('eval', 'test') and parts[2] == 'primary':
                            stage_evaluations[stage] = parts[1]
                    if finite(item.get('tokens_seen')) and finite(item.get('step')) and stage in stage_evaluations:
                        stage_boundaries.add(stage)
                is_eval = event in ('validation', 'val', 'eval', 'evaluation')
                if event not in (None, 'train', 'training') and not is_eval: continue
                elapsed = number(item, 'elapsed_s', 'elapsed_seconds')
                ts = number(item, 'timestamp', 'time')
                # Layer 2: track generic progress axes (step/epoch/sample) even without tokens_seen.
                if target is None and line_number >= first_line:
                    for axis_name, _, val_keys, inline_keys in GENERIC_AXES:
                        v = number(item, *val_keys)
                        if v is None or v < 0:
                            continue
                        state = generic_state[axis_name]
                        inline_t = number(item, *inline_keys)
                        if inline_t is not None and inline_t > 0:
                            state['inline_target'] = float(inline_t)
                        prev = state['latest']
                        if (prev is not None and (
                                float(v) < prev['value'] or
                                (elapsed is not None and prev['elapsed_s'] is not None and 0 <= elapsed < prev['elapsed_s']))):
                            state['first'] = None
                            state['latest'] = None
                        pt = {
                            'value': float(v),
                            'elapsed_s': float(elapsed) if elapsed is not None and elapsed >= 0 else None,
                            'ts': float(ts) if ts is not None and ts > 0 else None,
                        }
                        if state['first'] is None:
                            state['first'] = pt
                        state['latest'] = pt
                # Validation's `tokens` is the validation-set size, not training progress.
                seen = number(item, 'tokens_seen', 'total_tokens', 'global_tokens')
                if seen is None or seen < 0: continue
                if (training['tokens_seen'] is not None and seen < training['tokens_seen'] or
                        latest and elapsed is not None and 0 <= elapsed < latest['elapsed_s']):
                    reset_attempt()
                observed = True
                training['tokens_seen'] = int(seen)
                values = {**item, **(item['metrics'] if isinstance(item.get('metrics'), dict) else {})}
                step = number(item, 'step', 'global_step', 'optimizer_step')
                if step is not None and step >= 0: training['step'] = step
                if is_eval:
                    training['val_count'] += 1
                else:
                    keys = ('train_loss', 'loss') if event in ('train', 'training') else ('train_loss',)
                    training['loss'] = number(values, *keys)
                    keys = ('train_ppl', 'perplexity', 'ppl') if event in ('train', 'training') else ('train_ppl',)
                    training['ppl'] = number(values, *keys)
                if elapsed is None or elapsed < 0: continue
                latest = {'tokens': int(seen), 'elapsed_s': float(elapsed)}
                if is_eval:
                    if first_eval is None: first_eval = latest
                elif first_train is None:
                    first_train = latest
    except OSError:
        return {}
    stage_timing = _stage_timing(root, run, stage_evaluations, stage_boundaries) if stage_evaluations else None
    generic_progress, generic_timing = (None, None)
    if target is None and not stage_timing:
        generic_progress, generic_timing = _generic_metrics_estimate(run, args, generic_state, metrics_mtime)
    if not observed and not stage_timing and not generic_timing:
        return {}
    def billions(value):
        if value < 1e7:
            scale, suffix = (1e6, 'M') if value >= 1e6 else (1e3, 'K') if value >= 1e3 else (1, '')
            return f'{value / scale:.2f}'.rstrip('0').rstrip('.') + suffix
        return f'{int(value/1e9)}B' if value >= 1e9 and value % 1e9 == 0 else f'{value/1e9:.2f}B'
    result = {'training': training}
    if stage_timing:
        result['progress_timing'] = {'stage': stage_timing}
    elif generic_timing:
        result['progress_timing'] = generic_timing
        if generic_progress:
            result['progress'] = generic_progress
    if target is not None:
        result['progress_timing'] = {'target_tokens': target, 'first_train': first_train,
                                     'first_eval': first_eval, 'latest': latest}
        if training['tokens_seen'] is not None:
            result['progress'] = f"{billions(training['tokens_seen'])}/{billions(target)}"
    return result

def metric_series(payload):
    metric, axis = payload.get('metric', 'val_ppl'), payload.get('axis', 'tokens')
    if axis not in {'tokens', 'step', 'elapsed_s', 'layer', 'layer_tick'}:
        raise AgentError('AXIS', '无效横轴')
    layer_axis = axis in {'layer', 'layer_tick'}
    layer_fields = ({metric, *UPDATE_NAMES} if metric in COSINES else
                    {'ca_update_rms' if metric == 'update_rms' else metric})
    result = {}
    for run in payload.get('runs', []):
        points, available, metric_values, axes, warnings = [], {}, {}, set(), []
        records, latest_layer_tokens, latest_layer_values = [], None, {}
        latest_layer_source, latest_layer_event = None, None
        history = False
        attempts, step_boundaries = [], False
        elapsed_reliable = True
        try:
            path = directory(run['path']) / 'metrics.jsonl'
            if path.is_symlink():
                raise AgentError('FILE_NOT_ALLOWED', '拒绝读取符号链接')
            attempts = []
            history = has_metric_history(path.parent)
            metadata = path.with_name('run.json')
            if metadata.is_file() and not metadata.is_symlink():
                try:
                    attempts = json.loads(metadata.read_text()).get('attempts', [])
                except (OSError, ValueError, AttributeError, TypeError):
                    pass
            elapsed_reliable = metric_elapsed_reliable(attempts)
            if not elapsed_reliable:
                warnings.append('续跑实验缺少可靠的累计有效耗时映射，耗时轴不可用')
            raw_attempts = attempts
            attempts = combined_attempts(path.parent, raw_attempts)
            boundaries = {a['source_index']: ('_tokens', a['resume_tokens']) if finite(a.get('resume_tokens'))
                          else ('_step', a['resume_step']) for a in attempts
                          if isinstance(a, dict) and type(a.get('source_index')) is int
                          and (finite(a.get('resume_tokens')) or finite(a.get('resume_step')))}
            step_boundaries = any(finite(a.get('resume_step')) for a in attempts)
            with closing(iter_metric_lines(path.parent, raw_attempts)) as stream:
                for source_index, line in enumerate(stream):
                    if source_index in boundaries:
                        boundary_axis, boundary = boundaries[source_index]
                        points = [point for point in points
                                  if point[boundary_axis] is None or point[boundary_axis] <= boundary]
                    try: item = json.loads(line)
                    except ValueError: continue
                    if not isinstance(item, dict): continue
                    event = str(item.get('event', item.get('type', ''))).lower()
                    values = dict(item)
                    if isinstance(item.get('metrics'), dict): values.update(item['metrics'])
                    if event in DIAGNOSTIC_EVENTS:
                        values.update(ca_window_metrics(values))
                        values.update(update_cosines(values))
                    axis_keys = {'tokens': ('tokens_seen', 'total_tokens', 'global_tokens', 'tokens'),
                                 'step': ('step', 'global_step', 'optimizer_step'),
                                 'elapsed_s': ('elapsed_s', 'elapsed_seconds')}
                    axes.update(name for name,keys in axis_keys.items() if any(isinstance(item.get(key),(int,float)) and not isinstance(item.get(key),bool) and math.isfinite(item[key]) for key in keys))
                    x_keys = {'tokens': ('tokens_seen', 'total_tokens', 'global_tokens', 'tokens'),
                              'step': ('step', 'global_step', 'optimizer_step'),
                              'elapsed_s': ('elapsed_s', 'elapsed_seconds')}.get(axis, ())
                    x = next((item[k] for k in x_keys if isinstance(item.get(k), (int, float))), None)
                    tokens = next((item[k] for k in axis_keys['tokens']
                                   if isinstance(item.get(k), (int, float)) and not isinstance(item[k], bool)
                                   and math.isfinite(item[k])), None)
                    excluded = {key for keys in axis_keys.values() for key in keys} | {
                        'time', 'timestamp', 'rank', 'epoch', 'data_step', 'parameter_count',
                        'num_parameters', 'num_params', 'total_params', 'n_params',
                        'total_parameters', 'trainable_parameters'}
                    window_started = False
                    for key, value in values.items():
                        if key in excluded: continue
                        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value): continue
                        name = key
                        if key in {'perplexity', 'ppl', 'loss'}:
                            prefix = 'val' if event in {'validation', 'val', 'eval', 'evaluation'} else 'train' if event in {'train', 'training'} else None
                            if prefix: name = prefix + '_' + ('ppl' if key in {'perplexity', 'ppl'} else key)
                        if layer_axis and not window_started and event in DIAGNOSTIC_EVENTS and DETAIL.match(name):
                            latest_layer_values, latest_layer_tokens = values, tokens
                            latest_layer_source, latest_layer_event, window_started = source_index, event, True
                        if tokens is not None:
                            positions = available.setdefault(name, set())
                            if len(positions) < 2: positions.add(tokens)
                            samples = metric_values.setdefault(name, set())
                            if len(samples) < 2: samples.add(value)
                        if name == metric and isinstance(x, (int, float)) and math.isfinite(x):
                            step = next((item[k] for k in axis_keys['step'] if finite(item.get(k))), None)
                            points.append({'x': x, 'y': value, '_tokens': tokens, '_step': step})
        except (OSError, AgentError) as exc:
            warnings.append(str(exc))
        if layer_axis:
            window_ticks, selected_ticks = set(), set()
            for name, value in latest_layer_values.items():
                detail = DETAIL.match(name)
                if not detail or not finite(value): continue
                tick = (int(detail.group(2)), int(detail.group(3)))
                window_ticks.add(tick)
                if ALIASES.get(detail.group(4), detail.group(4)) in layer_fields:
                    selected_ticks.add(tick)
                    records.append({'source_index': latest_layer_source, 'event': latest_layer_event,
                                    'metric': name, 'value': value, 'tokens': latest_layer_tokens})
            points, _ = layer_curve(records, metric, axis)
            snapshot_tokens = latest_layer_tokens
            if axis == 'layer':
                missing_layers = {layer for layer, _ in window_ticks - selected_ticks}
                points = [point for point in points if point['x'] not in missing_layers]
            if points: axes.add(axis)
        else:
            snapshot_tokens = None
            unique = {}
            for point in points:
                key = (('tokens', point['_tokens']) if (history or len(attempts) > 1) and finite(point['_tokens']) else
                       ('step', point['_step']) if step_boundaries and finite(point['_step']) else ('axis', point['x']))
                unique.pop(key, None)
                unique[key] = {'x': point['x'], 'y': point['y']}
            points = list(unique.values())
        if not elapsed_reliable:
            axes.discard('elapsed_s')
            if axis == 'elapsed_s': points = []
        result[run['id']] = {'snapshot_tokens': snapshot_tokens, 'points': points, 'metrics': sorted(name for name, positions in available.items() if len(positions) > 1 and len(metric_values[name]) > 1), 'axes': sorted(axes), 'warnings': warnings}
    return result

def list_directory(payload):
    path=directory(payload['path'])
    entries=[]
    for child in sorted(path.iterdir(),key=lambda x:x.name.lower()):
        try:
            if child.is_dir():
                entries.append(dict(name=child.name,path=str(child),can_enter=True,is_symlink=child.is_symlink()))
        except PermissionError:
            pass
    return dict(path=str(path),parent=str(path.parent),entries=entries)

def inspect_files(payload):
    path=directory(payload['path'])
    return {'files':[{'name':p.name,'size':p.stat().st_size} for p in sorted(path.iterdir()) if p.name in ALLOWED and p.is_file() and not p.is_symlink()]}

def read_file(payload):
    root=directory(payload['path']);name=payload['name']
    if name not in ALLOWED:
        raise AgentError('FILE_NOT_ALLOWED','只能读取实验日志、指标和参数文件')
    path=root/name
    if path.is_symlink() or not path.is_file():
        raise AgentError('FILE_MISSING','文件不存在或是符号链接')
    if name == 'matrix.json' and path.stat().st_size > MATRIX_FILE_LIMIT:
        raise AgentError('FILE_NOT_ALLOWED', 'matrix.json 超过 2 MiB')
    offset=max(0,int(payload.get('offset',0)));limit=min(32*1024*1024,max(1,int(payload.get('limit',32*1024*1024))))
    with path.open('rb') as stream:
        if payload.get('tail'):
            offset=max(0,path.stat().st_size-limit)
            stream.seek(offset)
            if offset:stream.readline();offset=stream.tell()
        stream.seek(offset);data=stream.read(limit)
    return dict(content=data.decode('utf-8',errors='replace'),offset=offset,next_offset=offset+len(data),size=path.stat().st_size)

def file_manifest(payload):
    result=inspect_files(payload)
    root=directory(payload['path'])
    checkpoint=root/'latest.pt'
    if payload.get('checkpoint') and checkpoint.is_file() and not checkpoint.is_symlink():
        result['files'].append({'name':'latest.pt','size':checkpoint.stat().st_size})
    for item in result['files']:
        stat = (root/item['name']).stat()
        item.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns, inode=stat.st_ino)
    return result

def read_file_chunk(payload):
    import base64
    root=directory(payload['path']);name=payload['name']
    if name not in ALLOWED or (root/name).is_symlink():raise AgentError('FILE_NOT_ALLOWED','不允许读取此文件')
    path=root/name
    before=path.stat()
    if name == 'matrix.json' and before.st_size > MATRIX_FILE_LIMIT:
        raise AgentError('FILE_NOT_ALLOWED', 'matrix.json 超过 2 MiB')
    snapshot = payload.get('snapshot_size')
    append_only = name in {'metrics.jsonl', 'train.log', 'launch.log'} and snapshot is not None
    def unchanged(stat):
        if append_only:
            return stat.st_ino == payload.get('inode') and stat.st_size >= snapshot
        return payload.get('mtime_ns') is None or stat.st_mtime_ns == payload['mtime_ns']
    if not unchanged(before): raise AgentError('FILE_CHANGED','文件发生变化，请重新同步')
    offset = max(0, int(payload.get('offset', 0)))
    length = min(1024*1024, max(1, int(payload.get('length', 1024*1024))))
    if append_only: length = min(length, max(0, snapshot - offset))
    with path.open('rb') as stream:
        stream.seek(offset)
        data=stream.read(length)
    after = path.stat()
    if not unchanged(after) or after.st_ino != before.st_ino or (not append_only and after.st_mtime_ns != before.st_mtime_ns):
        raise AgentError('FILE_CHANGED','文件发生变化，请重新同步')
    return {'data':base64.b64encode(data).decode()}


def sync_files(payload):
    """One bounded compressed snapshot, including verified append-only deltas."""
    import base64
    import gzip
    import hashlib
    root = directory(payload['path'])
    manifest = file_manifest(payload)['files']
    cached = payload.get('cached', {})
    contents = {}
    budget = 32 * 1024 * 1024
    for entry in manifest:
        name = entry['name']
        if name == 'latest.pt': continue
        if name == 'matrix.json' and entry['size'] > MATRIX_FILE_LIMIT: continue
        previous = cached.get(name, {})
        if previous.get('manifest') == entry: continue
        path = root / name
        offset = 0
        with path.open('rb') as stream:
            opened = os.fstat(stream.fileno())
            if name == 'run.json':
                entry.update(size=opened.st_size, mtime_ns=opened.st_mtime_ns, inode=opened.st_ino)
            old_size = previous.get('size', 0)
            if (name in {'metrics.jsonl', 'train.log', 'launch.log'} and
                    previous.get('manifest', {}).get('inode') == entry['inode'] and
                    0 < old_size <= entry['size']):
                digest = hashlib.sha256()
                remaining = old_size
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk: break
                    digest.update(chunk)
                    remaining -= len(chunk)
                if not remaining and digest.hexdigest() == previous.get('sha256'):
                    offset = old_size
            length = entry['size'] - offset
            if length > budget: continue
            stream.seek(offset)
            data = stream.read(length)
            after = os.fstat(stream.fileno())
        append_only = name in {'metrics.jsonl', 'train.log', 'launch.log'}
        if (len(data) != length or after.st_ino != entry['inode'] or
                (append_only and after.st_size < entry['size']) or
                (not append_only and after.st_mtime_ns != entry['mtime_ns'])):
            raise AgentError('FILE_CHANGED', '文件发生变化，请重新同步')
        if name == 'run.json': json.loads(data.decode('utf-8'))
        contents[name] = {'offset': offset, 'data': base64.b64encode(data).decode('ascii')}
        budget -= length
    encoded = json.dumps(contents, separators=(',', ':')).encode('utf-8')
    return {'files': manifest, 'after': file_manifest(payload)['files'],
            'data': base64.b64encode(gzip.compress(encoded)).decode('ascii')}
