from ai_exp_app.analysis.matrix_lanes import live_slots, positions


def test_markers_track_each_lane_and_require_exact_boundaries():
    rows = [dict(marker='GPU ' + str(lane) + ' trial-' + str(step), lane=str(lane), position=step)
            for lane in (2, 3) for step in range(3)]
    log = ('GPU 2 trial-0 train\nGPU 3 trial-0 evaluate\nGPU 3 trial-1 train\n'
           'GPU 2 trial-20 train\nGPU 2 trial-1 ev')
    assert positions(rows, log) == {'GPU 2 trial-0': 'current', 'GPU 2 trial-1': 'waiting',
        'GPU 2 trial-2': 'waiting', 'GPU 3 trial-0': 'past', 'GPU 3 trial-1': 'current', 'GPU 3 trial-2': 'waiting'}
    assert positions(rows, 'noise\n') == {}


def test_coalesces_log_reads_per_attempt(monkeypatch, tmp_path):
    from ai_exp_app.config import Config
    calls = []
    def read(profile, run):
        calls.append(run)
        return 'sample-one start\n'
    monkeypatch.setattr('ai_exp_app.analysis.matrix_lanes._read', read)
    profile = Config(tmp_path, tmp_path / 'cache')
    row = [dict(marker='sample-one', lane='0', position=0)]
    import time
    for attempt in ('a', 'a', 'b'):
        until=time.monotonic()+2
        while live_slots(profile,'run1',{'attempt_id':attempt},row)!={'sample-one':'current'}:
            assert time.monotonic()<until
            time.sleep(.005)
    assert calls == ['run1', 'run1']


def test_slow_log_never_holds_matrix_or_another_machine(monkeypatch,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from ai_exp_app.config import Config
    entered,release,other = Event(),Event(),Event()
    def read(profile,run):
        if run=='blocked':
            entered.set()
            release.wait(5)
        else:
            other.set()
        return 'line start\n'
    monkeypatch.setattr('ai_exp_app.analysis.matrix_lanes._read',read)
    a,b=(Config(tmp_path/k,tmp_path/k/'cache') for k in ('a','b'))
    row=[dict(marker='line',lane='0',position=0)]
    pool=ThreadPoolExecutor(1)
    try:
        future=pool.submit(live_slots,a,'blocked',{'attempt_id':'x'},row)
        assert entered.wait(2)
        assert future.result(timeout=.1)=={}
        live_slots(b,'other',{'attempt_id':'y'},row)
        assert other.wait(1)
    finally:
        release.set()
        pool.shutdown()
