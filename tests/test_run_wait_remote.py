import copy
import io
import json

import pytest

from ai_exp_remote import run_wait
from ai_exp_remote.state import AgentError, Store, emit


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    store = Store(root)
    run = {'id': 'r', 'run_id': 'r', 'project_id': 'p', 'display_name': 'Example',
           'created_at': 100.0, 'remote_path': '/runs/r', 'status': 'queued', 'attempts': []}
    with store.transaction() as state:
        state['runs']['r'] = run
        emit(state, 'accepted', run)
    monkeypatch.setattr(run_wait, 'scheduler_alive', lambda root: True)
    return root, store


def update(store, status, attempt=None, code=None, kind=None):
    with store.transaction() as state:
        run = state['runs']['r']
        run['status'] = status
        if attempt is not None:
            run['attempt_id'] = attempt
            item = next((item for item in run['attempts'] if item['attempt_id'] == attempt), None)
            if item is None:
                item = {'attempt_id': attempt, 'started_at': 110.0}
                run['attempts'].append(item)
            if status in run_wait.TERMINAL:
                run.update(exit={'exit_code': code} if code is not None else None, ended_at=120.0)
                item.update(status=status, exit=run['exit'], ended_at=120.0)
        emit(state, kind or status, run)


def receive(root, **request):
    frames = []
    result = run_wait.wait_run(root, {'version': 1, 'run_id': 'r', **request},
                               lambda value: frames.append(copy.deepcopy(value)))
    return result, frames


def advance(monkeypatch, changes):
    pending = iter(changes)

    def sleep(seconds):
        assert seconds == 1
        try:
            change = next(pending)
        except StopIteration:
            pytest.fail('Wait continued after all expected changes')
        change()

    monkeypatch.setattr(run_wait.time, 'sleep', sleep)


@pytest.mark.parametrize('status,code,success', [
    ('completed', 0, True), ('failed', 7, False), ('failed', None, False),
    ('stopped', -15, False), ('paused', -15, False),
])
def test_existing_terminal_returns_verified_outcome_without_scheduler(cloud, monkeypatch, status, code, success):
    root, store = cloud
    update(store, 'running', 'a', kind='started')
    update(store, status, 'a', code)
    monkeypatch.setattr(run_wait, 'scheduler_alive', lambda root: pytest.fail('Terminal run needs no scheduler'))
    result, frames = receive(root)
    assert result['status'] == status and result['exit_code'] == code and result['success'] is success
    assert result['attempt_id'] == 'a'
    assert [frame['type'] for frame in frames] == ['accepted', 'complete']
    if status == 'failed' and code is None:
        assert 'evidence' in result['error']


def test_queue_binds_once_then_waits_for_success(cloud, monkeypatch):
    root, store = cloud
    advance(monkeypatch, [lambda: update(store, 'running', 'a', kind='started'),
                          lambda: update(store, 'completed', 'a', 0)])
    result, frames = receive(root, expected={'project_id': 'p', 'remote_path': '/runs/r', 'created_at': 100.0})
    assert result['success']
    assert [frame['type'] for frame in frames] == ['accepted', 'bound', 'complete']
    assert frames[0]['cursor']['attempt_id'] is None
    assert frames[1]['cursor']['attempt_id'] == 'a'


def test_queued_resume_ignores_previous_attempt_and_stale_exit(cloud, monkeypatch):
    root, store = cloud
    update(store, 'failed', 'old', 8)
    update(store, 'queued', kind='accepted')
    advance(monkeypatch, [lambda: update(store, 'running', 'new', kind='started'),
                          lambda: update(store, 'completed', 'new', 0)])
    result, frames = receive(root)
    assert result['success'] and result['attempt_id'] == 'new'
    assert frames[0]['run']['exit_code'] is None
    assert frames[1]['run']['exit_code'] is None
    assert frames[0]['cursor']['baseline_attempts'] == ['old']


@pytest.mark.parametrize('old_status', ['failed', 'stopped'])
def test_queued_cancellation_does_not_report_old_attempt_exit(cloud, monkeypatch, old_status):
    root, store = cloud
    update(store, 'running', 'old', kind='started')
    update(store, old_status, 'old', 8)
    update(store, 'queued', kind='accepted')
    advance(monkeypatch, [lambda: update(store, 'stopped')])
    result, _ = receive(root)
    assert result['status'] == 'stopped' and result['attempt_id'] is None and result['exit_code'] is None
    # A new waiter sees the same queue cancellation, not the previous failure.
    assert receive(root)[0] == result


