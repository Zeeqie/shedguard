"""INC-4: no shedding and not ready until one full post-startup CPU window; stale gauge."""

import pytest
from fastapi.testclient import TestClient

from shedguard.app import create_app
from shedguard.cpu import CpuSampler
from tests.test_cpu import REQUEST_M, FakeCgroup, FakeClock, make, tick

SHOP = ["/checkout", "/search", "/recommendations", "/analytics"]


def sampler_app(sampler: CpuSampler):
    app = create_app(
        utilization=sampler.utilization,
        ready=sampler.warmed_up,
        cpu_stale=sampler.stale,
        work_ms=0.0,
    )
    return TestClient(app), app


def gauge(app, name: str) -> float:
    return app.state.metrics.registry.get_sample_value(name)


# --- sampler ---

def test_u_is_zero_until_first_full_window():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.25)  # really at 100% of request
    s = make(cg, clock)
    s.begin()
    s.sample_once()
    for _ in range(9):
        tick(s, clock, 1)
        assert not s.warmed_up()
        assert s.utilization() == 0.0
    tick(s, clock, 1)  # 1.0 s after the first post-startup sample
    assert s.warmed_up()
    assert s.utilization() == pytest.approx(1.0, abs=1e-6)


def test_startup_cpu_before_begin_never_counts():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.25)
    s = make(cg, clock)
    # "Startup": busy CPU, sampled before begin() (worst case: old samples exist).
    s.sample_once()
    tick(s, clock, 20)
    cg.rate_cores = 0.0  # startup done, pod idle
    s.begin()
    s.sample_once()
    tick(s, clock, 1)
    assert s.utilization() == 0.0  # warming up, old samples gone
    tick(s, clock, 9)
    assert s.warmed_up()
    assert s.utilization() == pytest.approx(0.0, abs=1e-9)


def test_startup_cpu_already_in_the_counter_never_counts():
    # The counter is cumulative: 2 s of startup CPU is already in usage_usec
    # at the first post-startup read. Only deltas after begin() count.
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.0)
    cg.usage_usec = 2_000_000
    s = make(cg, clock)
    s.begin()
    s.sample_once()
    tick(s, clock, 10)
    assert s.warmed_up()
    assert s.utilization() == pytest.approx(0.0, abs=1e-9)


def test_warmup_window_starts_at_first_successful_read():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.2)
    s = make(cg, clock)
    s.begin()
    cg.fail = True
    tick(s, clock, 5)  # 0.5 s of failed reads
    cg.fail = False
    tick(s, clock, 10)  # first good read + 9 more: 0.9 s span
    assert not s.warmed_up()
    tick(s, clock, 1)  # 1.0 s after the first good read
    assert s.warmed_up()
    assert s.utilization() == pytest.approx(0.8, abs=1e-6)


def test_begin_restarts_warmup():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.2)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 10)
    assert s.warmed_up()
    s.begin()
    assert not s.warmed_up()
    assert s.utilization() == 0.0


# --- app: readiness and shedding during warm-up ---

def test_readyz_503_then_200():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.1)
    s = make(cg, clock)
    client, _ = sampler_app(s)
    s.begin()
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"ok": False, "reason": "cpu window warming up"}
    s.sample_once()
    tick(s, clock, 9)
    assert client.get("/readyz").status_code == 503
    tick(s, clock, 1)
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_livez_is_200_while_warming_up():
    clock = FakeClock()
    s = make(FakeCgroup(clock, rate_cores=0.25), clock)
    client, _ = sampler_app(s)
    s.begin()
    assert client.get("/livez").status_code == 200


def test_no_shed_before_first_clean_window():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.25)  # true u = 1.0: every priority would be shed
    s = make(cg, clock)
    client, app = sampler_app(s)
    s.begin()
    s.sample_once()
    for _ in range(9):
        tick(s, clock, 1)
        for path in SHOP:
            assert client.get(path).status_code == 200
    for p in ("critical", "degraded", "best_effort", "bulk"):
        assert app.state.metrics.registry.get_sample_value(
            "shedguard_shed_total", {"priority": p}) == 0
    tick(s, clock, 1)  # first clean window complete: now the real u applies
    for path in SHOP:
        assert client.get(path).status_code == 503


def test_lifespan_starts_and_stops_sampler():
    events = []

    class RecordingSampler:
        def start(self) -> None:
            events.append("start")

        def stop(self) -> None:
            events.append("stop")

    app = create_app(utilization=lambda: 0.0, sampler=RecordingSampler(), work_ms=0.0)  # type: ignore[arg-type]
    with TestClient(app) as client:
        assert events == ["start"]
        client.get("/checkout")
    assert events == ["start", "stop"]


# --- stale gauge (fail open made visible) ---

def test_stale_gauge_tracks_successful_reads():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.25)
    s = make(cg, clock)
    client, app = sampler_app(s)
    s.begin()
    s.sample_once()
    tick(s, clock, 10)
    client.get("/metrics")
    assert gauge(app, "shedguard_cpu_sampler_stale") == 0.0
    assert gauge(app, "shedguard_cpu_utilization") == pytest.approx(1.0, abs=1e-6)

    cg.fail = True
    tick(s, clock, 29)  # 2.9 s since the last good read: not yet stale
    assert gauge(app, "shedguard_cpu_sampler_stale") == 0.0
    tick(s, clock, 2)  # 3.1 s
    assert gauge(app, "shedguard_cpu_sampler_stale") == 1.0
    assert gauge(app, "shedguard_cpu_utilization") == 0.0
    assert "shedguard_cpu_sampler_stale 1.0" in client.get("/metrics").text
    assert client.get("/checkout").status_code == 200  # fail open: nothing shed

    cg.fail = False
    tick(s, clock, 1)
    assert gauge(app, "shedguard_cpu_sampler_stale") == 0.0


def test_stale_when_no_read_ever_succeeds(tmp_path):
    clock = FakeClock()
    s = CpuSampler(request_millicores=REQUEST_M, stat_path=tmp_path / "missing", clock=clock)
    _, app = sampler_app(s)
    s.begin()
    tick(s, clock, 29)  # 2.9 s
    assert gauge(app, "shedguard_cpu_sampler_stale") == 0.0
    tick(s, clock, 2)  # 3.1 s
    assert gauge(app, "shedguard_cpu_sampler_stale") == 1.0
    assert s.read_errors == 31


def test_stale_gauge_is_zero_without_a_sampler():
    app = create_app(utilization=lambda: 0.0, work_ms=0.0)
    assert gauge(app, "shedguard_cpu_sampler_stale") == 0.0
