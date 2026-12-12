"""Summarise the INC-4 start-up check from raw files only (deterministic output).

Usage: python scripts/summarise-inc4.py <check_dir>  ->  writes <check_dir>/SUMMARY.md

Clocks: timeline.txt (prober pod) and cgroup-cpu.txt (k3d node) both read the Docker VM
kernel's realtime clock, so they're compared directly. Kubernetes timestamps (container
startedAt, Ready lastTransitionTime) come from the same VM but have 1 s resolution.

CPU numbers are pod-cgroup CPU (app container + pause), interpolated linearly between
100 ms node-side samples. u-equivalents divide by the 250m request.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

REQUEST_CORES = 0.25
# Lifespan start isn't observable from outside the pod, so the replay is run as if the
# pre-fix sampler's first sample was taken this many seconds before the first response.
REPLAY_OFFSETS_S = (0.0, 0.1, 0.25, 0.5)


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def load_cpu(path: Path) -> list[tuple[float, int]]:
    out = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] == "usage_usec":
            out.append((float(parts[0]), int(parts[2])))
    return out


def usage_at(samples: list[tuple[float, int]], t: float) -> float | None:
    if not samples or t < samples[0][0] or t > samples[-1][0]:
        return None
    for (t0, c0), (t1, c1) in zip(samples, samples[1:]):
        if t0 <= t <= t1:
            return c0 + (c1 - c0) * (t - t0) / (t1 - t0) if t1 > t0 else c0
    return float(samples[-1][1])


def cpu_ms(samples, a: float, b: float) -> float | None:
    ua, ub = usage_at(samples, a), usage_at(samples, b)
    if ua is None or ub is None:
        return None
    return (ub - ua) / 1000


def max_window_ms(samples, start: float, end: float, window: float = 1.0) -> float | None:
    """Largest CPU (ms) in any `window`-second span starting at a sample in [start, end]."""
    best = None
    for t, _ in samples:
        if start <= t <= end:
            v = cpu_ms(samples, t, t + window)
            if v is not None and (best is None or v > best):
                best = v
    return best


def replay_partial_window_max_u(samples, start: float, window: float = 1.0) -> float | None:
    """u the pre-fix sampler would report: span from its first sample (taken at `start`)
    to each later sample while the window is still filling (< 1 s), max over that second."""
    pts = [(t, c) for t, c in samples if t >= start]
    if len(pts) < 2:
        return None
    t0, c0 = pts[0]
    best = None
    for t, c in pts[1:]:
        if t - t0 >= window:
            break
        u = (c - c0) / 1e6 / (t - t0) / REQUEST_CORES
        best = u if best is None else max(best, u)
    return best


def metric(text: str, name: str) -> float | None:
    vals = [float(m.group(1)) for m in re.finditer(rf"^{name}(?:{{[^}}]*}})? (\S+)$", text, re.M)]
    return sum(vals) if vals else None


def fmt(v, spec: str = ".0f") -> str:
    return "n/a" if v is None else format(v, spec)


def summarise_start(d: Path) -> dict:
    timeline = [line.split() for line in (d / "timeline.txt").read_text().splitlines() if line.strip()]
    first_resp = next((float(t) for t, st in timeline if not st.startswith("conn:")), None)
    first_200 = next((float(t) for t, st in timeline if st == "200"), None)
    first_503 = next((float(t) for t, st in timeline if st == "503"), None)
    pod = json.loads((d / "pod.json").read_text())
    started = ts(pod["status"]["containerStatuses"][0]["state"]["running"]["startedAt"])
    ready = ts(next(c["lastTransitionTime"] for c in pod["status"]["conditions"] if c["type"] == "Ready"))
    events = (d / "events.txt").read_text()
    unhealthy = sum(
        int(line.split()[2]) for line in events.splitlines()[1:]
        if len(line.split()) > 3 and line.split()[3] == "Unhealthy" and "503" in line
    )
    metrics = (d / "metrics.txt").read_text()
    cpu = load_cpu(d / "cgroup-cpu.txt")
    return {
        "name": d.name,
        "statuses": " → ".join(st for _, st in timeline),
        "first_503": first_503 is not None,
        "warm_ms": None if first_resp is None or first_200 is None else (first_200 - first_resp) * 1000,
        "ready_minus_started_s": ready - started,
        "readiness_503_events": unhealthy,
        "shed_total": metric(metrics, "shedguard_shed_total"),
        "stale": metric(metrics, "shedguard_cpu_sampler_stale"),
        "cpu_to_first_resp_ms": None if first_resp is None or not cpu else cpu_ms(cpu, cpu[0][0], first_resp),
        "cpu_1s_before_first_resp_ms": None if first_resp is None else cpu_ms(cpu, first_resp - 1.0, first_resp),
        "max_1s_cpu_warmup_ms": None if first_resp is None or first_200 is None
        else max_window_ms(cpu, first_resp, first_200),
        "replay_u": {
            off: None if first_resp is None else replay_partial_window_max_u(cpu, first_resp - off)
            for off in REPLAY_OFFSETS_S
        },
        "cpu_samples": len(cpu),
    }


def main(check_dir: str) -> None:
    root = Path(check_dir)
    rows = [summarise_start(d) for d in sorted(root.glob("start-*")) if d.is_dir()]
    lines = [
        "# INC-4 start-up check: summary",
        "",
        "Generated by `scripts/summarise-inc4.py` from the raw files in this folder. Do not edit.",
        "Environment: `fingerprint.txt`. Method: `scripts/check-inc4-startup.sh` (idle pod, no traffic).",
        "",
        "| start | /readyz sequence (50 ms poll) | first response → first 200 (ms) | Ready − container start (s, 1 s resolution) | readiness 503 events | shed_total | stale gauge |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['name']} | {r['statuses']} | {fmt(r['warm_ms'])} | {fmt(r['ready_minus_started_s'])} "
            f"| {r['readiness_503_events']} | {fmt(r['shed_total'])} | {fmt(r['stale'])} |"
        )
    lines += [
        "",
        "Pod cgroup CPU (node-side samples every 100 ms; ms of CPU; u = CPU / (250m × 1 s)):",
        "",
        "| start | CPU from cgroup creation to first response | CPU in the 1 s before first response (u) | max CPU in any 1 s during warm-up (u) | cgroup samples |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        b, w = r["cpu_1s_before_first_resp_ms"], r["max_1s_cpu_warmup_ms"]
        lines.append(
            f"| {r['name']} | {fmt(r['cpu_to_first_resp_ms'])} "
            f"| {fmt(b)} ({fmt(None if b is None else b / 250, '.2f')}) "
            f"| {fmt(w)} ({fmt(None if w is None else w / 250, '.2f')}) "
            f"| {r['cpu_samples']} |"
        )
    head = " | ".join(f"first sample {off:g} s before first response" for off in REPLAY_OFFSETS_S)
    lines += [
        "",
        "Replay of the pre-fix sampler (max u over its partial window in its first 1 s; > 0.70 sheds BULK):",
        "",
        f"| start | {head} |",
        "|---|" + "---|" * len(REPLAY_OFFSETS_S),
    ]
    for r in rows:
        cells = " | ".join(fmt(r["replay_u"][off], ".2f") for off in REPLAY_OFFSETS_S)
        lines.append(f"| {r['name']} | {cells} |")
    lines += [
        "",
        "Replay = the pre-fix algorithm (u over the span since its first sample, before a full",
        "window existed) run on the node-side samples. The pre-fix sampler started in the app",
        "lifespan, shortly before the first response; that gap isn't measured, hence the offsets.",
        "Idle start (probes and the 50 ms poller only), so it omits the request CPU the Day 1",
        "smoke test had. An estimate, not a reproduction.",
        "",
    ]
    (root / "SUMMARY.md").write_text("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1])
