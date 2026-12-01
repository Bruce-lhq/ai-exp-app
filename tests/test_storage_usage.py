import threading
import time

import pytest
from ai_exp_app.history.storage import StorageMonitor
from ai_exp_remote import storage


def test_remote_usage_counts_hardlinks_once_and_reports_filesystem(tmp_path, monkeypatch):
    root = tmp_path / 'runs'
    root.mkdir()
    item = root / 'latest.pt'
    item.write_bytes(b'x' * 8192)
    (root / 'best.pt').hardlink_to(item)
    monkeypatch.setattr(storage, 'settings', lambda: {'remote_runs_root': str(root)})
    value = storage.usage({})
    assert value['path'] == str(root)
    assert 8192 <= value['used_bytes'] < 16384 + root.stat().st_size
    assert value['filesystem_total_bytes'] >= value['filesystem_available_bytes'] >= 0
    assert value['quota_available_bytes'] is None


def test_storage_poll_does_not_wait_for_scan_and_keeps_last_success(monkeypatch):
    from ai_exp_app.history import storage as monitor_module
    monkeypatch.setattr(monitor_module, 'local_settings', lambda store: {'ssh_alias':'gpu', 'remote_runs_root':'/runs'})
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def scan(*args):
        calls.append(args)
        entered.set()
        assert release.wait(2)
        return {'used_bytes':123, 'path':'/runs', 'updated_at':time.time()}
    monkeypatch.setattr(monitor_module, 'rpc', scan)
    monitor = StorageMonitor(None)
    assert monitor.read()['loading'] is True
    assert entered.wait(1)
    assert monitor.read()['loading'] is True
    assert len(calls) == 1
    release.set()
    # Join the actual worker via a wrapper on its next refresh, without polling a remote service.
    deadline = time.monotonic() + 2
    while monitor.read()['loading'] and time.monotonic() < deadline:
        done.wait(.001)
    assert monitor.read()['used_bytes'] == 123
    def offline(*args):raise OSError('offline')
    monkeypatch.setattr(monitor_module, 'rpc', offline)
    monitor.update(monitor.key)
    assert monitor.read()['used_bytes'] == 123
    assert monitor.read()['error'] == 'offline'


def test_no_config_does_not_scan(monkeypatch):
    from ai_exp_app.history import storage as module
    monkeypatch.setattr(module, 'local_settings', lambda store: {'ssh_alias':'gpu','remote_runs_root':''})
    monkeypatch.setattr(module, 'rpc', lambda *a: pytest.fail('unconfigured remote scan'))
    assert StorageMonitor(None).read()['loading'] is False
