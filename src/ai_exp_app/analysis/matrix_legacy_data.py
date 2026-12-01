"""Interpret the two explicitly registered legacy posttrain-v2 result formats."""
import math

ADDRESS = ('task','model','scale','param','split','seed','order')


def number(value, *, rate=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('Invalid numeric result')
    if rate and value <= 0 or not rate and not 0 <= value <= 1:
        raise ValueError('Invalid learning rate or AA fraction')
    return float(format(value, '.15g')) if rate else value


def project(source, rows, files):
    records, defaults, activity = [], [], []
    where = source['machine'] + '/' + source['run_id']

    def record(binding, lr, aa, origin):
        records.append({**{k:binding[k] for k in ADDRESS}, 'lr':lr, 'metrics':{'AA':number(aa)*100}, 'source':origin})

    def winner(binding, lr, points):
        defaults.append({**{k:binding[k] for k in ADDRESS[:4]}, 'lr':lr, 'preferred':binding['param']=='默认配置',
                         'selection':'closed', 'source':where+'/results.json', 'candidate_lrs':sorted(rate for rate, _ in points)})

    if source['format'] == 'posttrain-v2-sweep':
        [row] = [r for r in rows if r.get('lr') is None]
        saved = files.get('results.json')
        if saved:
            raw = saved['data']
            if (tuple(raw[k] for k in ('benchmark','method','scale')) != tuple(row[k] for k in ADDRESS[:3])
                    or type(raw['closed']) is not bool):
                raise ValueError('Sweep metadata disagrees with registered coordinates')
            points = [(number(lr, rate=True), number(aa)) for lr, aa in raw['points']]
            if len(dict(points)) != len(points):
                raise ValueError('Duplicate learning rate in sweep')
            for lr, aa in points:
                record(row, lr, aa, f'{where}/results.json (lr={lr:g})')
            if raw['closed']:
                top = max(aa for _, aa in points)
                winners = [lr for lr, aa in sorted(points) if abs(top-aa) <= 1e-12]
                if len(points) < 3 or min(dict(points)) in winners or max(dict(points)) in winners:
                    raise ValueError('Closed sweep still has a winning boundary')
                winner(row, winners[0], points)
            elif raw.get('next_lr'):
                [value] = raw['next_lr']
                lr = number(value, rate=True)
                if lr in dict(points):
                    raise ValueError('Next learning rate already has a score')
                activity.append({**{k:row[k] for k in (*ADDRESS,'machine','run_id')},
                                 'lr':lr, 'slot':'current','observed_at':saved['seen']})
    else:
        for name, saved in files.items():
            lane = name[4:-5]
            declared = sorted((r for r in rows if r.get('lane') == lane), key=lambda r:r['position'])
            raw = saved['data']
            if not isinstance(raw, list) or len(raw) > len(declared):
                raise ValueError('GPU result list exceeds registered lane')
            for index, (value, row) in enumerate(zip(raw, declared)):
                addr = tuple(value[k] for k in ('benchmark','method','scale','order'))
                candidate = value['candidate']
                marker = f'GPU {lane} {addr[0]}-{addr[1]}-{addr[2]}-{candidate}'
                lr = number(value['lr'],rate=True)
                if (type(candidate) is not int or addr != tuple(row[k] for k in ('task','model','scale','order')) or
                        row['position'] != index or str(value['gpu']) != lane or row['marker'] != marker or
                        not math.isclose(lr,row['lr'],rel_tol=1e-12)):
                    raise ValueError('GPU result disagrees with its registered candidate')
                aa = number(value['dev_AA'])
                record(row, lr, aa, f'{where} · {value["trajectory"]}')
    return dict(records=records, defaults=defaults, activity=activity)


def check_extension(previous, current):
    def observations(fragment):
        return {tuple(r[k] for k in (*ADDRESS,'lr')):r['metrics'] for r in fragment['records']}
    existing = observations(current)
    if any(existing.get(k) != v for k,v in observations(previous).items()):
        raise ValueError('Published file removed or changed a verified result')
    if any(d not in current['defaults'] for d in previous['defaults'] if d.get('selection') == 'closed'):
        raise ValueError('Published file removed or changed an established default')
