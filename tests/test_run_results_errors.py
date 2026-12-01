import hashlib
import json
import os

import pytest

from ai_exp_remote.run_results import read_results
from ai_exp_remote import run_results
from ai_exp_remote.state import AgentError


@pytest.mark.parametrize('existing_directory', [False, True])
def test_missing_results_remains_optional_data_with_task_selection(tmp_path, existing_directory):
    root = tmp_path / 'run'
    if existing_directory:
        root.mkdir()
    result = read_results({'path': str(root), 'task': 'math_svamp'})
    entry = result['files']['results.json']
    assert entry == {'status': 'missing', 'reason': 'file_missing',
                     'path': str(root / 'results.json'),
                     'requested_task': 'math_svamp', 'available_tasks': []}
    assert not root.exists() or existing_directory


def test_uncreated_run_returns_all_missing_files(tmp_path):
    result = read_results({'path': str(tmp_path / 'uncreated')})
    assert set(result['files']) == {'results.json', 'metrics.jsonl', 'run.json'}
    assert all(item['status'] == 'missing' and item['reason'] == 'file_missing'
               for item in result['files'].values())


def test_missing_task_preserves_source_metadata_without_echoing_results(tmp_path):
    raw = json.dumps({'tasks': {'copa': {'score': .8}, 'math/svamp': {'score': .7}}}).encode()
    (tmp_path / 'results.json').write_bytes(raw)
    entry = read_results({'path': str(tmp_path), 'task': 'math_svamp'})['files']['results.json']
    assert entry['status'] == 'missing' and entry['reason'] == 'task_missing'
    assert entry['requested_task'] == 'math_svamp'
    assert entry['available_tasks'] == ['copa', 'math/svamp']
    assert entry['size_bytes'] == len(raw)
    assert entry['sha256'] == hashlib.sha256(raw).hexdigest()
    assert 'data' not in entry and 'text' not in entry
    selected = read_results({'path': str(tmp_path), 'task': 'math/svamp'})['files']['results.json']
    assert selected['status'] == 'ok' and selected['data'] == {'tasks': {'math/svamp': {'score': .7}}}


@pytest.mark.parametrize('raw', [b'broken', b'{"score": NaN}', b'{"score": 1e999}', b'{"name":"\xff"}'])
def test_task_selection_preserves_invalid_source_error(tmp_path, raw):
    (tmp_path / 'results.json').write_bytes(raw)
    entry = read_results({'path': str(tmp_path), 'task': 'math_svamp'})['files']['results.json']
    assert entry['status'] == 'error' and entry['error']
    assert entry.get('reason') != 'task_missing'
    assert entry['requested_task'] == 'math_svamp' and entry['available_tasks'] == []


def test_task_selection_preserves_oversized_and_link_errors(tmp_path, monkeypatch):
    (tmp_path / 'results.json').write_text('{"tasks": {"math_svamp": {}}}')
    monkeypatch.setattr(run_results, 'MAX_JSON_BYTES', 2)
    entry = read_results({'path': str(tmp_path), 'task': 'math_svamp'})['files']['results.json']
    assert entry['status'] == 'error' and 'exceeds' in entry['error']
    (tmp_path / 'results.json').unlink()
    (tmp_path / 'results.json').symlink_to('/dev/zero')
    entry = read_results({'path': str(tmp_path), 'task': 'math_svamp'})['files']['results.json']
    assert entry['status'] == 'error'


def test_permission_failure_is_not_relabelled_missing(tmp_path, monkeypatch):
    real_open = os.open
    def denied(path, *args, **kwargs):
        if str(path).endswith('/results.json'):
            raise PermissionError('fixture permission denied')
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(run_results.os, 'open', denied)
    entry = read_results({'path': str(tmp_path), 'task': 'math_svamp'})['files']['results.json']
    assert entry['status'] == 'error' and 'permission denied' in entry['error']


@pytest.mark.parametrize('payload,code', [
    ({'path': 'relative'}, 'RESULT_PATH'),
    ({'path': '/invalid\0path'}, 'RESULT_PATH'),
    ({'path': None}, 'RESULT_PATH'),
    ({'path': '/missing', 'task': ''}, 'RESULT_TASK'),
    ({'path': '/missing', 'task': 'x', 'raw': True}, 'RESULT_OPTIONS'),
])
def test_invalid_options_still_raise_input_errors(payload, code):
    with pytest.raises(AgentError) as error:
        read_results(payload)
    assert error.value.code == code
