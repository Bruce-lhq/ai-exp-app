"""Universal progress & ETA extraction: explicit progress.json + zero-config log parsing."""
import json
import math
import re
import time
from pathlib import Path
from stat import S_ISREG

ACTIVE_STATUSES = {'starting', 'running', 'stopping', 'external_running'}
PROGRESS_FILE_LIMIT = 65536
LOG_TAIL_BYTES = 16384

ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
TQDM_RE = re.compile(
    r'(?:(?P<desc>[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\-\s.\u4e00-\u9fff]{0,24}?):\s*)?'
    r'(?P<pct>\d{1,3})%\|[^|\r\n]*\|\s*'
    r'(?P<done>\d+(?:\.\d+)?)\s*/\s*(?P<total>\d+(?:\.\d+)?)\s*'
    r'\[(?P<elapsed>[\d:]+)<(?P<rem>[\d:]+|\?)'
)
ETA_RE = re.compile(
    r'(?:^|[\s,|;(\[])(?:eta|remaining)\s*[:=]?\s*'
    r'(?P<val>(?:\d+:)?\d{1,2}:\d{2}|(?:\d+(?:\.\d+)?\s*[hms]\s*)+)',
    re.IGNORECASE,
)
COUNTER_RE = re.compile(
    r'\b(?P<unit>step|steps|epoch|epochs|iter|iteration|batch|task|stage|sample|samples)\s*[:=#]?\s*'
    r'(?P<done>\d+)\s*/\s*(?P<total>\d+)\b',
    re.IGNORECASE,
)
STAGE_STEP_RE = re.compile(
    r'stage\s*=\s*(?P<stage>\d+)(?:\((?P<name>[^,)\r\n]+),\s*n\s*=\s*(?P<n>\d+)\))?'
    r'.*?\bstep\s*=\s*(?P<step>\d+)\b'
    r'.*?\belapsed\s*=\s*(?P<elapsed>\d+(?:\.\d+)?)s\b',
    re.IGNORECASE,
)
BS_RE = re.compile(r'\b(?:effective_batch|batch_size|bs)\s*=\s*(\d+)\b', re.IGNORECASE)
UNIT_NORMALIZE = {
    'step': 'step', 'steps': 'step',
    'epoch': 'epoch', 'epochs': 'epoch',
    'iter': 'iter', 'iteration': 'iter',
    'batch': 'batch',
    'task': 'task',
    'stage': 'stage',
    'sample': 'sample', 'samples': 'sample',
}


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _fmt_num(value):
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return str(int(value))
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def _parse_clock(text):
    if not text or '?' in text:
        return None
    parts = text.strip().split(':')
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return float(total)


def _parse_duration(text):
    clock = _parse_clock(text)
    if clock is not None:
        return clock
    total = 0.0
    matched = False
    for num, unit in re.findall(r'(\d+(?:\.\d+)?)\s*([hms])', text.lower()):
        matched = True
        v = float(num)
        if unit == 'h':
            total += v * 3600.0
        elif unit == 'm':
            total += v * 60.0
        elif unit == 's':
            total += v
    return total if matched and math.isfinite(total) else None


def _tail(path, limit=LOG_TAIL_BYTES):
    with path.open('rb') as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - limit))
        return stream.read(limit).decode('utf-8', errors='replace')