def test_pinned_attempt_finishes_even_if_run_was_resumed_before_next_observation(cloud, monkeypatch):
    root, store = cloud
    update(store, 'running', 'old', kind='started')

    def finish_and_resume():
        update(store, 'failed', 'old', 7)
        update(store, 'queued', kind='accepted')
        update(store, 'running', 'new', kind='started')

    advance(monkeypatch, [finish_and_resume])
    result, _ = receive(root)
    assert result['status'] == 'failed' and result['exit_code'] == 7 and result['attempt_id'] == 'old'


def test_queued_attempt_that_finishes_and_resumes_still_returns_original_attempt(cloud, monkeypatch):
    root, store = cloud

    def run_and_resume():
        update(store, 'running', 'first', kind='started')
        update(store, 'failed', 'first', 7)
        update(store, 'queued', kind='accepted')
        update(store, 'running', 'second', kind='started')

    advance(monkeypatch, [run_and_resume])
    result, frames = receive(root)
    assert result['attempt_id'] == 'first' and result['exit_code'] == 7
    assert [frame['type'] for frame in frames] == ['accepted', 'bound', 'complete']


def test_cancelled_queue_then_resumed_before_start_is_not_followed(cloud, monkeypatch):
    root, store = cloud

    def cancel_and_replace():
        update(store, 'stopped')
        update(store, 'queued', kind='accepted')
        update(store, 'running', 'replacement', kind='started')

    advance(monkeypatch, [cancel_and_replace])
    with pytest.raises(AgentError) as error:
        receive(root)
    assert error.value.code == 'RUN_WAIT_CHANGED'


def test_reconnect_keeps_bound_attempt_and_checks_run_identity(cloud, monkeypatch):
    root, store = cloud
    update(store, 'running', 'old', kind='started')
    cursor = None

    def disconnected(frame):
        nonlocal cursor
        cursor = frame['cursor']
        raise BrokenPipeError('channel closed')

    with pytest.raises(BrokenPipeError):
        run_wait.wait_run(root, {'version': 1, 'run_id': 'r'}, disconnected)
    update(store, 'completed', 'old', 0)
    update(store, 'queued', kind='accepted')
    update(store, 'running', 'new', kind='started')
    result, _ = receive(root, cursor=cursor)
    assert result['attempt_id'] == 'old' and result['success']
    with store.transaction() as state:
        state['runs']['r']['created_at'] = 200
    with pytest.raises(AgentError) as error:
        receive(root, cursor=cursor)
    assert error.value.code == 'RUN_WAIT_IDENTITY'


def test_no_state_changes_emit_heartbeats_without_repeated_state_reads(cloud, monkeypatch):
    root, store = cloud
    now, reads = [0], []
    original = run_wait.read_run

    def read(*args):
        reads.append(True)
        return original(*args)

    monkeypatch.setattr(run_wait, 'read_run', read)
    monkeypatch.setattr(run_wait.time, 'monotonic', lambda: now[0])

    def sleep(seconds):
        now[0] += 1
        if now[0] == 16:
            update(store, 'stopped')

    monkeypatch.setattr(run_wait.time, 'sleep', sleep)
    result, frames = receive(root)
    assert len(reads) == 2 and result['status'] == 'stopped'
    assert [frame['type'] for frame in frames] == ['accepted', 'heartbeat', 'complete']


@pytest.mark.parametrize('code', [None, 2, True])
def test_completed_without_real_zero_exit_is_not_success(cloud, code):
    root, store = cloud
    update(store, 'completed', 'a', code)
    with pytest.raises(AgentError) as error:
        receive(root)
    assert error.value.code == 'RUN_WAIT_UNVERIFIED'


def test_missing_scheduler_reports_unknown_outcome_without_starting_it(cloud, monkeypatch):
    root, _ = cloud
    now = [0]
    monkeypatch.setattr(run_wait, 'scheduler_alive', lambda root: False)
    monkeypatch.setattr(run_wait.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(run_wait.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))
    with pytest.raises(AgentError) as error:
        receive(root)
    assert error.value.code == 'RUN_WAIT_UNAVAILABLE'
    assert now[0] == 3


def test_startup_failure_does_not_reuse_previous_attempt_exit(cloud):
    root, store = cloud
    update(store, 'completed', 'old', 0)
    update(store, 'queued', kind='accepted')
    with store.transaction() as state:
        state['runs']['r'].update(status='failed', attempt_id='new', error='launch_failed: missing program')
    result, _ = receive(root)
    assert result['status'] == 'failed' and result['exit_code'] is None
    assert result['attempt_id'] == 'new' and result['error'] == 'launch_failed: missing program'


