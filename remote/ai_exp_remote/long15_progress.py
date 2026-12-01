"""Estimate Long-15 training and final evaluation from atomically completed artifacts."""
import json
import math
import os
from pathlib import Path
from stat import S_ISREG
from statistics import median


def long15_progress(run):
    params = run.get('parameters') or {}
    params = params.get('training', params)
    order_name = params.get('order')
    snapshot = (run.get('snapshot') or {}).get('path')
    started = run.get('attempt_started_at')
    if (order_name not in ('order4', 'order6') or not snapshot or
            not isinstance(started, (float, int)) or not math.isfinite(started)):
        return {}
    root = Path(run['remote_path'])
    source = Path(snapshot)
    if not (source / 'run15.py').is_file():
        return {}
    try:
        spec = source / 'main-sample.json'
        if spec.is_symlink() or spec.stat().st_size > 2 * 1024 * 1024:
            return {}
        plan = json.loads(spec.read_bytes())
        order = plan['public_' + order_name]
        if (not isinstance(order, list) or len(order) != 15 or len(set(order)) != 15 or
                not all(isinstance(t, str) and t.replace('-', '').isalnum() for t in order)):
            return {}
        sizes = [(plan['tasks'][t]['n_train'], plan['tasks'][t]['n_test']) for t in order]
        if not all(type(n) is int and n > 0 for pair in sizes for n in pair):
            return {}
        if params.get('smoke'):
            sizes = [(min(n, 2), min(m, 2)) for n, m in sizes]
        times = {}
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.name.endswith(('.pt', '.jsonl.gz')) or not entry.name.startswith(('adapter-', 'stage')):
                    continue
                stamp = entry.stat(follow_symlinks=False)
                if S_ISREG(stamp.st_mode) and stamp.st_mtime >= started:
                    times[entry.name] = stamp.st_mtime
    except (OSError, ValueError, KeyError, TypeError):
        return {}

    # Each of the first 14 stages trains one task and scores it once. Stage 15
    # scores all 15 tasks. Earlier single-task timings estimate their individual cost.
    train_cost, test_cost, clock = {}, {}, started
    trained = final_done = 0
    work = []
    for i, task in enumerate(order, 1):
        work.append(('train', task, f'adapter-{i:02d}.pt', sizes[i-1][0]))
        if i < len(order):
            work.append(('test', task, f'stage{i:02d}-{task}.jsonl.gz', sizes[i-1][1]))
    work.extend(('final', t, f'stage15-{t}.jsonl.gz', m) for t, (_, m) in zip(order, sizes))
    final_scales = []
    for ix, (kind, task, filename, count) in enumerate(work):
        done = times.get(filename)
        if done is None or done < clock:
            break
        duration = done - clock
        if kind == 'train':
            trained += 1
            train_cost[task] = (duration, count)
        elif kind == 'test':
            test_cost[task] = (duration, count)
        else:
            final_done += 1
            if task in test_cost and test_cost[task][0] > 0:
                final_scales.append(duration / test_cost[task][0])
        clock = done
    else:
        return {'progress': '训练 15/15 · 终测 15/15',
                'progress_timing': {'sequence': {'finished': True, 'finish_at': None}}}

    label = f'训练 {trained}/15'
    if trained == 15:
        label += f' · 终测 {final_done}/15'
    finish_at = None
    if train_cost and test_cost:
        # Weighted time per example prevents tiny CB and large MNLI splits from
        # counting equally. For final passes, prefer the same task's observed time.
        train_rate = sum(v for v, n in train_cost.values()) / sum(n for v, n in train_cost.values())
        test_rate = sum(v for v, n in test_cost.values()) / sum(n for v, n in test_cost.values())
        scale = median(final_scales) if final_scales else 1.
        budget = 0.
        for kind, task, _, n in work[ix:]:
            if kind == 'train':
                budget += train_rate * n
            elif kind == 'test':
                budget += test_rate * n
            else:
                budget += scale * test_cost.get(task, (test_rate * n, n))[0]
        if budget > 0:
            finish_at = clock + budget
    return {'progress': label, 'progress_timing': {'sequence': {'finished': False, 'finish_at': finish_at}}}
