"""Shop API: four routes that each burn a fixed amount of CPU, behind ShedGuard.

Run (one worker, see DECISIONS.md D2 for why one process per pod):
    uvicorn shedguard.app:app_from_env --factory --workers 1

Environment:
    CPU_REQUEST_MILLICORES  required; set from the pod's CPU request (Helm downward API)
    SHEDDING_ENABLED        1 (default) or 0; 0 never sheds (E1 OFF, E5a)
    ALLOW_PRIORITY_HEADER   0 (default) or 1; 1 lets X-Priority override the route priority
    SHED_BAND_OFFSET        float added to every band edge; default 0 (E4 ON-LOW: -0.20)
    WORK_MS                 CPU milliseconds burned per request; default 10
    CPU_STAT_PATH           default /sys/fs/cgroup/cpu.stat
"""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from shedguard.cpu import DEFAULT_STAT_PATH, CpuSampler
from shedguard.metrics import Metrics
from shedguard.middleware import METRIC_ROUTES, ShedGuardMiddleware
from shedguard.policy import DEFAULT_BANDS, Bands


def burn(work_ms: float) -> None:
    """Burn work_ms of this thread's CPU time (not wall time), so the cost per request
    stays fixed even when the pod is CFS-throttled. Same method as spike/app.py."""
    end = time.thread_time_ns() + int(work_ms * 1_000_000)
    x = 0
    while time.thread_time_ns() < end:
        x += 1


def create_app(
    *,
    utilization: Callable[[], float],
    ready: Callable[[], bool] = lambda: True,
    cpu_stale: Callable[[], bool] = lambda: False,
    bands: Bands = DEFAULT_BANDS,
    shedding_enabled: bool = True,
    allow_priority_header: bool = False,
    work_ms: float = 10.0,
    sampler: CpuSampler | None = None,
) -> FastAPI:
    metrics = Metrics(METRIC_ROUTES, utilization, cpu_stale)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Last startup step (INC-4): the sampler's first window begins here, so
        # interpreter/import CPU spent before this point is never measured.
        if sampler is not None:
            sampler.start()
        try:
            yield
        finally:
            if sampler is not None:
                sampler.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.metrics = metrics

    def shop_route(path: str) -> None:
        # Sync handler: FastAPI runs it in its thread pool, off the event loop.
        def handler() -> dict:
            burn(work_ms)
            return {"ok": True, "route": path}

        app.add_api_route(path, handler, methods=["GET"], name=path.strip("/"))

    for path in ("/checkout", "/search", "/recommendations", "/analytics"):
        shop_route(path)

    # Probes: async (served on the event loop, never queued behind the thread pool)
    # and no simulated work.
    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        # Not ready until the CPU sampler has one full post-startup window (INC-4), so
        # Kubernetes doesn't route traffic to a pod whose shedder can't see its CPU yet.
        if not ready():
            return JSONResponse({"ok": False, "reason": "cpu window warming up"}, status_code=503)
        return JSONResponse({"ok": True})

    @app.get("/livez")
    async def livez() -> dict:
        return {"ok": True}

    @app.get("/metrics")
    async def prometheus_metrics() -> Response:
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    app.add_middleware(
        ShedGuardMiddleware,
        utilization=utilization,
        metrics=metrics,
        bands=bands,
        shedding_enabled=shedding_enabled,
        allow_priority_header=allow_priority_header,
    )
    return app


def _flag(env: Mapping[str, str], name: str, default: str) -> bool:
    value = env.get(name, default)
    if value not in ("0", "1"):
        raise ValueError(f"{name} must be 0 or 1, got {value!r}")
    return value == "1"


def app_from_env(env: Mapping[str, str] | None = None) -> FastAPI:
    env = os.environ if env is None else env
    raw = env.get("CPU_REQUEST_MILLICORES")
    if not raw:
        raise ValueError("CPU_REQUEST_MILLICORES is required (the pod's CPU request in millicores)")
    sampler = CpuSampler(
        request_millicores=int(raw),
        stat_path=Path(env.get("CPU_STAT_PATH", str(DEFAULT_STAT_PATH))),
    )
    return create_app(
        utilization=sampler.utilization,
        ready=sampler.warmed_up,
        cpu_stale=sampler.stale,
        bands=DEFAULT_BANDS.with_offset(float(env.get("SHED_BAND_OFFSET", "0"))),
        shedding_enabled=_flag(env, "SHEDDING_ENABLED", "1"),
        allow_priority_header=_flag(env, "ALLOW_PRIORITY_HEADER", "0"),
        work_ms=float(env.get("WORK_MS", "10")),
        sampler=sampler,
    )