def test_missing_run_external_run_and_mismatched_source_are_rejected(cloud):
    root, store = cloud
    for request, code in [({'run_id': 'missing'}, 'RUN_NOT_FOUND'),
                          ({'run_id': 'external-x'}, 'RUN_WAIT_EXTERNAL'),
                          ({'expected': {'state_dir': str(root / 'other')}}, 'RUN_WAIT_IDENTITY'),
                          ({'expected': {'project_id': 'different'}}, 'RUN_WAIT_IDENTITY')]:
        with pytest.raises(AgentError) as error:
            receive(root, **request)
        assert error.value.code == code


def test_pruned_queue_events_fail_closed(cloud, monkeypatch):
    root, store = cloud

    def prune():
        with store.transaction() as state:
            state['seq'] = 900
            state['events'] = [{'seq': 900, 'kind': 'other', 'run_id': 'other'}]

    advance(monkeypatch, [prune])
    with pytest.raises(AgentError) as error:
        receive(root)
    assert error.value.code == 'RUN_WAIT_CHANGED'


def test_main_emits_protocol_only_and_preserves_error_code(cloud, monkeypatch, capsys):
    root, _ = cloud
    monkeypatch.setenv('AI_EXP_REMOTE_ROOT', str(root))
    monkeypatch.setattr(run_wait.sys, 'stdin', io.StringIO('{"version":1,"run_id":"missing"}\n'))
    run_wait.main()
    result = capsys.readouterr()
    assert json.loads(result.out)['code'] == 'RUN_NOT_FOUND' and not result.err


def test_many_waits_share_state_reads_and_isolate_missing_run(cloud, monkeypatch, capsys):
    root, store = cloud
    with store.transaction() as state:
        state['runs']['s'] = {**state['runs']['r'], 'id': 's', 'run_id': 's', 'remote_path': '/runs/s',
                              'status': 'completed', 'attempt_id': 's1', 'exit': {'exit_code': 0}}
    original = Store.transaction
    reads = []

    def transaction(self, write=None):
        if write is False:
            reads.append(True)
        return original(self, write=write)

    monkeypatch.setattr(Store, 'transaction', transaction)
    advance(monkeypatch, [lambda: update(store, 'running', 'r1', kind='started'),
                          lambda: update(store, 'completed', 'r1', 0)])
    request = {'version': 2, 'runs': [{'version': 1, 'run_id': name} for name in ('r', 'missing', 's')]}
    monkeypatch.setenv('AI_EXP_REMOTE_ROOT', str(root))
    monkeypatch.setattr(run_wait.sys, 'stdin', io.StringIO(json.dumps(request) + '\n'))
    run_wait.main()
    frames = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(reads) == 3  # Three state changes, not one transaction per run.
    assert [(frame['run_id'], frame['type']) for frame in frames] == [
        ('r', 'accepted'), ('missing', 'error'), ('s', 'accepted'), ('s', 'complete'),
        ('r', 'bound'), ('r', 'complete'),
    ]
    assert frames[1]['code'] == 'RUN_NOT_FOUND'
    assert frames[-1]['cursor']['attempt_id'] == 'r1'


def test_many_waits_disconnect_without_altering_experiments(cloud, monkeypatch):
    root, store = cloud
    monkeypatch.setattr(run_wait, 'scheduler_alive', lambda root: pytest.fail('Stream already disconnected'))

    def disconnected(frame):
        assert frame['type'] == 'accepted' and frame['run_id'] == 'r'
        raise BrokenPipeError('client disconnected')

    request = {'version': 2, 'runs': [{'version': 1, 'run_id': name} for name in ('r', 'missing')]}
    with pytest.raises(BrokenPipeError):
        run_wait.wait_many(root, request, disconnected)
    with store.transaction(write=False) as state:
        assert state['runs']['r']['status'] == 'queued'
        assert [event['kind'] for event in state['events']] == ['accepted']


def test_many_waits_rejects_duplicate_routing_id_before_watching(cloud):
    root, _ = cloud
    row = {'version': 1, 'run_id': 'r'}
    with pytest.raises(AgentError) as error:
        run_wait.wait_many(root, {'version': 2, 'runs': [row, row]}, lambda _: pytest.fail('Ambiguous routing'))
    assert error.value.code == 'RUN_WAIT_REQUEST'


def test_scheduler_lock_probe_does_not_create_state(tmp_path):
    assert not run_wait.scheduler_alive(tmp_path)
    assert list(tmp_path.iterdir()) == []
    path = tmp_path / 'daemon.lock'
    path.touch()
    assert not run_wait.scheduler_alive(tmp_path)
    import fcntl
    with path.open('r') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        assert run_wait.scheduler_alive(tmp_path)
