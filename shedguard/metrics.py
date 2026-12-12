"""Prometheus metrics. One registry per app instance, so tests don't share state."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from shedguard.policy import Priority

OUTCOMES = ("ok", "error", "shed")

# Fine buckets below 50 ms (healthy latency), 0.25 s = E2 threshold, 5 s = k6 timeout.
LATENCY_BUCKETS = (
    0.005, 0.01, 0.015, 0.02, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
)


def priority_label(priority: Priority) -> str:
    return priority.name.lower()


class Metrics:
    def __init__(
        self,
        routes: Iterable[tuple[str, Priority]],
        utilization: Callable[[], float],
        cpu_stale: Callable[[], bool] = lambda: False,
        registry: CollectorRegistry | None = None,
    ) -> None:
        self.registry = registry or CollectorRegistry()
        self.requests = Counter(
            "shedguard_requests_total",
            "Requests by route, priority and outcome (ok, error, shed).",
            ["route", "priority", "outcome"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "shedguard_request_duration_seconds",
            "Time from the shedder seeing a request to the response being sent, shed included.",
            ["route"],
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self.shed = Counter(
            "shedguard_shed_total",
            "Requests rejected by the shedder, by priority.",
            ["priority"],
            registry=self.registry,
        )
        self.cpu = Gauge(
            "shedguard_cpu_utilization",
            "Pod CPU used over the last ~1 s divided by the CPU request (1.0 = 100%).",
            registry=self.registry,
        )
        # Read at scrape time, so the gauge is current even if no request has arrived.
        self.cpu.set_function(utilization)
        self.cpu_stale = Gauge(
            "shedguard_cpu_sampler_stale",
            "1 when no cpu.stat read has succeeded for 3 s (u forced to 0: shedding off), else 0.",
            registry=self.registry,
        )
        self.cpu_stale.set_function(lambda: 1.0 if cpu_stale() else 0.0)

        # Create every series at 0, so increase() returns 0 instead of "no data" (E5a).
        for p in Priority:
            self.shed.labels(priority=priority_label(p))
        for route, p in routes:
            self.duration.labels(route=route)
            for outcome in OUTCOMES:
                self.requests.labels(route=route, priority=priority_label(p), outcome=outcome)

    def record(self, route: str, priority: Priority, outcome: str, seconds: float) -> None:
        label = priority_label(priority)
        self.requests.labels(route=route, priority=label, outcome=outcome).inc()
        self.duration.labels(route=route).observe(seconds)
        if outcome == "shed":
            self.shed.labels(priority=label).inc()
