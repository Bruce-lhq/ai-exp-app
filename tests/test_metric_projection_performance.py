import json
import pytest

from ai_exp_remote import files
from ai_exp_remote.curves import ALIASES, DETAIL, UPDATE_NAMES, layer_curve


def write_metrics(path):
    rows = []
    for tokens, scale in [(100, 1), (200, 2)]:
        row = {'event': 'train', 'tokens_seen': tokens, 'perplexity': 50 / scale,
               'unselected': scale}
        for layer in (1, 2):
            for tick, (backbone, ca, total) in enumerate([(1., 1., 2.), (2., 1., 1.)], 1):
                prefix = f'updates/L{layer:02d}/T{tick:02d}/'
                row.update({prefix + key: scale * value for key, value in zip(
                    UPDATE_NAMES, (backbone, ca, total))})
                row[f'ca/L{layer:02d}/T{tick:02d}/Rmean'] = scale * tick
                row[f'ca/L{layer:02d}/T{tick:02d}/unselected'] = scale
        rows.extend([row, {'event': 'validation', 'tokens_seen': tokens, 'perplexity': 40 / scale}])
    (path / 'metrics.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))


@pytest.mark.parametrize('metric', ['R_mean', 'backbone_total_cosine', 'backbone_ca_cosine', 'ca_total_cosine'])
@pytest.mark.parametrize('axis', ['layer', 'layer_tick'])
def test_layer_projection_allocates_only_selected_latest_window_records(tmp_path, monkeypatch, metric, axis):
    write_metrics(tmp_path)
    captured = []

    def inspect(records, selected, selected_axis):
        captured.extend(records)
        return layer_curve(records, selected, selected_axis)

    monkeypatch.setattr(files, 'layer_curve', inspect)
    value = files.metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}],
                                 'metric': metric, 'axis': axis})['run']
    assert value['snapshot_tokens'] == 200 and value['points']
    assert {row['source_index'] for row in captured} == {2}
    expected = {metric} if metric == 'R_mean' else {metric, *UPDATE_NAMES}
    assert {ALIASES.get(DETAIL.match(row['metric']).group(4), DETAIL.match(row['metric']).group(4))
            for row in captured} <= expected
    assert 'unselected' in value['metrics'] and 'train_ppl' in value['metrics']
    assert 'val_ppl' in value['metrics']


def test_latest_window_missing_metric_does_not_reuse_earlier_window(tmp_path):
    rows = [{'event': 'train', 'tokens_seen': 100, 'ca/L01/T01/Rmean': .5},
            {'event': 'train', 'tokens_seen': 200, 'ca/L01/T01/update_rms': .1}]
    (tmp_path / 'metrics.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
    result = files.metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}],
                                  'metric': 'R_mean', 'axis': 'layer'})['run']
    assert result['points'] == [] and result['snapshot_tokens'] == 200


@pytest.mark.parametrize('metric,key', [('R_mean', 'ca/L01/T01/Rmean'),
                                      ('backbone_ca_cosine', 'updates/L01/T01/backbone_ca_cosine')])
def test_layer_projection_does_not_hide_ticks_missing_selected_metric(tmp_path, metric, key):
    row = {'event': 'train', 'tokens_seen': 100, key: .5, 'ca/L01/T02/Rmin': .2}
    (tmp_path / 'metrics.jsonl').write_text(json.dumps(row) + '\n')
    payload = {'runs': [{'id': 'run', 'path': str(tmp_path)}], 'metric': metric}
    assert files.metric_series({**payload, 'axis': 'layer'})['run']['points'] == []
    assert files.metric_series({**payload, 'axis': 'layer_tick'})['run']['points'] == [
        {'x': 1, 'y': .5, 'label': 'L1T1'}]


@pytest.mark.parametrize('metric,expected', [('val_ppl', [40, 20]), ('train_ppl', [50, 25])])
def test_token_projection_preserves_values_and_all_metric_options(tmp_path, metric, expected):
    write_metrics(tmp_path)
    result = files.metric_series({'runs': [{'id': 'run', 'path': str(tmp_path)}],
                                  'metric': metric, 'axis': 'tokens'})['run']
    assert result['points'] == [{'x': 100, 'y': expected[0]}, {'x': 200, 'y': expected[1]}]
    assert {'R_mean', 'train_ppl', 'val_ppl', 'unselected'} <= set(result['metrics'])
