import json
import os
from pathlib import Path
import sys

import pytest

from ai_exp_remote import same_gpu_eval as protocol
from ai_exp_remote.launcher import build_launch
from ai_exp_remote.projects import validate_profile
from ai_exp_remote.state import AgentError

BUDGET = {'stages': 2, 'train_gib': 39.5, 'eval_gib': 19}


def test_default_only_compatible_fixed_fresh_h100(monkeypatch):
    monkeypatch.setattr(protocol, 'device', lambda _: ('NVIDIA H100 80GB', 'GPU-test', 80 * 1024))
    assert protocol.choose(BUDGET, [7])['uuid'] == 'GPU-test'
    assert protocol.choose(BUDGET, [7])['reserve_gib'] == 1
    assert protocol.choose(dict(BUDGET, reserve_gib=2), [7])['reserve_gib'] == 2
    assert protocol.choose(None, [7]) is None
    assert protocol.choose({'mode': 'serial'}, [7]) is None
    assert protocol.choose(BUDGET, [7], resumed=True) is None
    assert protocol.choose(BUDGET, [6, 7]) is None
    assert protocol.choose(BUDGET, [7], elastic=True) is None
    with pytest.raises(ValueError, match='one fixed'):
        protocol.choose(dict(BUDGET, mode='required'), [6, 7])
    monkeypatch.setattr(protocol, 'device', lambda _: ('NVIDIA A100', 'GPU-test', 80 * 1024))
    assert protocol.choose(BUDGET, [7]) is None
    assert protocol.choose(dict(BUDGET, mode='required'), [7])


@pytest.mark.parametrize('bad', [{}, {'stages': True}, {'stages': 257}, {'train_gib': True},
                                 {'eval_gib': float('nan')}, {'reserve_gib': 0}, {'mode': 'typo'}])
def test_validation(bad):
    value = dict(BUDGET, **bad) if bad else bad
    with pytest.raises(AgentError):
        validate_profile({'runtime': {'same_gpu_eval': value}})


def test_workbench_launch_retains_project_argv(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, 'device', lambda _: ('NVIDIA H100', 'GPU-picked', 80000))
    profile = validate_profile({'command': ['{python}', '{project_dir}/run.py', '--out', '{run_dir}'],
                                'runtime': {'same_gpu_eval': BUDGET}})
    run = {'run_id': 'r', 'schema': {'integration': profile, 'fields': []}, 'gpu_count': 1,
           'snapshot': {'path': str(tmp_path)}, 'remote_path': str(tmp_path/'out'),
           'parameters': {'training': {}}}
    spec = build_launch({'python': sys.executable}, run, [7])
    assert spec['argv'] == [sys.executable, str(tmp_path/'run.py'), '--out', str(tmp_path/'out')]
    assert spec['same_gpu_eval']['uuid'] == 'GPU-picked'
    assert spec['run_dir'] == str(tmp_path/'out')


PROJECT = """
import os
from pathlib import Path
from time import monotonic, sleep
import workbench_stage_eval as stage
base = Path(os.environ[stage.PREFIX + 'RUN'])
assert os.environ['CUDA_VISIBLE_DEVICES'] == 'GPU-test'
assert os.environ[stage.PREFIX + 'RESERVE_GIB'] == '1'
class CUDA:
    def device_count(self): return 1
    def mem_get_info(self, d): return 1 << 30, 80 << 30
    def set_per_process_memory_fraction(self, fraction, d):
        expected = 39.5 if stage.role() == 'train' else 19
        assert fraction == expected / 80
class Torch: cuda = CUDA()
stage.arm_torch(Torch)()
if stage.role() == 'train':
    publisher = stage.Publisher()
    base.mkdir()
    for n in range(3):
        path = base / str(n)
        part = path.with_suffix('.part')
        part.write_text(str(n))
        part.replace(path)
        publisher.publish(n, path)
        if not n:
            deadline = monotonic() + 5
            while not (base / 'eval-begun').exists() and monotonic() < deadline:
                sleep(.02)
            assert (base / 'eval-begun').exists(), 'inference never started'
    (base / 'train-finished').touch()
    publisher.close()
else:
    for n, path in stage.requests():
        assert path.read_text() == str(n)
        if not n:
            (base / 'eval-begun').touch()
            deadline = monotonic() + 5
            while not (base/'train-finished').exists() and monotonic() < deadline:
                sleep(.02)
            assert (base/'train-finished').exists(), 'train waited for evaluation'
"""


def spec(tmp_path):
    (tmp_path/'program.py').write_text(PROJECT)
    return {'same_gpu_eval': dict(BUDGET, uuid='GPU-test'), 'run_dir': str(tmp_path/'out'),
            'argv': [sys.executable, str(tmp_path/'program.py')], 'cwd': str(tmp_path),
            'env': dict(os.environ), 'launch_log': str(tmp_path/'launch.log')}


@pytest.mark.skipif(os.name != 'posix', reason='Uses POSIX descriptor handoff')
def test_real_child_process_overlap_and_frozen_stage_receipts(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, 'device', lambda _: ('H100', 'GPU-test', 80000))
    protocol.supervise(spec(tmp_path), Path(protocol.__file__).read_bytes())
    receipt = tmp_path/'same-gpu-eval'
    assert json.loads((receipt/'terminal.json').read_text()) == {'exit_codes': {'eval': 0, 'train': 0}, 'error': None}
    assert all((receipt/f'evaluated-{n}.json').is_file() for n in range(3))


def test_budget_refusal_before_any_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, 'device', lambda _: ('H100', 'GPU-test', 60000))
    with pytest.raises(RuntimeError, match='59.5 GiB'):
        protocol.supervise(spec(tmp_path), Path(protocol.__file__).read_bytes())
    assert not (tmp_path/'same-gpu-eval').exists()


@pytest.mark.skipif(os.name != 'posix', reason='Uses POSIX descriptor handoff')
def test_evaluator_failure_does_not_mark_run_success(tmp_path, monkeypatch):
    monkeypatch.setattr(protocol, 'device', lambda _: ('H100', 'GPU-test', 80000))
    cfg = spec(tmp_path)
    (tmp_path/'program.py').write_text("raise SystemExit(12)\n")
    with pytest.raises(RuntimeError, match='worker failed'):
        protocol.supervise(cfg, Path(protocol.__file__).read_bytes())
    assert json.loads((tmp_path/'same-gpu-eval/terminal.json').read_text())['error']


def test_worker_rejects_just_below_one_gib(tmp_path, monkeypatch):
    from types import SimpleNamespace
    for k, v in {'ROLE': 'train', 'CAP_GIB': '39.5', 'RESERVE_GIB': '1',
                 'DIRECTORY': str(tmp_path)}.items():
        monkeypatch.setenv(protocol.PREFIX + k, v)
    free = 1 << 30
    cuda = SimpleNamespace(device_count=lambda: 1,
                           mem_get_info=lambda _: (free, 80 << 30),
                           set_per_process_memory_fraction=lambda *_: None)
    guard = protocol.arm_torch(SimpleNamespace(cuda=cuda))
    guard()
    free -= 1
    with pytest.raises(RuntimeError, match='below 1 GiB'):
        guard()
