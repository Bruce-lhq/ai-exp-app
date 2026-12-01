import json

from ai_exp_app import cli
from ai_exp_app.cli_batch import BatchResult


def test_partial_batch_report_is_json_with_nonzero_exit(monkeypatch, capsys):
    report = {'summary': 'One unknown submission; later items not attempted',
              'counts': {'submitted': 1, 'unknown': 1, 'not_attempted': 1}}
    monkeypatch.setattr(cli, 'dispatch', lambda args: BatchResult(report, exit_code=4))
    assert cli.main(['batch', 'submit', '--file', 'plan.json', '--json']) == 4
    assert json.loads(capsys.readouterr().out) == report


def test_existing_output_is_rejected_before_batch_side_effects(monkeypatch, tmp_path):
    target = tmp_path / 'receipt.json'
    target.write_text('keep')

    def unexpected(args):
        raise AssertionError('Must check the output before dispatching mutations')

    monkeypatch.setattr(cli, 'dispatch', unexpected)
    assert cli.main(['batch', 'submit', '--file', 'plan.json', '--output', str(target)]) == 2
    assert target.read_text() == 'keep'
    assert cli.main(['batch', 'submit', '--file', str(target), '--output', str(target), '--force']) == 2
    assert target.read_text() == 'keep'
    assert cli.main(['batch', 'submit', '--file', 'plan.json', '--output', str(tmp_path), '--force']) == 2


def test_partial_receipt_is_saved_without_hiding_failure(monkeypatch, tmp_path, capsys):
    report = {'summary': 'Deletion outcome uncertain', 'counts': {'unknown': 1}}
    monkeypatch.setattr(cli, 'dispatch', lambda args: BatchResult(report, exit_code=4))
    target = tmp_path / 'receipt.json'
    assert cli.main(['batch', 'delete', '--file', 'deletion.json', '--yes', '--output', str(target)]) == 4
    assert json.loads(target.read_text()) == report
    assert json.loads(capsys.readouterr().out)['summary'] == report['summary']


def test_batch_report_survives_receipt_write_failure(monkeypatch, tmp_path, capsys):
    report = {'summary': 'One experiment submitted', 'counts': {'submitted': 1}}
    monkeypatch.setattr(cli, 'dispatch', lambda args: BatchResult(report))

    def cannot_save(value, args):
        raise OSError('Disk full')

    monkeypatch.setattr(cli, 'output', cannot_save)
    assert cli.main(['batch', 'submit', '--file', 'plan.json', '--output', str(tmp_path / 'receipt.json')]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == report
    assert 'report retained on stdout' in captured.err
