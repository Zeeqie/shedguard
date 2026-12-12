"""Pod CPU utilisation from cgroup v2, sampled on a background thread.

u = CPU time used over the last ~1 s / elapsed time / CPU request.

The sampler runs on its own thread every 100 ms. It does not depend on requests
arriving or being served, so it keeps producing fresh readings while the request
queue is overloaded (INC-2: a CPU reading taken through the overloaded path stopped
arriving exactly when it was needed).

Timing uses the clock value taken right after each read, never the nominal interval,
so a slow read (or a late wake-up under GIL contention) stretches the measured span
instead of distorting u.

Warm-up (INC-4): begin() is called once app startup has finished and discards every
earlier sample, so interpreter/import CPU can never be inside a window. Until one full
window of post-startup samples exists, utilization() is 0.0 (fail open) and
warmed_up() is False; the app's /readyz returns 503 until then.

Staleness: if no read has succeeded for stale_after_s, stale() is True and
utilization() is 0.0 (fail open: a broken sensor never rejects traffic).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_STAT_PATH = Path("/sys/fs/cgroup/cpu.stat")
_EPS = 1e-9


def read_usage_usec(path: Path) -> int:
    """Return usage_usec from a cgroup v2 cpu.stat file."""
    for line in path.read_text().splitlines():
        key, _, value = line.partition(" ")
        if key == "usage_usec":
            return int(value)
    raise ValueError(f"usage_usec not found in {path}")


class CpuSampler:
    def __init__(
        self,
        request_millicores: int,
        stat_path: Path = DEFAULT_STAT_PATH,
        clock: Callable[[], float] = time.monotonic,
        interval_s: float = 0.1,
        window_s: float = 1.0,
        stale_after_s: float = 3.0,
    ) -> None:
        if request_millicores <= 0:
            raise ValueError("request_millicores must be > 0")
        self._request_cores = request_millicores / 1000.0
        self._stat_path = stat_path
        self._clock = clock
        self._interval_s = interval_s
        self._window_s = window_s
        self._stale_after_s = stale_after_s
        self._samples: deque[tuple[float, int]] = deque()  # (t_seconds, usage_usec)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.read_errors = 0
        self._warmed = False
        self._last_ok_t = 0.0
        self.begin()

    def begin(self) -> None:
        """Start a clean measurement: drop all samples, restart warm-up and staleness."""
        now = self._clock()
        with self._lock:
            self._samples.clear()
            self._warmed = False
            self._last_ok_t = now

    def sample_once(self) -> None:
        """Take one reading. Errors are counted and never raised (the thread must survive)."""
        try:
            usage = read_usage_usec(self._stat_path)
        except (OSError, ValueError) as exc:
            self.read_errors += 1
            if self.read_errors == 1:
                log.warning("cpu.stat read failed: %s", exc)
            return
        now = self._clock()  # after the read: pairs the value with when it was obtained
        with self._lock:
            self._last_ok_t = now
            self._samples.append((now, usage))
            # Warm once the span since the first post-begin sample covers a full window
            # (tiny epsilon: ten 0.1 s steps sum to 0.9999999999999999).
            if not self._warmed and now - self._samples[0][0] >= self._window_s - _EPS:
                self._warmed = True
            # Keep exactly one sample at or before (now - window) as the left edge,
            # so the measured span covers the whole window once it has filled.
            while len(self._samples) >= 2 and self._samples[1][0] <= now - self._window_s:
                self._samples.popleft()

    def warmed_up(self) -> bool:
        """True once one full clean window since begin() has been measured."""
        with self._lock:
            return self._warmed

    def stale(self) -> bool:
        """True when no read has succeeded for stale_after_s."""
        with self._lock:
            last_ok = self._last_ok_t
        return self._clock() - last_ok > self._stale_after_s

    def utilization(self) -> float:
        """Latest u. 0.0 (fail open: shed nothing) while warming up or when stale."""
        if self.stale():
            return 0.0
        with self._lock:
            if not self._warmed or len(self._samples) < 2:
                return 0.0
            t0, c0 = self._samples[0]
            t1, c1 = self._samples[-1]
        elapsed = t1 - t0
        if elapsed <= 0:
            return 0.0
        cpu_s = (c1 - c0) / 1_000_000
        return cpu_s / elapsed / self._request_cores

    def run(self, stop: threading.Event | None = None) -> None:
        """Sampling loop: sample immediately, then every interval until stop is set."""
        stop = stop or self._stop
        self.sample_once()
        while not stop.wait(self._interval_s):
            self.sample_once()

    def start(self) -> None:
        """Call when app startup has finished: begins a clean window, then samples."""
        if self._thread is not None:
            return
        self.begin()
        self._thread = threading.Thread(target=self.run, name="cpu-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
