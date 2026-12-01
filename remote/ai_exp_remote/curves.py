"""Shared, dependency-free update diagnostics and latest-window layer curves."""
import math
import re

COSINES = {'backbone_total_cosine': (0, 2), 'backbone_ca_cosine': (0, 1), 'ca_total_cosine': (1, 2)}
DIAGNOSTIC_EVENTS = {'train', 'training', 'validation', 'val', 'eval', 'evaluation', 'diagnostics'}
UPDATE_NAMES = ('backbone_update_rms', 'ca_update_rms', 'total_update_rms')
DETAIL = re.compile(r'^(updates|ca)/L(\d+)/T(\d+)/(.+)$')
ALIASES = {'Rmin': 'R_min', 'Rmean': 'R_mean', 'update_rms': 'ca_update_rms'}


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def cosine_values(squares):
    b, c, t = squares
    products = {(0, 1): (t-b-c)/2, (0, 2): (b+t-c)/2, (1, 2): (c+t-b)/2}
    result = {}
    for name, (i, j) in COSINES.items():
        if squares[i] > 0 and squares[j] > 0:
            result[name] = max(-1., min(1., products[(i, j)] / math.sqrt(squares[i]*squares[j])))
    return result


def detail_values(values):
    result = {}
    # Prefer explicit update diagnostics over the legacy CA alias.
    for key in sorted(values, key=lambda k: k.startswith('updates/')):
        match = DETAIL.match(key)
        if match and finite(values[key]):
            _, layer, tick, name = match.groups()
            result.setdefault((int(layer), int(tick)), {})[ALIASES.get(name, name)] = values[key]
    return result


def update_cosines(values):
    details = detail_values(values)
    squares = []
    result = {}
    for (layer, tick), row in details.items():
        if all(name in row for name in UPDATE_NAMES):
            triple = [row[name]**2 for name in UPDATE_NAMES]
            squares.append(triple)
            for name, value in cosine_values(triple).items():
                result[f'updates/L{layer:02d}/T{tick:02d}/{name}'] = value
    if squares and len(squares) == len(details):
        result.update(cosine_values([math.fsum(s[i] for s in squares) for i in range(3)]))
    return {key: value for key, value in result.items() if key not in values}


def layer_curve(records, metric, axis):
    windows = {}
    for row in records:
        if DETAIL.match(row['metric']) and row.get('event') in DIAGNOSTIC_EVENTS:
            windows.setdefault(row['source_index'], []).append(row)
    if not windows:
        return [], None
    rows = windows[max(windows)]
    values = {row['metric']: row['value'] for row in rows}
    details = detail_values(values)
    # Old logs may contain only CA update_rms, which aliases both UI names.
    field = 'ca_update_rms' if metric == 'update_rms' else metric
    points = []
    layers = sorted({layer for layer, _ in details})
    for layer in layers:
        ticks = sorted(tick for l, tick in details if l == layer)
        groups = [[tick] for tick in ticks] if axis == 'layer_tick' else [ticks]
        for group in groups:
            samples = [details[layer, tick] for tick in group]
            value = None
            if metric in COSINES and all(all(n in s for n in UPDATE_NAMES) for s in samples):
                value = cosine_values([math.fsum(s[n]**2 for s in samples) for n in UPDATE_NAMES]).get(metric)
            elif metric not in COSINES and all(field in s for s in samples):
                data = [s[field] for s in samples]
                value = math.sqrt(math.fsum(v*v for v in data)/len(data)) if field.endswith('_rms') else math.fsum(data)/len(data)
            elif len(group) == 1:
                value = samples[0].get(field)
            if value is not None:
                tick = group[0]
                points.append({'x': (layer-1)*1000+tick if axis == 'layer_tick' else layer,
                               'y': value, 'label': f'L{layer}T{tick}' if axis == 'layer_tick' else f'L{layer}'})
    return points, next((r.get('tokens') for r in rows if finite(r.get('tokens'))), None)