def protocol_progress(run):
    """Layer 1: Universal explicit progress contract via {run_dir}/progress.json."""
    if run.get('status') not in ACTIVE_STATUSES:
        return {}
    remote_path = run.get('remote_path')
    if not remote_path:
        return {}
    path = Path(remote_path) / 'progress.json'
    try:
        st = path.lstat()
        if not S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > PROGRESS_FILE_LIMIT:
            return {}
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}

    run_attempt = run.get('attempt_id')
    file_attempt = data.get('attempt_id')
    started = run.get('attempt_started_at')
    if file_attempt is not None and run_attempt is not None and file_attempt != run_attempt:
        return {}
    if file_attempt is None and _finite(started) and st.st_mtime < started - 1.0:
        return {}

    updated_at = data.get('updated_at')
    observed_at = float(updated_at) if _finite(updated_at) and updated_at > 0 else float(st.st_mtime)
    scope = 'phase' if data.get('scope') == 'phase' else 'run'
    finished = bool(data.get('finished'))
    label = data.get('label') if isinstance(data.get('label'), str) and data.get('label').strip() else None

    elapsed = data.get('elapsed_s')
    if not (_finite(elapsed) and elapsed > 0):
        elapsed = (observed_at - started) if (_finite(started) and observed_at > started) else None

    eta_seconds = None
    progress = label

    # Case A: explicit eta_seconds / remaining_seconds
    direct_eta = data.get('eta_seconds', data.get('remaining_seconds'))
    if _finite(direct_eta) and direct_eta >= 0:
        eta_seconds = float(direct_eta)

    # Case B: weighted multi-stage progress
    stages = data.get('stages')
    if isinstance(stages, list) and stages:
        total_w = 0.0
        done_w = 0.0
        active_desc = None
        valid_stages = 0
        for idx, item in enumerate(stages, 1):
            if not isinstance(item, dict):
                continue
            w = item.get('weight', 1.0)
            if not (_finite(w) and w > 0):
                continue
            frac = None
            s_done = item.get('done', item.get('completed'))
            s_total = item.get('total')
            if _finite(item.get('fraction')) and 0 <= item['fraction'] <= 1:
                frac = float(item['fraction'])
            elif _finite(s_done) and _finite(s_total) and s_total > 0 and s_done >= 0:
                frac = min(1.0, float(s_done) / float(s_total))
            if frac is None:
                continue
            valid_stages += 1
            total_w += float(w)
            done_w += float(w) * frac
            if active_desc is None and frac < 1.0:
                name = item.get('name')
                prefix = f'阶段 {idx}/{len(stages)}'
                if isinstance(name, str) and name.strip():
                    prefix += f' · {name.strip()}'
                if _finite(s_done) and _finite(s_total) and s_total > 0:
                    prefix += f' {_fmt_num(s_done)}/{_fmt_num(s_total)}'
                active_desc = prefix
        if valid_stages > 0 and total_w > 0:
            overall = done_w / total_w
            if not progress:
                progress = active_desc or f'{round(overall * 100)}%'
            if overall >= 1.0:
                finished = True
                eta_seconds = None
            elif eta_seconds is None and overall > 0 and elapsed is not None and elapsed > 0:
                eta_seconds = elapsed * (1.0 - overall) / overall

    # Case C: done/total or fraction
    done = data.get('done', data.get('completed'))
    total = data.get('total')
    unit = data.get('unit') if isinstance(data.get('unit'), str) and data.get('unit').strip() else ''
    frac = None
    if _finite(done) and _finite(total) and total > 0 and done >= 0:
        frac = min(1.0, float(done) / float(total))
        if not progress:
            progress = f'{unit} {_fmt_num(done)}/{_fmt_num(total)}'.strip()
    elif _finite(data.get('fraction')) and 0 <= data['fraction'] <= 1:
        frac = float(data['fraction'])
        if not progress:
            progress = f'{round(frac * 100)}%'

    if frac is not None:
        if frac >= 1.0:
            finished = True
            eta_seconds = None
        elif eta_seconds is None and frac > 0:
            rate = data.get('rate')
            if _finite(rate) and rate > 0 and _finite(done) and _finite(total) and total > done:
                eta_seconds = float(total - done) / float(rate)
            elif elapsed is not None and elapsed > 0:
                eta_seconds = elapsed * (1.0 - frac) / frac

    if eta_seconds is None and not finished and not progress:
        return {}

    estimate = {
        'eta_seconds': round(eta_seconds, 2) if _finite(eta_seconds) else None,
        'observed_at': observed_at,
        'scope': scope,
        'source': 'protocol',
        'finished': finished,
    }
    result = {'progress_timing': {'estimate': estimate}}
    if progress:
        result['progress'] = progress
    return result


def read_stage_milestones(run):
    """Extract completed stage elapsed timestamps from candidate-plan.json / plan.json + stage-K.pt.

    Works for both running and completed runs so completed runs serve as exact milestone references.
    """
    remote_path = run.get('remote_path')
    if not remote_path:
        return None
    root = Path(remote_path)
    plan = None
    for name in ('candidate-plan.json', 'plan.json'):
        p = root / name
        try:
            st = p.lstat()
            if S_ISREG(st.st_mode) and 0 < st.st_size <= 256 * 1024:
                data = json.loads(p.read_bytes())
                if isinstance(data, dict):
                    plan = data
                    break
        except (OSError, ValueError):
            continue
    if not plan:
        return None
    tasks = plan.get('stage_tasks') or plan.get('stages') or plan.get('order')
    if not isinstance(tasks, list) or not tasks or not all(isinstance(t, str) and t for t in tasks):
        return None
    total_stages = len(tasks)
    started = run.get('attempt_started_at')
    mtimes = {}
    for idx in range(0, total_stages + 1):
        ckpt = root / f'stage-{idx}.pt'
        try:
            st = ckpt.lstat()
            if not S_ISREG(st.st_mode):
                continue
            if _finite(started) and st.st_mtime < started - 1.0:
                continue
            mtimes[idx] = float(st.st_mtime)
        except OSError:
            continue
    completed = max((i for i in mtimes if 1 <= i <= total_stages), default=0)
    if completed == 0:
        return None
    t_start = mtimes.get(0) if 0 in mtimes else (float(started) if _finite(started) else None)
    if t_start is None:
        return None
    elapsed_at = {
        str(i): round(mtimes[i] - t_start, 2)
        for i in sorted(mtimes)
        if 1 <= i <= total_stages and mtimes[i] > t_start
    }
    if not elapsed_at:
        return None
    return {
        'completed': completed,
        'total': total_stages,
        'elapsed_at_stage': elapsed_at,
        'last_at': mtimes[completed],
        'tasks': tasks,
        'epochs': plan.get('epochs') if isinstance(plan.get('epochs'), dict) else {},
        't_start': t_start,
    }


