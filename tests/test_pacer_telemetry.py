import threading

import pytest

from screenlink.capture.lag_guard import LagGuard
from screenlink.capture.pacer import FramePacer, RateMeter
from screenlink.capture.telemetry import RollingStat, Telemetry


def test_pacer_fixed_grid_30fps(clock):
    p = FramePacer(30, clock=clock)
    assert p.next_delay() == pytest.approx(0)  # first frame immediately
    clock.advance(0.005)                       # this frame ran 5 ms late...
    assert p.next_delay() == pytest.approx(1 / 30 - 0.005)  # ...grid unchanged
    clock.advance(1 / 30 - 0.005)
    assert p.next_delay() == pytest.approx(1 / 30)


def test_pacer_drops_missed_ticks_instead_of_bursting(clock):
    p = FramePacer(60, clock=clock)
    p.next_delay()
    clock.advance(0.2)  # stall ~12 frames
    d = p.next_delay()
    assert p.missed_ticks >= 10
    assert -1 / 60 <= d <= 1 / 60  # back on the grid, not 12 frames "due"
    clock.advance(1 / 60)
    assert p.next_delay() > -1 / 60


def test_pacer_live_switch_30_to_60(clock):
    p = FramePacer(30, clock=clock)
    assert p.interval == pytest.approx(1 / 30)
    p.set_fps(60)
    assert p.fps == pytest.approx(60)
    assert p.next_delay() == pytest.approx(1 / 60)
    with pytest.raises(ValueError):
        p.set_fps(0)


def test_pacer_wait_respects_stop_event():
    p = FramePacer(1)
    ev = threading.Event()
    ev.set()
    p.next_delay()
    assert p.wait(ev) is False


def test_pacer_real_rate_close_to_target():
    import time
    p = FramePacer(60)
    n = 0
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 0.5:
        p.wait()
        n += 1
    assert 25 <= n <= 33  # ~30 ticks in 0.5 s


def test_rate_meter(clock):
    m = RateMeter(1.0, clock)
    for _ in range(30):
        m.add(1)
        clock.advance(1 / 30)
    assert m.rate() == pytest.approx(30, abs=1.5)
    clock.advance(2)
    assert m.rate() == 0


def test_rolling_stat():
    s = RollingStat(5)
    for v in [1, 2, 3, 4, 100]:
        s.add(v)
    assert s.avg() == pytest.approx(22)
    assert s.max() == 100
    assert s.pct(50) == 3
    s.add(5)  # window slides
    assert len(s) == 5 and s.max() == 100


def test_telemetry_snapshot(clock):
    t = Telemetry(clock)
    t.target_fps = 60
    for _ in range(60):
        t.record_frame(10_000, partial=False, capture_ms=2, encode_ms=5, send_ms=1)
        clock.advance(1 / 60)
    t.drop(3)
    t.unchanged()
    snap = t.snapshot()
    assert snap["target_fps"] == 60
    assert snap["actual_fps"] == pytest.approx(60, abs=2)
    assert snap["frames_dropped"] == 3 and snap["frames_unchanged"] == 1
    assert snap["encode_ms"]["avg"] == 5
    assert snap["mbps"] == pytest.approx(60 * 10_000 * 8 / 1e6, rel=0.05)


def test_lag_guard_steps_down_quality_then_scale_and_recovers():
    g = LagGuard(fps=60, quality=70, scale=0.75, min_quality=50, min_scale=0.5, window=5, recover_windows=2)
    budget = 1000 / 60
    changed = [g.observe(budget * 1.5) for _ in range(5)]
    assert changed[-1] and g.effective() == (60, 0.75)
    for _ in range(5):
        g.observe(budget * 1.5)
    assert g.effective() == (50, 0.75)  # quality floor reached
    for _ in range(5):
        g.observe(budget * 1.5)
    assert g.effective() == (50, 0.5)  # then resolution, straight to the fast 1/2 factor
    for _ in range(50):
        g.observe(budget * 1.5)
    assert g.effective() == (50, 0.5)  # never below min_scale (0.5)
    for _ in range(100):
        g.observe(budget * 0.1)
    assert g.effective() == (70, 0.75)  # recovered, never above baseline


def test_lag_guard_disabled_is_manual_override():
    g = LagGuard(fps=30, quality=80, scale=1.0, window=2)
    g.set_enabled(False)
    for _ in range(20):
        assert g.observe(1000) is False
    assert g.effective() == (80, 1.0)
    g.set_enabled(True)
    for _ in range(2):
        g.observe(1000)
    assert g.effective()[0] == 70
    g.set_baseline(60, 90, 0.5)
    assert g.effective() == (90, 0.5)
