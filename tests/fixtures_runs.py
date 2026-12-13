"""Synthetic raw run folders (the runner's file layout) for summariser and verdict tests."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

from experiments import analysis as A

T0 = 1_000_000.0  # k6 start, VM clock
KSM_POD = "kps-kube-state-metrics-0"


def make_run(raw: Path, idx: int, cond: str, *, level: str = "6", measure_s: int = 300,
             passes: int = 1000, fails: int = 0, p50: float = 10.0, p99: float = 50.0,
             steady: tuple = (400, 0, 10.0, 40.0), ready_at: tuple = (20.0, 40.0),
             shed: float = 0.0, shed_by_pri: dict | None = None, shed_at_60: float = 0.0,
             dropped: int = 0, dropped_warmup: int = 0, drop_submetrics: bool = True, reqs: int | None = None, good: int | None = None,
             route_reqs: dict | None = None, restarts: int = 0, swap: tuple = (3700.0, 3710.0),
             k6_exit: int = 0, omit: tuple = (), write_validity: bool = True,
             local_root: Path | None = None, stale: dict | None = None, exp: str | None = None) -> Path:
    """One run folder. ready_at: seconds after the measure start at which pod 2, pod 3, ...
    become Ready (negative = before the measure start). dropped goes to the measure_checkout
    scenario, dropped_warmup to warmup_checkout (k6 tags dropped_iterations by scenario only).
    local_root: also write a JSON-lines file there and point k6-jsonl.json at it, like the runner.
    stale: {pod: shed_total} for a previous run's pod that is still alive when the export window
    opens (t0 - 30 s, before the reset's uninstall): samples at t0 - 30 and t0 - 25 only, in
    every pod-labelled export, like run-02-on in E5b (INC-6).
    exp: written to run.json as `exp`, like the runner (omitted when None)."""
    d = raw / f"run-{idx:02d}-{cond}"
    (d / "prom").mkdir(parents=True)
    m_start, m_end = T0 + A.WARMUP_S, T0 + A.WARMUP_S + measure_s
    end = m_end + A.COOLDOWN_S
    if reqs is None:
        reqs = int(A.target_rps(level) * measure_s)
    route_reqs = route_reqs or {"checkout": reqs * 20 // 100, "search": reqs * 35 // 100,
                                "recommendations": reqs * 30 // 100, "analytics": reqs * 15 // 100}

    def w(name: str, obj) -> None:
        if name not in omit:
            (d / name).write_text(json.dumps(obj))

    meta = {"level": level, "measure_s": measure_s, "t0_vm": T0, "clock_offset_vm_minus_host_s": 0.0,
            "k6_exit_code": k6_exit, "t0_check_s": 0.0}
    if exp is not None:
        meta["exp"] = exp
    w("run.json", meta)
    sp, sf, s50, s99 = steady
    metrics = {
        "dropped_iterations": {"values": {"count": dropped + dropped_warmup}},
        "http_reqs{phase:measure}": {"values": {"count": reqs}},
        "http_reqs{expected_response:true,phase:measure}": {"values": {"count": reqs if good is None else good}},
        "checks{route:checkout,phase:measure}": {"values": {"passes": passes, "fails": fails,
                                                            "rate": passes / (passes + fails)}},
        "http_req_duration{route:checkout,phase:measure}": {"values": {"p(50)": p50, "p(99)": p99}},
        "checks{route:checkout,window:steady}": {"values": {"passes": sp, "fails": sf, "rate": sp / (sp + sf)}},
        "http_req_duration{route:checkout,window:steady}": {"values": {"p(50)": s50, "p(99)": s99}},
    }
    if drop_submetrics:
        for scn in A.measure_scenarios(measure_s) + [f"warmup_{r}" for r in A.ROUTES]:
            c = dropped if scn == "measure_checkout" else dropped_warmup if scn == "warmup_checkout" else 0
            metrics[f"dropped_iterations{{scenario:{scn}}}"] = {"values": {"count": c}}
    for r, n in route_reqs.items():
        metrics[f"http_reqs{{route:{r},phase:measure}}"] = {"values": {"count": n}}
    w("k6-summary.json", {"state": {"testRunDurationMs": (A.WARMUP_S + measure_s) * 1000}, "metrics": metrics})

    events = [{"t_host": T0 - 20, "type": "ADDED", "pod": "shop-1", "ready": True}]
    for i, ra in enumerate(ready_at, 2):
        events.append({"t_host": m_start + ra - 10, "type": "ADDED", "pod": f"shop-{i}", "ready": False})
        events.append({"t_host": m_start + ra, "type": "MODIFIED", "pod": f"shop-{i}", "ready": True})
    events.sort(key=lambda e: e["t_host"])
    if "pods-watch.jsonl" not in omit:
        (d / "pods-watch.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))

    ts = [T0 - 30 + 5 * k for k in range(int((end - (T0 - 30)) / 5) + 1)]
    replicas = [[t, str(1 + sum(1 for ra in ready_at if m_start + ra <= t))] for t in ts]
    # Real label sets: replicas_ready's `pod` is the kube-state-metrics exporter pod, and the
    # restarts export (kube_pod_*) also reports the k6 pod.
    w("prom/replicas_ready.json", {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"deployment": "shop", "pod": KSM_POD}, "values": replicas}]}})
    w("prom/restarts.json", {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"pod": pod}, "values": [[t, "0"] for t in ts]} for pod in ["k6-run", "shop-1"]]}})

    def shed_val(t: float) -> str:
        if t < m_start:
            return str(shed_at_60)
        if t >= m_end:
            return str(shed_at_60 + shed)
        return str(shed_at_60 + shed * (t - m_start) / measure_s)
    stale = stale or {}
    stale_ts = [T0 - 30, T0 - 25]
    w("prom/shed_total.json", {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"pod": "shop-1", "priority": "bulk"}, "values": [[t, shed_val(t)] for t in ts]}] + [
        {"metric": {"pod": pod, "priority": "bulk"}, "values": [[t, str(v)] for t in stale_ts]}
        for pod, v in sorted(stale.items())]}})
    w("prom/cpu_utilization.json", {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"pod": "shop-1"}, "values": [[t, "0.5"] for t in ts]}] + [
        {"metric": {"pod": pod}, "values": [[t, "0.9"] for t in stale_ts]} for pod in sorted(stale)]}})
    if "hpa.jsonl" not in omit:  # the runner's HPA poll (host clock; offset 0 here)
        (d / "hpa.jsonl").write_text("".join(
            json.dumps({"t_host": t, "cpu_util_pct": 50, "current": 1, "desired": 1}) + "\n" for t in ts))
    w("prom/shed_increase.json", {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {}, "value": [m_end, str(shed)]}]}})
    by = shed_by_pri if shed_by_pri is not None else {"bulk": shed, "best_effort": 0.0,
                                                       "degraded": 0.0, "critical": 0.0}
    w("prom/shed_increase_by_priority.json", {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"priority": p}, "value": [m_end, str(v)]} for p, v in sorted(by.items())]}})
    w("prom/checkout_p99_window.json", {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {}, "value": [m_end, str(p99 / 1000)]}]}})

    if "hostmem.txt" not in omit:
        (d / "hostmem.txt").write_text(
            f"## before\nvm.swapusage: total = 5120.00M  used = {swap[0]:.2f}M  free = 1.00M  (encrypted)\n"
            f"## after\nvm.swapusage: total = 5120.00M  used = {swap[1]:.2f}M  free = 1.00M  (encrypted)\n")
    w("restarts.json", {"total": restarts})
    if local_root is not None:
        jl = local_root / f"{d.name}.k6.json.gz"
        jl.parent.mkdir(parents=True, exist_ok=True)
        jl.write_bytes(b"not read by the summariser")
        w("k6-jsonl.json", {"file": str(jl), "sha256": "0" * 64, "bytes": jl.stat().st_size})
    (d / "fingerprint.txt").write_text(f"git_sha: abc123 (clean)\nvalues_file: charts/shop/values-{cond}.yaml sha256:x\n")
    if write_validity:
        (d / "validity.json").write_text(json.dumps(A.validity_record(A.read_run(d))))
    return d


def frac(p: int, f: int) -> Fraction:
    return Fraction(p, p + f)
