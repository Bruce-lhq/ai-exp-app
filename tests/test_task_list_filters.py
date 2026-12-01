import json
import os

import pytest

from ai_exp_app import cli


def test_receipt_filters_before_limit_preserve_update_order_and_stay_offline(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AI_EXP_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('AI_EXP_CONFIG_FILE', str(tmp_path / 'config.json'))
    monkeypatch.setattr(cli, 'client_for', lambda *_: pytest.fail('Connected to service'))
    monkeypatch.setattr('ai_exp_app.transport.tasks.execute_task', lambda *_: pytest.fail('Connected to cloud'))
    for name, state, created, modified in [('new', 'prepared', 1800000100, 104),
            ('ok', 'succeeded', 1800000100, 103), ('old', 'succeeded', 1, 102),
            ('error', 'failed', 1800000100, 101), ('second', 'succeeded', 1800000200, 100)]:
        path = tmp_path / 'tasks' / name / 'receipt.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'task_id': name, 'state': state, 'created_at': created}))
        os.utime(path, (modified, modified))
    def invoke(*args):
        assert cli.main(['task', 'list', '--json', *args]) == 0
        return json.loads(capsys.readouterr().out)
    assert [r['task_id'] for r in invoke('--state', 'complete', '--since', '2026-11-08', '--limit', '2')] == ['ok', 'second']
    assert [r['task_id'] for r in invoke('--state', 'failed')] == ['error']
    assert [r['task_id'] for r in invoke('--state', 'succeeded', '--limit', '1')] == ['ok']
    assert invoke('--since', '2040-01-01T00:00:00+08:00') == []
    assert [r['task_id'] for r in invoke('--limit', '2')] == ['new', 'ok']


def test_since_rejects_ambiguous_local_timestamp():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(['task', 'list', '--since', '2026-11-08T00:00:00'])