def stage_plan_progress(run):
    """Generic multi-stage checkpoint progress from candidate-plan.json / plan.json + stage-K.pt."""
    if run.get('status') not in ACTIVE_STATUSES:
        return {}
    ms = read_stage_milestones(run)
    if not ms:
        return {}
    tasks = ms['tasks']
    total_stages = ms['total']
    completed = ms['completed']
    t_last = ms['last_at']
    t_start = ms['t_start']
    compact_ms = {
        'completed': completed,
        'total': total_stages,
        'elapsed_at_stage': ms['elapsed_at_stage'],
        'last_at': t_last,
    }

    if completed >= total_stages:
        return {
            'progress': f'阶段 {total_stages}/{total_stages}',
            'milestones': compact_ms,
            'progress_timing': {
                'milestones': compact_ms,
                'estimate': {
                    'eta_seconds': None,
                    'observed_at': t_last,
                    'scope': 'run',
                    'source': 'protocol',
                    'finished': True,
                }
            },
        }

    epochs_map = ms['epochs']
    weights = []
    for t in tasks:
        w = epochs_map.get(t, 1.0)
        weights.append(float(w) if _finite(w) and w > 0 else 1.0)
    if t_last <= t_start:
        return {}

    done_weight = sum(weights[:completed])
    rem_weight = sum(weights[completed:])
    if done_weight <= 0 or rem_weight <= 0:
        return {}

    sec_per_unit = (t_last - t_start) / done_weight
    eta_from_last = rem_weight * sec_per_unit
    cur_task = tasks[completed]
    return {
        'progress': f'阶段 {completed + 1}/{total_stages} · {cur_task}',
        'milestones': compact_ms,
        'progress_timing': {
            'milestones': compact_ms,
            'estimate': {
                'eta_seconds': round(eta_from_last, 2),
                'observed_at': t_last,
                'scope': 'run',
                'source': 'metrics',
                'finished': False,
            }
        },
    }


def _batch_size_hint(run, cleaned_log):
    params = run.get('parameters') or {}
    if isinstance(params, dict) and isinstance(params.get('training'), dict):
        params = params['training']
    if isinstance(params, dict):
        for k in ('effective_batch', 'batch_size', 'bs', 'train_batch_size'):
            v = params.get(k)
            if _finite(v) and v > 0:
                return int(v)
    remote_path = run.get('remote_path')
    if remote_path:
        try:
            args = json.loads((Path(remote_path) / 'args.json').read_text())
            if isinstance(args, dict):
                for k in ('effective_batch', 'batch_size', 'bs', 'train_batch_size'):
                    v = args.get(k)
                    if _finite(v) and v > 0:
                        return int(v)
        except (OSError, ValueError):
            pass
    m = BS_RE.search(cleaned_log)
    if m:
        v = int(m.group(1))
        if v > 0:
            return v
    return None


