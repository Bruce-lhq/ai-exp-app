import json
import os

import pytest

from ai_exp_remote import matrix_files
from ai_exp_remote.state import AgentError, Store


def test_reads_only_registered_run_and_attempt_with_bounded_stable_files(tmp_path):
    state = tmp_path / 'state'
    run = tmp_path / 'run'
    run.mkdir()
    file = run/'results.json'
    file.write_text('[1]')
    entry = dict(run_id='r',project_id='p',path=str(run),attempt_id='one',name='results.json')
    with Store(state).transaction() as data:
        data['runs']['r'] = dict(project_id='p',remote_path=str(run),attempt_id='one')
    def read(item):
        return matrix_files.read_batch({'files':[item]},state)['items'][0]
    first = read(entry)
    assert first['data'] == [1]
    assert read(entry | {'known':first['stamp']})['status'] == 'unchanged'
    for changes in ({'run_id':'other'}, {'project_id':'other'}, {'path':str(tmp_path)}, {'attempt_id':'two'}):
        assert read(entry | changes)['status'] == 'error'
    with pytest.raises(AgentError):
        read(entry | {'name':'../elsewhere'})
    file.unlink()
    assert read(entry)['status'] == 'missing'
    file.write_bytes(b' ' * (matrix_files.LIMIT + 1))
    assert read(entry)['status'] == 'error'
    file.unlink()
    file.symlink_to(state/'state.json')
    assert read(entry)['status'] == 'error'
    run.rename(tmp_path/'moved')
    run.symlink_to(tmp_path/'moved', target_is_directory=True)
    assert read(entry)['status'] == 'error'


def test_frozen_trial_plan_and_other_physical_gpu_are_scoped_to_registered_run(tmp_path):
    from hashlib import sha256
    state,run,frozen=[tmp_path/n for n in ('state','run','frozen')]
    run.mkdir()
    frozen.mkdir()
    (run/'trials.json').write_text('[999]')
    (run/'gpu-4.json').write_text('[4]')
    plan=frozen/'trials.json'
    plan.write_text('[10]')
    with Store(state).transaction() as doc:
        doc['runs']['g']=dict(project_id='p',attempt_id=None,remote_path=str(run),
            snapshot=dict(path=str(frozen),manifest={'trials.json':sha256(plan.read_bytes()).hexdigest()}))
    def read(name):
        return matrix_files.read_batch({'files':[dict(run_id='g',project_id='p',attempt_id=None,
                   path=str(run),name=name)]},state)['items'][0]
    assert read('trials.json')['data']==[10] and read('gpu-4.json')['data']==[4]
    plan.write_text('[11]')
    assert read('trials.json')['status']=='error'
    with pytest.raises(AgentError):
        read('gpu-4.json/../state')
