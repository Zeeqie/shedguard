"""ShedGuard: pure ASGI middleware that decides, before any handler work, whether to shed.

Order per request:
  1. bypass paths (/readyz, /livez, /metrics) go straight to the app: never shed,
     never counted (INC-1: probes must not be starved by the overload they report on)
  2. route -> priority (X-Priority header override only if explicitly allowed)
  3. read u from the CPU sampler (a cached number; no I/O on the request path)
  4. should_shed(priority, u, bands) -> immediate 503 + Retry-After: 1, or call the app

Pure ASGI rather than BaseHTTPMiddleware keeps the cost of a shed response small,
which the bands depend on (PLAN.md "Known unknowns": CPU cost of a shed 503).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shedguard.metrics import Metrics, priority_label
from shedguard.policy import Bands, Priority, should_shed

ROUTE_PRIORITY: Mapping[str, Priority] = {
    "/checkout": Priority.CRITICAL,
    "/search": Priority.DEGRADED,
    "/recommendations": Priority.BEST_EFFORT,
    "/analytics": Priority.BULK,
}
BYPASS_PATHS = frozenset({"/readyz", "/livez", "/metrics"})
# Unknown paths: one label (bounded cardinality) and the lowest priority.
OTHER_ROUTE = "other"
OTHER_PRIORITY = Priority.BULK

PRIORITY_HEADER = b"x-priority"
RETRY_AFTER_SECONDS = "1"

METRIC_ROUTES = [*ROUTE_PRIORITY.items(), (OTHER_ROUTE, OTHER_PRIORITY)]


def parse_priority(value: bytes) -> Priority | None:
    try:
        return Priority[value.decode("latin-1").strip().upper()]
    except KeyError:
        return None


class ShedGuardMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        utilization: Callable[[], float],
        metrics: Metrics,
        bands: Bands,
        shedding_enabled: bool,
        allow_priority_header: bool,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.app = app
        self.utilization = utilization
        self.metrics = metrics
        self.bands = bands
        self.shedding_enabled = shedding_enabled
        self.allow_priority_header = allow_priority_header
        self.clock = clock

    def classify(self, scope: Scope) -> tuple[str, Priority]:
        path = scope["path"]
        if path in ROUTE_PRIORITY:
            route, priority = path, ROUTE_PRIORITY[path]
        else:
            route, priority = OTHER_ROUTE, OTHER_PRIORITY
        if self.allow_priority_header:
            for name, value in scope.get("headers", ()):
                if name == PRIORITY_HEADER:
                    override = parse_priority(value)
                    if override is not None:
                        priority = override
                    break
        return route, priority

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in BYPASS_PATHS:
            await self.app(scope, receive, send)
            return

        start = self.clock()
        route, priority = self.classify(scope)

        if self.shedding_enabled and should_shed(priority, self.utilization(), self.bands):
            await self._send_shed(send, priority)
            self.metrics.record(route, priority, "shed", self.clock() - start)
            return

        status = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            outcome = "error" if status >= 500 else "ok"
            self.metrics.record(route, priority, outcome, self.clock() - start)

    @staticmethod
    async def _send_shed(send: Send, priority: Priority) -> None:
        body = json.dumps({"error": "overloaded", "priority": priority_label(priority)}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", RETRY_AFTER_SECONDS.encode()),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
