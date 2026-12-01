"""Resolve declared Matrix cells against recent local scheduler observations."""
import json
import math
import re
import time
from collections import defaultdict

from ..db import read_document, scheduler_states
from .matrix_local import machine_source, workspaces

SCHEDULER_MAX_AGE = 120
SLOT_MAX_AGE = 120
ACTIVITY_KEY = ('task', 'model', 'scale', 'param', 'split', 'seed', 'order', 'lr', 'machine', 'run_id')


def merge_bindings(rows, warnings):
    grouped = defaultdict(list)
    for row in rows:
        grouped[tuple(row.get(k) for k in ACTIVITY_KEY)].append(row)
    result = []
    for key, sources in grouped.items():
        binding = {k: v for k, v in zip(ACTIVITY_KEY, key) if v is not None}
        lanes = {tuple(s[k] for k in ('lane', 'marker', 'position')) for s in sources if s.get('lane')}
        if len(lanes) > 1:
            binding['slot'] = 'current'
            warnings.append(f'{binding["machine"]}/{binding["run_id"]}: 分组标记冲突，已留为未知')
            result.append(binding)
            continue
        if lanes:
            binding.update(zip(('lane', 'marker', 'position'), lanes.pop()))
        slots = [s for s in sources if s.get('slot')]
        if slots:
            latest = max(s.get('observed_at') or 0 for s in slots)
            active = {s['slot'] for s in slots if (s.get('observed_at') or 0) == latest}
            if len(active) == 1:
                binding['slot'] = active.pop()
                if latest:
                    binding['observed_at'] = latest
            else:
                # Preserve the grouped identity, but never promote this ambiguous slot to running.
                binding['slot'] = 'current'
                warnings.append(f'{binding["machine"]}/{binding["run_id"]}: 子实验状态冲突，已留为未知')
        result.append(binding)
    return result


def machine_samples(config, bindings, warnings, store=None):
    machines = workspaces(config,store,warnings)
    ids = defaultdict(set)
    for row in bindings:
        ids[row['machine']].add(row['run_id'])
    samples = {}
    for name, targets in ids.items():
        profile = machines.get(name)
        if profile is None:
            continue
        expected,readable = machine_source(profile,store,warnings)
        if expected is None:
            continue
        identity = [str(profile.data_dir.resolve()), expected]
        try:
            heartbeat, states = scheduler_states(profile.data_dir / 'app.sqlite3', targets) if readable else ({},{})
        except (OSError, TypeError, ValueError) as exc:
            warnings.append(f'{name}: {str(exc)[:240]}')
            heartbeat, states = {}, {}
        if heartbeat.get('source') != expected:
            heartbeat, states = {}, {}
        samples[name] = profile, identity, heartbeat, states
    return samples


def scheduler_run(heartbeat, states, run_id, now):
    value = states.get(run_id)
    run = value if isinstance(value, dict) else {'status':value}
    checked = heartbeat.get('checked_at')
    fresh = bool(heartbeat.get('connected') and checked is not None and 0 <= now - checked <= SCHEDULER_MAX_AGE)
    return run, checked, fresh


def active_lanes(bindings, samples, now, warnings):
    grouped = defaultdict(list)
    for row in bindings:
        sample = samples.get(row['machine'])
        if not row.get('lane') or not sample:
            continue
        _, _, heartbeat, states = sample
        run, _, fresh = scheduler_run(heartbeat, states, row['run_id'], now)
        if fresh and run['status'] == 'running':
            grouped[(row['machine'],row['run_id'])].append(row)
    lanes = {}
    for (machine, run_id), rows in grouped.items():
        try:
            from .matrix_lanes import live_slots
            profile, _, heartbeat, states = samples[machine]
            record = read_document(profile.data_dir / 'app.sqlite3', 'runs', run_id, timeout=.05)
            parent, _, _ = scheduler_run(heartbeat, states, run_id, now)
            if (record and record.get('ssh_alias', heartbeat['source']['ssh_alias']) == heartbeat['source']['ssh_alias']
                    and (not parent.get('attempt_id') or parent['attempt_id'] == record.get('attempt_id'))):
                lanes[machine, run_id] = live_slots(profile, run_id, record, rows)
        except Exception as exc:
            warnings.append(f'{machine}/{run_id}: {str(exc)[:240]}')
    return lanes


def score_key(row, machine, run_id):
    return (machine,run_id,*(row.get(k) for k in ('task','model','scale','param','split','seed','order','lr')))


