from types import SimpleNamespace

from ai_exp_remote import adoption, rpc


def inventory(monkeypatch, processes):
    monkeypatch.setattr(rpc.shutil, 'which', lambda name: '/bin/gpu-groups' if name == 'gpu-groups' else None)
    monkeypatch.setattr(rpc.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout='1\t0,1,2,3,4,5,6,7\t/runs/old\n', stderr=''))
    monkeypatch.setattr(adoption, 'processes', lambda: processes)
    return rpc.external_runs(include_dashboard=False)


def test_stale_group_does_not_claim_eight_idle_gpus(monkeypatch):
    assert inventory(monkeypatch, {}) == []


def test_live_matching_training_process_remains_visible(monkeypatch):
    rows = inventory(monkeypatch, {12: {'argv': ['python', 'train.py', '--run-dir=/runs/old'], 'state': 'S'}})
    assert len(rows) == 1 and rows[0]['status'] == 'external_running'


def test_stopped_matching_process_is_not_reported_running(monkeypatch):
    rows = inventory(monkeypatch, {12: {'argv': ['python', 'train.py', '--run-dir', '/runs/old'], 'state': 'T'}})
    assert len(rows) == 1 and rows[0]['status'] == 'paused'
