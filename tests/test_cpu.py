from pathlib import Path

import pytest

from shedguard.cpu import CpuSampler, read_usage_usec

REQUEST_M = 250  # 0.25 cores


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeCgroup:
    """A cpu.stat whose usage_usec grows at `rate_cores` of real (fake-clock) time.

    `read_delay_s` advances the clock during each read, to simulate slow reads.
    """

    def __init__(self, clock: FakeClock, rate_cores: float, read_delay_s: float = 0.0) -> None:
        self.clock = clock
        self.rate_cores = rate_cores
        self.read_delay_s = read_delay_s
        self.usage_usec = 0.0
        self._last_t = clock.t
        self.fail = False

    def _advance(self) -> None:
        self.usage_usec += (self.clock.t - self._last_t) * self.rate_cores * 1_000_000
        self._last_t = self.clock.t

    def read_text(self) -> str:
        if self.fail:
            raise OSError("simulated read failure")
        self.clock.t += self.read_delay_s
        self._advance()
        return f"usage_usec {int(self.usage_usec)}\nuser_usec 0\nsystem_usec 0\nnr_periods 0\n"


def make(cgroup: FakeCgroup, clock: FakeClock) -> CpuSampler:
    return CpuSampler(request_millicores=REQUEST_M, stat_path=cgroup, clock=clock)  # type: ignore[arg-type]


def tick(sampler: CpuSampler, clock: FakeClock, n: int, dt: float = 0.1) -> None:
    for _ in range(n):
        clock.t += dt
        sampler.sample_once()


def test_reads_usage_usec_from_real_file_format(tmp_path: Path):
    p = tmp_path / "cpu.stat"
    p.write_text(
        "usage_usec 123456\nuser_usec 100000\nsystem_usec 23456\nnr_periods 10\n"
        "nr_throttled 2\nthrottled_usec 500\n"
    )
    assert read_usage_usec(p) == 123456


def test_missing_usage_usec_raises(tmp_path: Path):
    p = tmp_path / "cpu.stat"
    p.write_text("user_usec 1\n")
    with pytest.raises(ValueError):
        read_usage_usec(p)


@pytest.mark.parametrize("rate_cores, expected_u", [(0.0, 0.0), (0.175, 0.70), (0.25, 1.0),
                                                     (0.125, 0.50), (0.2425, 0.97)])
def test_utilization_is_cpu_over_request(rate_cores, expected_u):
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 15)
    assert s.utilization() == pytest.approx(expected_u, abs=1e-6)


def test_window_is_about_one_second():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.0)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 30)  # 3 s idle
    cg.rate_cores = 0.25
    tick(s, clock, 10)  # 1 s at full request
    assert s.utilization() == pytest.approx(1.0, abs=1e-6)
    cg.rate_cores = 0.0
    tick(s, clock, 5)  # half of the window idle
    assert s.utilization() == pytest.approx(0.5, abs=1e-6)
    tick(s, clock, 5)
    assert s.utilization() == pytest.approx(0.0, abs=1e-6)


def test_slow_reads_still_give_correct_u():
    # Each read takes 0.4 s and the loop wakes every 0.1 s: real spacing is 0.5 s,
    # not the nominal 0.1 s. u must still be 0.70 (assuming 0.1 s would give 3.5).
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.175, read_delay_s=0.4)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 10)
    assert s.utilization() == pytest.approx(0.70, abs=1e-6)


def test_irregular_sample_spacing():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.2)
    s = make(cg, clock)
    s.sample_once()
    for dt in (0.05, 0.3, 0.1, 0.7, 0.02, 0.4, 0.1):
        clock.t += dt
        s.sample_once()
    assert s.utilization() == pytest.approx(0.8, abs=1e-6)


def test_no_data_means_zero():
    clock = FakeClock()
    s = make(FakeCgroup(clock, 0.25), clock)
    assert s.utilization() == 0.0
    s.sample_once()
    assert s.utilization() == 0.0  # one sample is not a rate


def test_read_errors_are_counted_and_do_not_raise():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.2)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 10)
    cg.fail = True
    tick(s, clock, 3)
    assert s.read_errors == 3
    assert s.utilization() == pytest.approx(0.8, abs=1e-6)  # last good reading
    cg.fail = False
    tick(s, clock, 10)
    assert s.utilization() == pytest.approx(0.8, abs=1e-6)


def test_stale_readings_fail_open():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.25)
    s = make(cg, clock)
    s.sample_once()
    tick(s, clock, 10)
    assert s.utilization() == pytest.approx(1.0, abs=1e-6)
    cg.fail = True
    tick(s, clock, 31)  # 3.1 s without a good reading
    assert s.utilization() == 0.0


class FakeStop:
    """Stands in for threading.Event: wait() returns False n times, then True."""

    def __init__(self, n: int) -> None:
        self.remaining = n
        self.waits: list[float] = []

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        if self.remaining == 0:
            return True
        self.remaining -= 1
        return False


def test_run_loop_samples_every_interval_and_survives_errors():
    clock = FakeClock()
    cg = FakeCgroup(clock, rate_cores=0.2)
    s = make(cg, clock)
    calls = {"n": 0}
    original = cg.read_text

    def flaky() -> str:
        calls["n"] += 1
        clock.t += 0.1
        if calls["n"] in (3, 4):
            raise OSError("flaky")
        return original()

    cg.read_text = flaky  # type: ignore[method-assign]
    stop = FakeStop(n=12)
    s.run(stop)  # type: ignore[arg-type]
    assert calls["n"] == 13  # one immediate sample + 12 loop iterations
    assert all(w == 0.1 for w in stop.waits)
    assert s.read_errors == 2
    assert s.utilization() == pytest.approx(0.8, abs=1e-6)


def test_rejects_non_positive_request():
    with pytest.raises(ValueError):
        CpuSampler(request_millicores=0)