def imported_scores(catalog, samples, scored):
    # These legacy source identifiers contain the managed run but omit the attempt.
    # They can identify an attempt only for a run whose registered history has exactly one.
    wanted = {score_key(r,r['machine'],r['run_id']) for r in catalog['activity'] if r.get('lr')}
    verified = {}
    for record in catalog['records']:
        source = record['source']
        sweep = re.fullmatch(r'([^/ ,]+)/([^/ ,]+)/results\.json \(lr=([0-9.eE+\-]+)\)', source)
        lane = re.fullmatch(r'([^/ ,]+)/([^/ ,]+) · [^,]+', source)
        if not (sweep or lane) or 'AA' not in record['metrics']:
            continue
        if sweep:
            try:
                if not math.isclose(float(sweep[3]),record['lr'],rel_tol=1e-12):
                    continue
            except ValueError:
                continue
        machine, run_id = (sweep or lane).group(1,2)
        key = score_key(record,machine,run_id)
        if key not in wanted or key in scored or machine not in samples:
            continue
        if (machine,run_id) not in verified:
            profile, _, hb, states = samples[machine]
            native, _, _ = scheduler_run(hb,states,run_id,time.time())
            if not native.get('attempt_id'):
                continue
            try:
                run = read_document(profile.data_dir/'app.sqlite3','runs',run_id,timeout=.05) or {}
            except (OSError,ValueError):
                continue
            attempts = run.get('attempts') or []
            attempt = native.get('attempt_id')
            verified[machine,run_id] = attempt if (attempt and len(attempts)==1 and
                (attempts[0].get('attempt_id') or attempts[0].get('id'))==attempt==run.get('attempt_id')
                and run.get('ssh_alias')==(hb.get('source') or {}).get('ssh_alias',run.get('ssh_alias'))) else None
        if verified[machine,run_id]:
            scored[key] = verified[machine,run_id]


def last_status(row, parent, checked, fresh, marker, previous, now):
    attempt = parent.get('attempt_id')
    sample_at = checked
    previous_time = previous.get('sample_at', previous.get('checked_at', 0))
    if marker == 'scored' and checked is not None and (checked >= previous_time or previous.get('attempt') == attempt):
        return dict(status='completed', checked_at=max(checked,previous_time),
                    sample_at=max(checked,previous_time),attempt=attempt), not fresh
    if checked is None or checked < previous_time:
        return previous, True
    if parent.get('status') and previous.get('attempt') != attempt:
        previous = {'attempt':attempt, 'sample_at':sample_at}
    status = {'starting':'queued', 'paused':'stopped'}.get(parent.get('status'), parent.get('status'))
    stale = not fresh
    if status == 'running' and (row.get('slot') or row.get('lane')):
        if marker in ('current', 'waiting', 'past'):
            status = {'current':'running', 'waiting':'queued', 'past':'completed'}[marker]
        else:
            observed = row.get('observed_at') or 0
            # Timestamps from a previous attempt or earlier phase of the same lane cannot replace newer proof.
            if (row.get('slot') and observed and (parent.get('started_at') or 0) <= observed <= now
                    and observed >= previous.get('checked_at', 0)):
                status = 'running' if row['slot'] == 'current' else 'queued'
                checked = observed
                stale = stale or now - observed > SLOT_MAX_AGE
            else:
                status = None
    if status in ('running','queued','failed','stopped','completed') and checked is not None:
        return dict(status=status, checked_at=checked, sample_at=sample_at, attempt=attempt), stale
    return previous, True


def resolve_activity(catalog, config, store=None, scored=None):
    bindings = catalog.get('activity', [])
    if not bindings:
        return catalog
    warnings = list(catalog.get('warnings', []))
    samples = machine_samples(config, bindings, warnings, store)
    scored = {} if scored is None else scored
    imported_scores(catalog, samples, scored)
    now = time.time()
    lanes = active_lanes(bindings, samples, now, warnings)
    out = []
    # Merge against the most recent persisted states while holding only a local store lock.
    from contextlib import nullcontext
    with store.lock if store else nullcontext():
        cache = (store.get('system','matrix_confirmed') or {}) if store else {}
        changed = False
        for item in bindings:
            row = {k:v for k,v in item.items() if k not in ('status', 'checked_at', 'stale')}
            machine, run_id = row['machine'], row['run_id']
            if machine in samples:
                _, source, heartbeat, states = samples[machine]
                scope = [source, *(row.get(k) for k in ACTIVITY_KEY), row.get('lane'), row.get('marker'), row.get('position')]
                key = json.dumps(scope, sort_keys=True, separators=(',', ':'))
                previous = cache.get(key, {})
                parent, checked, fresh = scheduler_run(heartbeat, states, run_id, now)
                marker = lanes.get((machine,run_id), {}).get(row.get('marker'))
                score = score_key(row,machine,run_id)
                if score in scored and scored[score] == parent.get('attempt_id'):
                    marker = 'scored'
                state, stale = last_status(row, parent, checked, fresh, marker, previous, now)
                if state != previous:
                    cache[key] = state
                    changed = True
            else:
                state, stale = {}, True
            row['status'] = state.get('status','unknown')
            if state.get('status'):
                row.update(checked_at=state['checked_at'], stale=stale)
            out.append(row)
        if store and changed:
            store.put('system', 'matrix_confirmed', cache)
    result = {**catalog, 'activity':out}
    if warnings:
        result['warnings'] = warnings
    return result
