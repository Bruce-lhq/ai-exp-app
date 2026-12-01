"""Discover a fixed GPU lane from its registered project's frozen submission plan."""
import json

from ..db import read_document, read_documents
from .matrix_local import local_index, machine_source, workspaces
from .matrix import Catalog
from .matrix_activity import machine_samples, scheduler_run
from .matrix_legacy_data import number

FORMAT = 'posttrain-v2-lanes'


def contract(value):
    if not isinstance(value,dict) or value.get('format')!=FORMAT:
        return None
    if (not isinstance(value.get('param'),str) or not value['param'].strip()
            or not isinstance(value.get('lane'),str) or value['lane'] not in {str(i) for i in range(16)}):
        raise ValueError('Matrix fixed-lane project needs a parameter variant and physical lane')
    return {k:value[k] for k in ('format','lane','param')}


def plans(config, declarations, explicit, store=None, warnings=None, only_machine=None):
    warnings=[] if warnings is None else warnings
    machines=workspaces(config,store,warnings)
    for machine,profile in machines.items():
        if only_machine is not None and machine!=only_machine:
            continue
        declared={}
        for r in declarations:
            if r.get('machine')==machine:
                try:
                    declared[r['project_id']]=contract(r)
                except (KeyError,TypeError,ValueError) as exc:
                    warnings.append(f'{machine}: {str(exc)[:200]}')
        def index_rows(path):
            index=read_documents(path,('matrix_group_runs',),timeout=.05).get('matrix_group_runs',{})
            for source in explicit:
                if source['machine']==machine and source['project_id'] in declared and source['run_id'] not in index:
                    run=read_document(path,'runs',source['run_id'],timeout=.05) or {}
                    if run.get('project_id')==source['project_id']:
                        index[source['run_id']]=dict(run_id=source['run_id'],project_id=source['project_id'],
                                                    snapshot=(run.get('snapshot') or {}).get('id'))
            return list(index.values())
        rules=[r['run_id'] for r in explicit if r['machine']==machine and r['project_id'] in declared]
        index=local_index(profile,store,'group runs:'+json.dumps(sorted(rules)),index_rows,warnings)
        for run in index:
            try:
                spec=declared.get(run['project_id']) or contract(run.get('contract'))
            except (ValueError,KeyError,TypeError) as exc:
                warnings.append(f'{machine}: {str(exc)[:200]}')
                continue
            if spec and run.get('snapshot'):
                source=dict(machine=machine,project_id=run['project_id'],run_id=run['run_id'],format=FORMAT)
                settings,_=machine_source(profile,store,warnings)
                if not settings:
                    continue
                remote=[str(profile.data_dir.resolve()),*(settings.get(k) for k in
                        ('ssh_alias','remote_root','remote_state_dir','connection_mode'))]
                identity=json.dumps([remote,source,run['snapshot'],spec],sort_keys=True)
                yield source,spec,identity,profile


def queue_rows(base,source,spec,values):
    if not isinstance(values,list) or not 1<=len(values)<=512:
        raise ValueError('Expected a bounded frozen list of candidate trials')
    rows=[]
    for i,v in enumerate(values):
        if type(v.get('candidate')) is not int or v['candidate']<0:
            raise ValueError('Invalid frozen candidate index')
        task,model,scale,order=(v[k] for k in ('benchmark','method','scale','order'))
        lane=spec['lane']
        marker=f'GPU {lane} {task}-{model}-{scale}-{v["candidate"]}'
        rows.append(dict(task=task,model=model,scale=scale,order=order,param=spec['param'],seed=42,split='dev',
                         machine=source['machine'],run_id=source['run_id'],lr=number(v['lr'],rate=True),
                         lane=lane,position=i,marker=marker,slot='waiting'))
    catalog=Catalog.model_validate({**{k:base[k] for k in ('version','tasks','models','scales')},
                                   'records':[],'defaults':[],'activity':rows})
    catalog.check()
    if len({r['marker'] for r in rows})!=len(rows):
        raise ValueError('Frozen trial markers must be unique')
    return [r.model_dump(exclude_unset=True) for r in catalog.activity]


def discover(store,config,base,declared,explicit,read,now,warnings,only_machine=None):
    indexed=list(plans(config,declared,explicit,store,warnings,only_machine))
    pending=[r for r in indexed if not (store.get('matrix_queue',r[2]) or {}).get('rows')]
    if not pending:
        return
    samples=machine_samples(config,[r[0] for r in pending],warnings,store)
    by_machine={}
    for source,spec,key,profile in pending:
        sample=samples.get(source['machine'])
        if not sample:
            continue
        _,_,heartbeat,states=sample
        native,_,fresh=scheduler_run(heartbeat,states,source['run_id'],now)
        previous=store.get('matrix_queue',key) or {}
        if fresh and native.get('status') and now-previous.get('polled',0)>=60:
            by_machine.setdefault(source['machine'],[]).append((previous.get('polled',0),source,spec,key,profile))
    for machine,pending in by_machine.items():
        group=sorted(pending,key=lambda v:v[0])[:6]
        files=[dict(run_id=s['run_id'],project_id=s['project_id'],name='trials.json') for _,s,_,_,_ in group]
        try:
            replies=read(group[0][-1],files)
            if [(v['run_id'],v['name']) for v in replies]!=[(v['run_id'],v['name']) for v in files]:
                raise ValueError('Mismatched frozen plan identity')
        except Exception as exc:
            warnings.append(f'{machine}: {str(exc)[:200]}')
            continue
        for (_,source,spec,key,_),item in zip(group,replies):
            state={'polled':now}
            try:
                if item['status']!='ok':
                    raise ValueError(item.get('error','Frozen trial plan unavailable'))
                state['rows']=queue_rows(base,source,spec,item['data'])
            except (TypeError,ValueError,KeyError,AttributeError) as exc:
                warnings.append(f'{source["run_id"]}: {str(exc)[:200]}')
            store.put('matrix_queue',key,state)
