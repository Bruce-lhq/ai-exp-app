"""Read phase-local tqdm estimates for runs that publish a task order."""
import json
import re
from pathlib import Path
from stat import S_ISREG
from .long15_progress import long15_progress

BAR = re.compile(r'\d+%\|[^\r\n|]*\|\s*(\d+)/(\d+)\s*\[[\d:]+<([\d:]+|\?)')


def tail(path, limit):
    with path.open('rb') as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - limit))
        return stream.read(limit).decode(errors='replace')


def reported_progress(run):
    if run.get('status') != 'running':
        return {}
    sequence = long15_progress(run)
    if sequence:
        return sequence
    if not run.get('attempt_dir'):
        return {}
    root = Path(run['remote_path'])
    try:
        plan_file = root/'tqdm-progress.json'
        st = plan_file.lstat()
        if not S_ISREG(st.st_mode) or st.st_size > 32768:
            return {}
        plan = json.loads(plan_file.read_bytes())
        if not isinstance(plan, dict) or plan.get('attempt_id') != run.get('attempt_id'):
            return {}
        order = plan['stages']
        if not isinstance(order, list) or not order or not all(isinstance(x, str) and x for x in order):
            return {}
        done = 0
        if (root/'metrics.jsonl').is_file():
            for line in tail(root/'metrics.jsonl', 8192).splitlines():
                try: row = json.loads(line)
                except ValueError: continue
                step = row.get('step') if isinstance(row,dict) else None
                if type(step) is int and 1 <= step <= len(order) and row.get('task') == order[step-1]:
                    done = step
        progress = f'任务 {done+1}/{len(order)} · {order[done]}' if done < len(order) else plan.get('after_stages', '最终汇总')
        log = Path(run['attempt_dir'])/'launch.log'
        stamp = log.lstat()
        if not S_ISREG(stamp.st_mode):
            return {}
        lines = tail(log, 8192).splitlines()[-24:]
        matches = list(BAR.finditer('\n'.join(lines)))
        bar = {'observed_at':stamp.st_mtime, 'seconds':None}
        if matches:
            match = matches[-1]
            n, total = map(int,match.group(1,2))
            if 0 <= n <= total and total > 0:
                label = plan.get('bars',{}).get(str(done+1),{}).get(str(total),'最近进度')
                progress += f' · {label} {n}/{total}'
                clock = match.group(3).split(':')
                if 0 < n < total and len(clock) in (2,3) and all(t.isdigit() for t in clock):
                    seconds=0
                    for t in clock:
                        seconds=seconds*60+int(t)
                    bar['seconds']=seconds
        return {'progress':progress, 'progress_timing':{'bar':bar}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
