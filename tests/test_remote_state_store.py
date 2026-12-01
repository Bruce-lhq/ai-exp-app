import json
import pytest
from ai_exp_remote.state import Store


def test_write_false_skips_persistence(tmp_path):
    store = Store(tmp_path)
    with store.transaction(write=False) as state:
        state['runs']['x'] = {'id': 'x'}
        state['revision'] = 9
    assert not (tmp_path / 'state.json').exists()


def test_default_transaction_persists_and_noop_bumps_nothing(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as state:
        state['runs']['x'] = {'id': 'x'}
    data = json.loads((tmp_path / 'state.json').read_text())
    assert 'x' in data['runs'] and data['revision'] == 1
    with store.transaction() as state:
        pass
    assert json.loads((tmp_path / 'state.json').read_text())['revision'] == 1


def test_write_true_forces_write_without_changes(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as state:
        state['runs']['x'] = {'id': 'x'}
    with store.transaction(write=True) as state:
        pass
    assert json.loads((tmp_path / 'state.json').read_text())['revision'] == 2


def test_persisted_state_survives_reopen(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as state:
        state['runs']['x'] = {'id': 'x', 'status': 'running'}
    with Store(tmp_path).transaction() as state:
        assert state['runs']['x']['status'] == 'running'


def test_requests_and_events_are_trimmed_on_write(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as state:
        for i in range(260):
            state['requests'][f'r{i}'] = {'digest': 'd', 'result': None}
        state['events'] = [{'seq': i} for i in range(700)]
    data = json.loads((tmp_path / 'state.json').read_text())
    assert len(data['requests']) == 200
    assert list(data['requests'])[0] == 'r60'
    assert len(data['events']) == 500
    assert data['events'][0]['seq'] == 200


def test_readonly_transaction_after_trim_still_sees_trimmed_view(tmp_path):
    store = Store(tmp_path)
    with store.transaction() as state:
        state['events'] = [{'seq': i} for i in range(700)]
    seen = None
    with store.transaction(write=False) as state:
        seen = len(state['events'])
    assert seen == 500
