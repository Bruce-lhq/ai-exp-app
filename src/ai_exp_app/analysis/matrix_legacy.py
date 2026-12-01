"""Incremental background reads of explicitly registered legacy result files."""
import asyncio
from collections import defaultdict
import json
import time

from ..client import Client
from ..platform_runtime import service_status
from .matrix_activity import machine_samples, scheduler_run
from .matrix_legacy_data import ADDRESS, check_extension, project

NAMES = {'posttrain-v2-sweep':('results.json',), 'posttrain-v2-lanes':('gpu-2.json','gpu-3.json')}
EMPTY = dict(records=[], defaults=[], activity=[])


def registry(config, projects=False):
    path = config.data_dir / 'matrix-sources.json'
    if not path.exists():
        return []
    with path.open('rb') as stream:
        data = stream.read(256*1024+1)
    if len(data) > 256*1024:
        raise ValueError('Matrix source registry exceeds 256 KiB')
    doc = json.loads(data)
    rows = doc['sources']
    if doc['version'] != 1 or not isinstance(rows,list) or len(rows) > 512:
        raise ValueError('Invalid Matrix source registry')
    seen = set()
    for r in rows:
        if (set(r) != {'machine','project_id','run_id','format'} or r['format'] not in NAMES or
                any(not isinstance(v,str) or not v for v in r.values()) or (r['machine'], r['run_id']) in seen):
            raise ValueError('Invalid or duplicate Matrix source')
        seen.add((r['machine'],r['run_id']))
    if projects:
        declarations = doc.get('projects',[])
        if not isinstance(declarations,list) or len(declarations)>128:
            raise ValueError('Invalid Matrix project registry')
        return declarations
    return rows


def identity(source, profile_identity, rows):
    # Catalog coordinates and exact remote source are part of the persisted result's identity.
    schema = sorted((json.dumps([r.get(k) for k in (*ADDRESS,'lr','lane','position','marker')]) for r in rows
                     if source['format'].endswith('lanes') or r.get('lr') is None))
    return json.dumps([source, profile_identity, schema], sort_keys=True)


def bound_sources(config, base, warnings, store=None, only_machine=None):
    import_rows = defaultdict(list)
    for row in base.get('activity',[]):
        if row['split']=='dev' and row['seed']==42:
            import_rows[row['machine'],row['run_id']].append(row)
    explicit = [s for s in registry(config) if only_machine is None or s['machine']==only_machine]
    registrations = {(s['machine'],s['run_id']):s for s in explicit}
    if store:
        from .matrix_groups import plans
        for source,_,key,_ in plans(config,registry(config,projects=True),explicit,store,warnings,only_machine):
            saved = store.get('matrix_queue',key) or {}
            if saved.get('rows'):
                identity_key=source['machine'],source['run_id']
                declared={r.get('marker'):r for r in saved['rows']}
                declared.update({r.get('marker'):r for r in import_rows[identity_key]})
                import_rows[identity_key]=list(declared.values())
                registrations[identity_key]=source
    registered = [s for k,s in registrations.items() if import_rows.get(k)]
    if not registered:
        return
    samples = machine_samples(config, registered, warnings,store)
    for s in registered:
        machine, run_id = s['machine'], s['run_id']
        if machine not in samples:
            continue
        profile, origin, heartbeat, states = samples[machine]
        rows = import_rows[machine,run_id]
        yield s, rows, identity(s,origin,rows), profile, heartbeat, states


def request_files(profile, files):
    status = service_status(profile)
    if not status:
        raise RuntimeError('Machine workspace is offline')
    return Client(status['url'], timeout=50).post('/api/runs/matrix-files',{'files':files})['items']


