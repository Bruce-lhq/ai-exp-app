import io
import json
from pathlib import Path
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_exp_app.db import Store
from ai_exp_app.history.api import create_router
from ai_exp_app.history import sync, worker
from ai_exp_remote import files


@pytest.mark.parametrize('kind', ['local', 'remote'])
@pytest.mark.parametrize('status', ['running', 'completed', 'stopped', 'paused', 'failed'])
def test_history_sync_never_copies_checkpoint(tmp_path, monkeypatch, kind, status):
    origin = tmp_path / 'source'
    origin.mkdir()
    (origin / 'args.json').write_text('{"lr":0.001}')
    (origin / 'metrics.jsonl').write_text('{"tokens_seen":100,"val_ppl":42}\n')
    (origin / 'latest.pt').write_bytes(b'checkpoint stays in source')
    cache = tmp_path / 'cache'
    record = {'id': 'run', 'status': status, 'source': {'kind': kind, 'path': str(origin)},
              'cache_dir': str(cache / 'run'), 'checkpoint_sync_status': 'pending'}

    def rpc(alias, operation, payload):
        assert operation == 'sync_files'
        assert payload['checkpoint'] is False
        return files.sync_files(payload)

    monkeypatch.setattr(sync, 'rpc', rpc)
    record.update(sync.sync_history(record, cache))
    assert record['sync_status'] == 'synced'
    assert 'latest.pt' not in record['files']
    assert not (Path(record['cache_dir']) / 'latest.pt').exists()
    assert (origin / 'latest.pt').read_bytes() == b'checkpoint stays in source'
    assert (Path(record['cache_dir']) / 'metrics.jsonl').exists()
    assert not any('checkpoint' in warning for warning in record['warnings'])


def test_old_pending_checkpoint_does_not_block_deletion_or_change_existing_copy(tmp_path, monkeypatch):
    origin = tmp_path / 'source'
    origin.mkdir()
    (origin / 'args.json').write_text('{}')
    (origin / 'metrics.jsonl').write_text('{"tokens_seen":100,"val_ppl":42}\n')
    (origin / 'latest.pt').write_bytes(b'new source checkpoint')
    cache = tmp_path / 'cache'
    target = cache / 'run'
    target.mkdir(parents=True)
    (target / 'latest.pt').write_bytes(b'previously downloaded checkpoint')
    store = Store(tmp_path / 'db.sqlite')
    store.put('history', 'run', {'id': 'run', 'name': 'run', 'status': 'completed',
        'sync_status': 'synced', 'visibility': 'visible',
        'source': {'kind': 'remote', 'path': str(origin)}, 'cache_dir': str(target),
        'checkpoint_sync_status': 'pending', 'files': ['latest.pt']})
    monkeypatch.setattr(sync, 'rpc', lambda alias, op, payload: files.sync_files(payload))
    monkeypatch.setattr('ai_exp_app.history.api.rpc', lambda *args:
        {'confirmation_token': 'remote-ticket', 'targets': [str(origin)], 'bytes': 21})
    app = FastAPI()
    app.include_router(create_router(store, cache))
    with TestClient(app) as client:
        response = client.post('/api/history/run/delete-preview', json={'scope': 'remote'})
        assert response.status_code == 200, response.text
        assert response.json()['targets'] == [str(origin)]
        archive = zipfile.ZipFile(io.BytesIO(client.get('/api/history/run/export').content))
        assert not any(name.endswith('.pt') for name in archive.namelist())
        assert 'run/metrics.jsonl' in archive.namelist()
    assert (target / 'latest.pt').read_bytes() == b'previously downloaded checkpoint'
    assert (origin / 'latest.pt').exists()
    # A terminal experiment with complete small files stays idle even if legacy
    # metadata still says its former checkpoint download was pending.
    monkeypatch.setattr(worker, 'sync_history', lambda *args, **kwargs:
                        pytest.fail('Complete history was synced again for a checkpoint'))
    worker.sync_once(store, cache)
