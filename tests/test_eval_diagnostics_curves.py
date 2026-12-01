import json
import pytest
from ai_exp_app.analysis.metrics import read_metrics
from ai_exp_remote.curves import layer_curve
from ai_exp_remote.files import metric_series


@pytest.mark.parametrize('event', ['validation', 'eval', 'diagnostics'])
def test_eval_snapshots_replace_old_train_window_and_ignore_later_plain_logs(tmp_path, event):
    rows = [dict(event='train', tokens_seen=100, **{'ca/L01/T01/Rmean': .1, 'ca/L01/T01/update_rms': .3, 'updates/L01/T01/backbone_update_rms': 1., 'updates/L01/T01/ca_update_rms': .3, 'updates/L01/T01/total_update_rms': .8}),
            dict(event=event, tokens_seen=200, diagnostics_sampling='eval_first_batch_per_rank',
                 **{'ca/L01/T01/Rmean': .5, 'ca/L01/T01/update_rms': .2,
                    'updates/L01/T01/backbone_update_rms': 1.,
                    'updates/L01/T01/ca_update_rms': .2,
                    'updates/L01/T01/total_update_rms': .9}),
            dict(event='train', tokens_seen=210, perplexity=30.)]
    (tmp_path/'metrics.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in rows))
    (tmp_path/'args.json').write_text('{}')
    records = read_metrics(tmp_path/'metrics.jsonl')['records']
    for metric in ('R_mean', 'update_rms', 'backbone_ca_cosine'):
        local, tokens = layer_curve(records, metric, 'layer_tick')
        live = metric_series(dict(runs=[dict(id='r',path=str(tmp_path))],
                                  metric=metric,axis='layer_tick'))['r']
        assert tokens == live['snapshot_tokens'] == 200
        assert local == live['points'] and len(local) == 1
        if metric == 'R_mean': assert local[0]['y'] == .5
        assert metric in live['metrics']
    values = [r['value'] for r in records if r['metric']=='R_mean']
    assert values == [.1, .5]


def test_ca_substeps_do_not_pollute_macro_curves(tmp_path):
    row=dict(event='validation',tokens_seen=100, **{
        'ca/L01/T01/Rmean':2.,'ca/L01/T01/update_rms':.6,
        'ca/L01/T01/S01/Rmean':10.,'ca/L01/T01/S02/Rmean':20.,
        'ca/L01/T01/S01/update_rms':.2,'ca/L01/T01/S02/update_rms':.4})
    (tmp_path/'metrics.jsonl').write_text(json.dumps(row)+'\n')
    (tmp_path/'args.json').write_text('{}')
    records=read_metrics(tmp_path/'metrics.jsonl')['records']
    for metric,expected in [('R_mean',2.),('update_rms',.6)]:
        assert [r['value'] for r in records if r['metric']==metric]==[expected]
        live=metric_series(dict(runs=[dict(id='r',path=str(tmp_path))],metric=metric,axis='tokens'))['r']
        assert [p['y'] for p in live['points']]==[expected]