def log_progress(run):
    """Layer 3: Zero-config universal log parser for tqdm/rich bars, ETA, and step/epoch counters."""
    if run.get('status') not in ACTIVE_STATUSES:
        return {}
    remote_path = run.get('remote_path')
    attempt_dir = run.get('attempt_dir')
    started = run.get('attempt_started_at')

    candidates = []
    if attempt_dir:
        candidates.append((Path(attempt_dir) / 'launch.log', True))
    if remote_path:
        root = Path(remote_path)
        candidates.append((root / 'train.log', False))
        candidates.append((root / 'launch.log', False))

    log_path = None
    stamp = None
    for path, is_attempt_scoped in candidates:
        try:
            st = path.lstat()
            if not S_ISREG(st.st_mode) or st.st_size <= 0:
                continue
            if not is_attempt_scoped and _finite(started) and st.st_mtime < started - 1.0:
                continue
            log_path = path
            stamp = st
            break
        except OSError:
            continue
    if log_path is None or stamp is None:
        return {}

    try:
        raw = _tail(log_path, LOG_TAIL_BYTES)
    except OSError:
        return {}

    cleaned = ANSI_RE.sub('', raw)
    # Respect terminal carriage-return overwrites: on each newline-delimited line,
    # keep only the final non-empty \r frame so a finished bar (100% 291/291) never
    # falls back to an earlier in-progress frame (55% 159/291) of the same bar.
    segments = []
    for raw_line in cleaned.split('\n'):
        frames = [f.strip() for f in raw_line.split('\r') if f.strip()]
        if frames:
            segments.append(frames[-1])
    segments = segments[-48:]
    if not segments:
        return {}

    observed_at = float(stamp.st_mtime)
    now = time.time()
    finished_bars = set()

    # Scan from newest line backwards
    for line in reversed(segments):
        # 1. tqdm / progress bar
        matches = list(TQDM_RE.finditer(line))
        if matches:
            m = matches[-1]
            done = float(m.group('done'))
            total = float(m.group('total'))
            if total <= 0 or done < 0 or done > total:
                continue
            desc = (m.group('desc') or '').strip()
            bar_key = (desc, total)
            if done >= total:
                finished_bars.add(bar_key)
                continue
            if bar_key in finished_bars:
                continue
            progress = f'{desc} {_fmt_num(done)}/{_fmt_num(total)}'.strip()
            eta_seconds = _parse_clock(m.group('rem'))
            if eta_seconds is None and done > 0:
                elapsed_bar = _parse_clock(m.group('elapsed'))
                if elapsed_bar is not None and elapsed_bar > 0:
                    eta_seconds = elapsed_bar * (total - done) / done
            if eta_seconds is not None:
                if now - observed_at > max(120.0, eta_seconds + 60.0):
                    return {}
                return {
                    'progress': progress,
                    'progress_timing': {
                        'estimate': {
                            'eta_seconds': round(eta_seconds, 2),
                            'observed_at': observed_at,
                            'scope': 'phase',
                            'source': 'log',
                        }
                    },
                }

        # 2. Explicit ETA / remaining in log line
        eta_match = ETA_RE.search(line)
        if eta_match:
            eta_seconds = _parse_duration(eta_match.group('val'))
            if eta_seconds is not None and eta_seconds >= 0:
                if now - observed_at > max(120.0, eta_seconds + 60.0):
                    return {}
                progress = None
                cm = COUNTER_RE.search(line)
                if cm:
                    u = UNIT_NORMALIZE.get(cm.group('unit').lower(), cm.group('unit').lower())
                    d, t = int(cm.group('done')), int(cm.group('total'))
                    if 0 <= d <= t and t > 0:
                        progress = f'{u} {d}/{t}'
                out = {
                    'progress_timing': {
                        'estimate': {
                            'eta_seconds': round(eta_seconds, 2),
                            'observed_at': observed_at,
                            'scope': 'phase',
                            'source': 'log',
                        }
                    }
                }
                if progress:
                    out['progress'] = progress
                return out

        # 3. Generic step / epoch / iter / task X/Y counter
        cm = COUNTER_RE.search(line)
        if cm:
            u = UNIT_NORMALIZE.get(cm.group('unit').lower(), cm.group('unit').lower())
            d, t = int(cm.group('done')), int(cm.group('total'))
            if 0 < d < t and t > 1:
                eta_seconds = None
                if _finite(started) and observed_at > started:
                    elapsed = observed_at - started
                    if elapsed > 0:
                        eta_seconds = round(elapsed * (t - d) / d, 2)
                if eta_seconds is not None:
                    if now - observed_at > max(120.0, eta_seconds + 60.0):
                        return {}
                    return {
                        'progress': f'{u} {d}/{t}',
                        'progress_timing': {
                            'estimate': {
                                'eta_seconds': eta_seconds,
                                'observed_at': observed_at,
                                'scope': 'phase',
                                'source': 'log',
                            }
                        },
                    }

        # 4. Generic stage=K(name, n=N) step=S ... elapsed=Es (infer stage total steps from batch size)
        sm = STAGE_STEP_RE.search(line)
        if sm and sm.group('n'):
            n_samples = int(sm.group('n'))
            step = int(sm.group('step'))
            elapsed_s = float(sm.group('elapsed'))
            bs = _batch_size_hint(run, cleaned)
            if bs and n_samples > 0 and step > 0 and elapsed_s > 0:
                total_steps = math.ceil(n_samples / bs)
                if step < total_steps:
                    eta_seconds = round(elapsed_s * (total_steps - step) / step, 2)
                    if now - observed_at > max(120.0, eta_seconds + 60.0):
                        return {}
                    stage_idx = sm.group('stage')
                    stage_name = (sm.group('name') or '').strip()
                    label = f'stage {stage_idx}({stage_name}) {step}/{total_steps}' if stage_name else f'stage {stage_idx} {step}/{total_steps}'
                    return {
                        'progress': label,
                        'progress_timing': {
                            'estimate': {
                                'eta_seconds': eta_seconds,
                                'observed_at': observed_at,
                                'scope': 'phase',
                                'source': 'log',
                            }
                        },
                    }

    return {}