def sync_once(store, config, now=None, read=request_files, only_machine=None):
    now = time.time() if now is None else now
    base = store.get('matrix','catalog') or {}
    by_machine = defaultdict(list)
    warnings = []
    if base.get('tasks'):
        from .matrix_groups import discover
        discover(store,config,base,registry(config,projects=True),registry(config),read,now,warnings,only_machine)
    # Snapshot each registered machine once per pass, and only for registered run IDs.
    for s, rows, key, profile, hb, states in bound_sources(config,base,warnings,store,only_machine):
        parent, _, fresh = scheduler_run(hb, states, s['run_id'], now)
        if not fresh or parent.get('status') not in ('running','completed','failed','stopped'):
            continue
        old = store.get('matrix_legacy',key) or {}
        attempt = parent.get('attempt_id')
        same_attempt = old.get('attempt') == attempt
        active = parent['status']=='running'
        interval = 25 if active else (1800 if old.get('files') else 180)
        last = old.get('poll',0) if same_attempt and old.get('parent')==parent['status'] else 0
        if last and now-last < interval:
            continue
        by_machine[s['machine']].append((last, s,rows,key,profile,old,attempt,parent['status'],parent.get('started_at')))
    for machine, pending in by_machine.items():
        files, selected = [], []
        for _,s,rows,key,profile,old,attempt,status,started in sorted(pending,key=lambda t:t[0]):
            names = (tuple(f'gpu-{lane}.json' for lane in sorted({r['lane'] for r in rows})) if
                     s['format']=='posttrain-v2-lanes' else NAMES[s['format']])
            if len(files)+len(names)>12:
                break
            previous_files = old.get('files',{}) if attempt==old.get('attempt') else {}
            for name in names:
                files.append(dict(run_id=s['run_id'],project_id=s['project_id'],name=name,
                                  known=previous_files.get(name,{}).get('stamp')))
            selected.append((s,rows,key,old,attempt,status,started,previous_files))
        try:
            response = read(profile,files)
            if [(v['run_id'],v['name']) for v in response] != [(v['run_id'],v['name']) for v in files]:
                raise ValueError('Mismatched Matrix result response')
        except Exception as exc:
            warnings.append(f'{machine}: {str(exc)[:220]}')
            continue
        for s, rows, key, old, attempt, status, started, saved in selected:
            entry = {**old, 'poll':now,'parent':status,'attempt':attempt,'files':dict(saved)}
            fragment = old.get('fragment', EMPTY)
            errors = []
            for reply in [v for v in response if v['run_id']==s['run_id']]:
                name = reply['name']
                try:
                    if reply['status']=='missing':
                        continue
                    if reply['status']=='unchanged' and entry['files'][name]['stamp']==reply['stamp']:
                        data = entry['files'][name]['data']
                    elif reply['status']=='ok':
                        data = reply['data']
                    else:
                        raise ValueError(reply.get('error','Invalid Matrix result response'))
                    _,modified_ns,_ = reply['stamp'].split(':')
                    published = int(modified_ns)/1e9
                    if started and int(published) < int(started):
                        # A retry can reuse a run directory containing the prior attempt's result.
                        continue
                    observed = min(now,published)
                    if reply['status']=='unchanged' and entry['files'][name]['seen']==observed:
                        continue
                    updated = {**entry['files'],name:{'data':data, 'stamp':reply['stamp'], 'seen':observed}}
                    candidate = project(s,rows,updated)
                    check_extension(fragment,candidate)
                    entry['files'], fragment = updated, candidate
                    entry['proven_attempt'] = attempt
                except (ValueError, KeyError, TypeError, IndexError) as exc:
                    errors.append(f'{name}: {str(exc)[:200]}')
            entry.update(fragment=fragment,error='; '.join(errors))
            store.put('matrix_legacy',key,entry)
    return warnings


def catalogs(store, config, base, warnings, scored):
    if not store:
        return
    for s, rows, key, profile, hb, states in bound_sources(config,base,warnings,store):
        entry = store.get('matrix_legacy',key)
        if s['format']=='posttrain-v2-lanes':
            yield s['machine']+'/'+s['run_id']+' plan', {**{k:base[k] for k in ('version','tasks','models','scales')},
                    'records':[], 'defaults':[], 'activity':rows}
        if not entry:
            continue
        parent,_,_ = scheduler_run(hb,states,s['run_id'],time.time())
        fragment = entry['fragment']
        if any('selection' not in d for d in fragment['defaults']):
            # Older caches inferred a winner when a fixed grid finished without a closure decision.
            fragment = {**fragment, 'defaults':project(s, rows, entry['files'])['defaults'] if entry['files'] else []}
        if entry.get('error'):
            warnings.append(f'{s["machine"]}/{s["run_id"]}: {entry["error"]}')
        if not (fragment['records'] or fragment['activity']):
            continue
        # Keep verified numbers across retries; only the observed attempt supplies live slot evidence.
        current = entry.get('proven_attempt') == parent.get('attempt_id')
        candidate = {**fragment,'activity':fragment['activity'] if current or not parent.get('status') else []}
        if current:
            for r in fragment['records']:
                scored[s['machine'],s['run_id'],*(r[k] for k in (*ADDRESS,'lr'))] = entry['proven_attempt']
        yield s['machine']+'/'+s['run_id'], {**{k:base[k] for k in ('version','tasks','models','scales')},**candidate}


async def worker(store,config):
    from .matrix_local import workspaces
    pending,errors={},{}
    try:
        while True:
            warnings=[]
            enabled=((config.data_dir/'matrix-sources.json').exists() or (config.data_dir/'machines.json').exists()
                     or store.get('system','matrix_group_publisher'))
            for name in workspaces(config,store,warnings) if enabled else ():
                previous=pending.get(name)
                if previous and not previous.done():
                    continue
                if previous:
                    try:
                        errors[name]=previous.result()
                    except Exception as exc:
                        errors[name]=[f'{name}: {str(exc)[:300]}']
                pending[name]=asyncio.create_task(asyncio.to_thread(sync_once,store,config,only_machine=name))
            warnings.extend(message for batch in errors.values() for message in batch)
            if (store.get('system','matrix_legacy_errors') or {}).get('warnings',[]) != warnings:
                store.put('system','matrix_legacy_errors',{'warnings':warnings})
            await asyncio.sleep(12)
    finally:
        for task in pending.values():
            task.cancel()
        await asyncio.gather(*pending.values(),return_exceptions=True)
