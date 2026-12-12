"""Throwaway spike app: one route that burns a tunable amount of CPU.

/work?work_ms=N  burns N ms of *CPU time* (thread CPU clock, not wall clock),
                 so the cost per request stays fixed even when the pod is
                 CFS-throttled by its CPU limit.
/cpu             cgroup v2 cpu.stat counters (cross-check for kubectl top).
/healthz         probe target.
/metrics         one Prometheus counter, only to prove a ServiceMonitor scrapes.
"""

import time
from pathlib import Path

from fastapi import FastAPI
from prometheus_client import Counter, make_asgi_app

app = FastAPI()
REQS = Counter("spike_requests_total", "Requests served by /work")
app.mount("/metrics", make_asgi_app())

CPU_STAT = Path("/sys/fs/cgroup/cpu.stat")


def burn(work_ms: float) -> None:
    end = time.thread_time_ns() + int(work_ms * 1_000_000)
    x = 0
    while time.thread_time_ns() < end:
        x += 1


@app.get("/work")
def work(work_ms: float = 10.0) -> dict:
    burn(work_ms)
    REQS.inc()
    return {"ok": True}


@app.get("/cpu")
def cpu() -> dict:
    if not CPU_STAT.exists():
        return {"error": "no cgroup v2 cpu.stat"}
    stats = dict(line.split() for line in CPU_STAT.read_text().splitlines())
    return {k: int(v) for k, v in stats.items()} | {"t_ns": time.time_ns()}


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}
