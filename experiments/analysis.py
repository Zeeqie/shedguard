"""Run validity, per-run metrics and PLAN.md verdicts, computed from a run's raw files only.

Used by scripts/run_experiment.py (writes validity.json at the end of a run) and by
experiments/summarise.py (recomputes everything from raw/ and writes SUMMARY.md). Every
function here is pure (files in, values out) so the unit tests can drive it with synthetic
raw folders and no cluster.

Clocks: every time in a run folder is either VM clock (k6, Prometheus, kubelet; epoch s) or
host clock (`t_host`, the moment the runner saw an event). run.json records the offset
VM - host measured at the start and end of the run; host times are converted with their mean.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

# Hash of this module, read once at import: recorded in validity.json so the summariser can
# tell "the analysis changed since the run" from "the stored file doesn't match" (A8).
ANALYSIS_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

INF = math.inf
BASE_RPS = Fraction(15)       # 1x (D4, A3)
WARMUP_S = 60                 # PLAN "Run shape"
COOLDOWN_S = 60
RATE_FLOOR = Fraction(98, 100)  # achieved rate >= 98% of target
SWAP_WARN_MB = 100.0          # PLAN "Run validity rules"
MAX_REPLICAS = 3              # PLAN "Fixed setup" (HPA maxReplicas)
E1_SUCCESS_MIN = Fraction(99, 100)
E2_P99_MAX_MS = 250.0
E3_SLACK_S = 15.0
E4_SLOWER_S = 30.0
E5B_SHED_MAX = Fraction(5, 1000)

# Experiment table (PLAN.md "Experiments"). runs = required valid runs per condition.
EXPERIMENTS: dict[str, dict] = {
    "e1": {"conditions": ("off", "on"), "level": "6", "measure_s": 300, "runs": 5,
           "verdicts": ("E1", "E2", "E3", "E5a")},
    "e4": {"conditions": ("on", "on-low"), "level": "6", "measure_s": 300, "runs": 5,
           "verdicts": ("E4",), "pairs": True, "start_shed_rule": False},
    "e5b": {"conditions": ("on",), "level": "0.8", "measure_s": 300, "runs": 5,
            "verdicts": ("E5b",)},
    "e5info": {"conditions": ("on",), "level": "1", "measure_s": 300, "runs": 5,
               "verdicts": ("E5-info",)},
}
# Not an experiment: proves the runner end to end (experiments/checks/runner-smoke/).
SMOKE = {"conditions": ("off", "on", "on-low"), "level": "0.5", "measure_s": 70, "runs": 1,
         "verdicts": ()}

ROUTES = ("checkout", "search", "recommendations", "analytics")
STEADY_S = 120  # k6/mix.js: measure phases longer than this are split (A6)
ROUTE_PRIORITY = {"checkout": "critical", "search": "degraded",
                  "recommendations": "best_effort", "analytics": "bulk"}
RUN_DIR_RE = re.compile(r"^run-(\d{2})-([a-z-]+)$")
SWAP_RE = re.compile(r"used = ([0-9.]+)M")

REQUIRED_FILES = ("run.json", "k6-summary.json", "pods-watch.jsonl", "hostmem.txt",
                  "restarts.json", "prom/replicas_ready.json", "prom/shed_total.json",
                  "prom/shed_increase.json", "prom/shed_increase_by_priority.json")


# ---------- small readers ----------

def load_json(path: Path):
    return json.loads(path.read_text())


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def measure_scenarios(measure_s: int) -> list[str]:
    """k6/mix.js scenario names that make up the measure phase."""
    names = [f"measure_{r}" for r in ROUTES]
    if measure_s > STEADY_S:
        names += [f"steady_{r}" for r in ROUTES]
    return names


def target_rps(level: str) -> Fraction:
    return Fraction(level) * BASE_RPS


def k6_metric(summary: dict, name: str) -> dict | None:
    m = summary.get("metrics", {}).get(name)
    return None if m is None else m.get("values")


def prom_series(doc: dict) -> list[dict]:
    if doc.get("status") != "success":
        return []
    return doc["data"]["result"]


def prom_value_at(doc: dict, t: float, by: tuple[str, ...] = ()) -> dict | None:
    """Value of each series at the last sample <= t (range export), keyed by label tuple."""
    out: dict = {}
    for s in prom_series(doc):
        pts = [(float(ts), float(v)) for ts, v in s.get("values", []) if float(ts) <= t + 1e-6]
        if pts:
            out[tuple(s["metric"].get(k, "") for k in by)] = pts[-1][1]
    return out


# A8: how each Prometheus export (scripts/run_experiment.py prom_exports) treats the `pod` label.
# APP: shedguard_* metrics, pod = the app pod scraped -> keep only the run's own pods; a foreign
#      pod with samples in the measure window is flagged (the aggregates below sum the same metrics).
# SUBJECT: kube-state-metrics kube_pod_*, pod = the pod reported on (shop pods and the k6 pod)
#      -> keep only the run's own pods.
# UNFILTERED: replicas_ready (kube_deployment_*: pod = the kube-state-metrics exporter pod, not a
#      shop pod) and the aggregated queries (no pod label: summed in Prometheus, can't be filtered).
APP_POD_EXPORTS = ("cpu_utilization", "requests_total", "shed_total")
SUBJECT_POD_EXPORTS = ("restarts",)
UNFILTERED_EXPORTS = ("checkout_bucket_rate_1m", "checkout_p99_1m", "checkout_p99_window", "replicas_ready",
                      "requests_increase", "shed_increase", "shed_increase_by_priority")


def run_pods(watch: list[dict]) -> set[str]:
    """The run's own pods (A8): every pod the pods watch saw alive. A pod seen only while being
    deleted (the previous release's pod still terminating) isn't one of them."""
    return {ev["pod"] for ev in watch if ev["type"] != "DELETED" and not ev.get("deleting")}


def restrict_to_pods(doc: dict, pods: set[str]) -> tuple[dict, list[dict]]:
    """A8: drop every series whose `pod` label isn't one of the run's pods (series without a pod
    label are kept). Only for APP_POD_EXPORTS and SUBJECT_POD_EXPORTS. Returns (doc, dropped)."""
    if doc.get("status") != "success":
        return doc, []
    keep, drop = [], []
    for s in doc["data"]["result"]:
        pod = s.get("metric", {}).get("pod")
        (drop if pod is not None and pod not in pods else keep).append(s)
    if not drop:
        return doc, []
    return {**doc, "data": {**doc["data"], "result": keep}}, drop


def prom_counter_whole_run(doc: dict) -> float | None:
    """Total increase of a counter over a whole range export, from 0: the reset gives every
    pod fresh counters (A5 checks shed_total 0), so each series' first sample counts in full.
    A drop between samples is a counter reset (container restart): the new value counts.
    None if Prometheus returned an error or no series."""
    series = prom_series(doc)
    if not series:
        return None
    total = 0.0
    for s in series:
        prev = 0.0
        for _, v in s.get("values", []):
            v = float(v)
            total += v - prev if v >= prev else v
            prev = v
    return total


def prom_instant_sum(doc: dict) -> float | None:
    """Sum of an instant-vector export; None if Prometheus returned an error."""
    if doc.get("status") != "success":
        return None
    return sum(float(s["value"][1]) for s in doc["data"]["result"])


def swap_used_mb(text: str) -> list[float]:
    return [float(x) for x in SWAP_RE.findall(text)]


# ---------- replica timeline (kubectl get pods -w, primary source) ----------

def ready_timeline(watch: list[dict], offset_s: float) -> list[tuple[float, int]]:
    """[(VM time, Ready pod count after this event)] replayed from the pods watch log."""
    ready: dict[str, bool] = {}
    out = []
    for ev in watch:
        pod = ev["pod"]
        if ev["type"] == "DELETED" or ev.get("deleting"):
            ready.pop(pod, None)
        else:
            ready[pod] = bool(ev.get("ready"))
        out.append((ev["t_host"] + offset_s, sum(ready.values())))
    return out


def ready_at(timeline: list[tuple[float, int]], t: float) -> int:
    n = 0
    for ts, count in timeline:
        if ts > t:
            break
        n = count
    return n


def first_reaching(timeline, n: int, start: float, end: float) -> float:
    """Seconds from start to the first time Ready >= n inside [start, end]; INF if never."""
    if ready_at(timeline, start) >= n:
        return 0.0
    for ts, count in timeline:
        if start <= ts <= end and count >= n:
            return ts - start
    return INF


def max_ready(timeline, start: float, end: float) -> int:
    vals = [ready_at(timeline, start)] + [c for ts, c in timeline if start <= ts <= end]
    return max(vals)


def prom_first_reaching(doc: dict, n: int, start: float, end: float) -> float:
    for s in prom_series(doc):
        for ts, v in s.get("values", []):
            ts = float(ts)
            if start <= ts <= end and float(v) >= n:
                return ts - start
    return INF


# ---------- one run ----------

@dataclass
class Run:
    index: int
    condition: str
    path: str
    valid: bool
    reasons: list[str]
    warnings: list[str]
    m: dict = field(default_factory=dict)  # metrics; None when not available


def read_run(run_dir: Path) -> Run:
    """Load one raw run folder and compute validity + metrics. Never raises on bad data:
    a missing or unreadable file makes the run INVALID with the reason."""
    mt = RUN_DIR_RE.match(run_dir.name)
    index, cond = (int(mt.group(1)), mt.group(2)) if mt else (0, "?")
    missing = [f for f in REQUIRED_FILES if not (run_dir / f).is_file()]
    if missing:
        return Run(index, cond, run_dir.name, False, [f"incomplete: missing {', '.join(missing)}"], [])
    try:
        return _read_complete_run(run_dir, index, cond)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return Run(index, cond, run_dir.name, False, [f"unreadable raw data: {type(exc).__name__}: {exc}"], [])


def _read_complete_run(run_dir: Path, index: int, cond: str) -> Run:
    meta = load_json(run_dir / "run.json")
    summary = load_json(run_dir / "k6-summary.json")
    watch = load_jsonl(run_dir / "pods-watch.jsonl")
    level, measure_s = str(meta["level"]), int(meta["measure_s"])
    t0 = float(meta["t0_vm"])
    m_start, m_end = t0 + WARMUP_S, t0 + WARMUP_S + measure_s
    offset = float(meta["clock_offset_vm_minus_host_s"])
    reasons: list[str] = []
    warnings: list[str] = []

    # A8: pod-labelled exports keep only the run's own pods (pods watch). The export window
    # opens at t0 - 30 s, before the reset's helm uninstall, so it can hold the previous run's
    # pod (INC-6). The aggregated queries can't be filtered: they only cover the measure window,
    # so a foreign app pod with samples there is flagged.
    pods = run_pods(watch)
    prom: dict[str, dict] = {}
    excluded: set[str] = set()
    late: set[str] = set()
    for p in sorted((run_dir / "prom").glob("*.json")):
        prom[p.stem] = load_json(p)
        if p.stem in APP_POD_EXPORTS or p.stem in SUBJECT_POD_EXPORTS:
            prom[p.stem], dropped_series = restrict_to_pods(prom[p.stem], pods)
            if p.stem in APP_POD_EXPORTS:
                for s in dropped_series:
                    excluded.add(s["metric"]["pod"])
                    if any(float(ts) >= m_start for ts, _ in s.get("values", [])):
                        late.add(s["metric"]["pod"])
    if late:
        warnings.append(f"pods not in this run have Prometheus samples in the measure window: {', '.join(sorted(late))}")

    # --- validity (PLAN.md "Run validity rules") ---
    if meta.get("k6_exit_code") is None:
        reasons.append("k6 exit code not recorded")
    elif meta["k6_exit_code"] != 0:
        reasons.append(f"k6 exit code {meta['k6_exit_code']}")
    # Measure phase only (A7): k6 tags dropped_iterations with `scenario` and nothing else
    # (a {phase:measure} submetric always reads 0), so sum the measure scenarios' submetrics.
    dropped_total = (k6_metric(summary, "dropped_iterations") or {}).get("count")
    per_scn = {s: (k6_metric(summary, f"dropped_iterations{{scenario:{s}}}") or {}).get("count")
               for s in measure_scenarios(measure_s)}
    missing_scn = [s for s, v in per_scn.items() if v is None]
    dropped = None
    if missing_scn:
        reasons.append(f"dropped_iterations{{scenario:...}} missing from k6 summary: {', '.join(missing_scn)}")
    else:
        dropped = sum(per_scn.values())
        if dropped > 0:
            reasons.append(f"dropped_iterations (measure phase) {int(dropped)} > 0")
    reqs = (k6_metric(summary, "http_reqs{phase:measure}") or {}).get("count")
    target = target_rps(level)
    achieved = None if reqs is None else Fraction(int(reqs), measure_s)
    if achieved is None:
        reasons.append("http_reqs{phase:measure} missing from k6 summary")
    elif achieved < RATE_FLOOR * target:
        reasons.append(f"achieved {float(achieved):.2f} req/s < 98% of {float(target):g}")
    timeline = ready_timeline(watch, offset)
    r60_watch = ready_at(timeline, m_start)
    r60_prom = prom_value_at(prom["replicas_ready"], m_start)
    r60_prom = max(r60_prom.values()) if r60_prom else None
    shed60 = prom_value_at(prom["shed_total"], m_start, ("pod", "priority"))
    shed60 = sum(shed60.values()) if shed60 is not None and prom_series(prom["shed_total"]) else None
    if r60_watch > 1:
        reasons.append(f"Ready replicas {r60_watch} > 1 at t = 60 s (pods watch)")
    if r60_prom is None:
        reasons.append("no Prometheus replicas_ready sample at t = 60 s")
    elif r60_prom > 1:
        reasons.append(f"Ready replicas {r60_prom:g} > 1 at t = 60 s (Prometheus)")
    # Start state at t = 60 s. The reset guarantees 1 Ready replica before t0, so "Ready = 1"
    # (A9) is enforced as "not > 1" above, for every experiment. A9: in E4 the shed count at
    # t = 60 s is recorded and reported, not a validity rule (ON-LOW's BULK band starts at
    # u 0.50, inside normal 0.5x warm-up CPU). A run.json without `exp` keeps the strict rule.
    if EXPERIMENTS.get(meta.get("exp"), {}).get("start_shed_rule", True):
        if shed60 is None:
            reasons.append("no Prometheus shed_total sample at t = 60 s")
        elif shed60 > 0:
            reasons.append(f"shed_total {shed60:g} > 0 at t = 60 s")
    swap = swap_used_mb((run_dir / "hostmem.txt").read_text())
    swap_growth = swap[-1] - swap[0] if len(swap) >= 2 else None
    if swap_growth is None:
        warnings.append("swap before/after not recorded")
    elif swap_growth > SWAP_WARN_MB:
        warnings.append(f"swap grew {swap_growth:.1f} MB")
    clock_check = meta.get("t0_check_s")
    if clock_check is not None and abs(clock_check) > 2.0:
        warnings.append(f"t0 sources disagree by {clock_check:.1f} s")

    # --- metrics (PLAN.md "Metric sources") ---
    def success(tagset: str):
        v = k6_metric(summary, f"checks{{{tagset}}}")
        if v is None or v["passes"] + v["fails"] == 0:
            return None
        return Fraction(int(v["passes"]), int(v["passes"]) + int(v["fails"]))

    def dur(tagset: str, stat: str):
        v = k6_metric(summary, f"http_req_duration{{{tagset}}}")
        return None if v is None else float(v[stat])

    shed_count = prom_instant_sum(prom["shed_increase"])
    by_pri_doc = prom["shed_increase_by_priority"]
    shed_by_pri = {s["metric"].get("priority", ""): float(s["value"][1])
                   for s in prom_series(by_pri_doc)}
    last = prom_value_at(prom["shed_total"], m_end, ("pod", "priority"))
    first = prom_value_at(prom["shed_total"], m_start, ("pod", "priority")) or {}
    counter_sum = None if last is None else sum(v - first.get(k, 0.0) for k, v in last.items())
    good = (k6_metric(summary, "http_reqs{expected_response:true,phase:measure}") or {}).get("count")
    route_reqs = {r: (k6_metric(summary, f"http_reqs{{route:{r},phase:measure}}") or {}).get("count")
                  for r in ROUTES}
    restarts = load_json(run_dir / "restarts.json").get("total")
    server_p99 = prom_instant_sum(prom["checkout_p99_window"]) if "checkout_p99_window" in prom else None
    m = {
        "level": level,
        "measure_s": measure_s,
        "achieved_rps": None if achieved is None else float(achieved),
        "dropped_iterations": dropped,
        "dropped_iterations_total": dropped_total,
        "checkout_success": success("route:checkout,phase:measure"),
        "checkout_p50_ms": dur("route:checkout,phase:measure", "p(50)"),
        "checkout_p99_ms": dur("route:checkout,phase:measure", "p(99)"),
        "steady_success": success("route:checkout,window:steady"),
        "steady_p50_ms": dur("route:checkout,window:steady", "p(50)"),
        "steady_p99_ms": dur("route:checkout,window:steady", "p(99)"),
        "server_p99_ms": None if server_p99 is None or math.isnan(server_p99) else server_p99 * 1000,
        "scale_out_s": first_reaching(timeline, 2, m_start, m_end),
        "scale_out_prom_s": prom_first_reaching(prom["replicas_ready"], 2, m_start, m_end),
        "max_ready": max_ready(timeline, m_start, m_end),
        "shed_count": shed_count,
        "shed_whole_run": prom_counter_whole_run(prom["shed_total"]),
        "shed_counter_delta": counter_sum,
        "shed_by_priority": shed_by_pri,
        "requests": None if reqs is None else int(reqs),
        "route_requests": route_reqs,
        "goodput_rps": None if good is None else float(good) / measure_s,
        "restarts": restarts,
        "swap_growth_mb": swap_growth,
        "ready_at_60_watch": r60_watch,
        "ready_at_60_prom": r60_prom,
        "shed_at_60": shed60,
        "excluded_pods": sorted(excluded),
    }
    if shed_count is None:
        reasons.append("Prometheus shed_increase query failed")
    return Run(index, cond, run_dir.name, not reasons, reasons, warnings, m)


def validity_doc(run: Run) -> dict:
    """validity.json content (also what the summariser checks the stored file against)."""
    m = run.m
    return {
        "run": run.path,
        "verdict": "VALID" if run.valid else "INVALID",
        "reasons": run.reasons,
        "warnings": run.warnings,
        "checks": {k: m.get(k) for k in ("dropped_iterations", "dropped_iterations_total", "achieved_rps", "ready_at_60_watch",
                                          "ready_at_60_prom", "shed_at_60", "swap_growth_mb", "excluded_pods")},
        "target_rps": float(target_rps(m["level"])) if m else None,
    }


def validity_record(run: Run) -> dict:
    """What the runner writes to validity.json: validity_doc plus the analysis that made it."""
    return {**validity_doc(run), "analysis_sha": ANALYSIS_SHA}


def load_runs(raw_dir: Path) -> list[Run]:
    dirs = [d for d in raw_dir.iterdir() if d.is_dir() and RUN_DIR_RE.match(d.name)] if raw_dir.is_dir() else []
    return sorted((read_run(d) for d in dirs), key=lambda r: r.index)


# ---------- schedule ----------

def read_schedule(path: Path) -> list[str]:
    """Schedule file: one condition per line in run order (line n = run n). '#' starts a comment."""
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


# ---------- verdicts (PLAN.md "Experiments") ----------

def median(vals):
    """Exact median: Fractions stay Fractions, INF sorts last."""
    s = sorted(vals)
    n = len(s)
    if n % 2:
        return s[n // 2]
    a, b = s[n // 2 - 1], s[n // 2]
    return INF if b == INF else (a + b) / 2


def counted(runs: list[Run], cond: str, n: int) -> list[Run]:
    """The first n VALID runs of a condition, in run order. Later valid runs are extras."""
    return [r for r in runs if r.condition == cond and r.valid][:n]


def _incomplete(runs, conds, n) -> str | None:
    short = [f"{c} {len(counted(runs, c, n))}/{n}" for c in conds if len(counted(runs, c, n)) < n]
    return None if not short else "INCOMPLETE (valid runs: " + ", ".join(short) + ")"


def verdict_e1(runs: list[Run], n: int = 5) -> tuple[str, str]:
    inc = _incomplete(runs, ("off", "on"), n)
    if inc:
        return inc, ""
    on = [r.m["checkout_success"] for r in counted(runs, "on", n)]
    off = [r.m["checkout_success"] for r in counted(runs, "off", n)]
    if None in on or None in off:
        return "INCOMPLETE (checkout success missing)", ""
    a = median(on) >= E1_SUCCESS_MIN
    b = min(on) > max(off)
    why = (f"ON median {pct(median(on))} ≥ 99.00%: {yn(a)}; "
           f"ON min {pct(min(on))} > OFF max {pct(max(off))}: {yn(b)}")
    return ("PASS" if a and b else "FAIL"), why


def verdict_e2(runs: list[Run], n: int = 5) -> tuple[str, str]:
    inc = _incomplete(runs, ("off", "on"), n)
    if inc:
        return inc, ""
    on = [r.m["checkout_p99_ms"] for r in counted(runs, "on", n)]
    off = [r.m["checkout_p99_ms"] for r in counted(runs, "off", n)]
    if None in on or None in off:
        return "INCOMPLETE (p99 missing)", ""
    a = median(on) <= E2_P99_MAX_MS
    b = median(on) < median(off)
    why = (f"ON median p99 {ms(median(on))} ≤ 250 ms: {yn(a)}; "
           f"< OFF median p99 {ms(median(off))}: {yn(b)}")
    return ("PASS" if a and b else "FAIL"), why


def verdict_e3(runs: list[Run], n: int = 5) -> tuple[str, str]:
    inc = _incomplete(runs, ("off", "on"), n)
    if inc:
        return inc, ""
    on_runs = counted(runs, "on", n)
    on_t = [r.m["scale_out_s"] for r in on_runs]
    off_t = [r.m["scale_out_s"] for r in counted(runs, "off", n)]
    a = all(r.m["max_ready"] >= MAX_REPLICAS for r in on_runs)
    b = median(on_t) <= median(off_t) + E3_SLACK_S
    why = (f"ON reached {MAX_REPLICAS} Ready in every run: {yn(a)}; ON median scale-out "
           f"{sec(median(on_t))} ≤ OFF median {sec(median(off_t))} + 15 s: {yn(b)}")
    return ("PASS" if a and b else "FAIL"), why


def verdict_e5a(runs: list[Run], n: int = 5) -> tuple[str, str]:
    """A7.3: every ATTEMPTED OFF run (valid or not) must have shed nothing over the WHOLE run
    (warm-up included: OFF must never shed). A run without Prometheus shed data is listed as
    'no data' and can't pass or fail it. INCOMPLETE until E1 has its n valid OFF runs."""
    valid_off = counted(runs, "off", n)
    if len(valid_off) < n:
        return f"INCOMPLETE (valid runs: off {len(valid_off)}/{n})", ""
    off = [r for r in runs if r.condition == "off"]
    counts = [(r, r.m.get("shed_whole_run") if r.m else None) for r in off]
    judged = [c for _, c in counts if c is not None]
    a = all(c == 0 for c in judged)
    nodata = [r.path for r, c in counts if c is None]
    why = (f"whole-run shed = 0 in every attempted OFF run ({len(judged)} with data): {yn(a)} "
           f"({', '.join(num(c) for c in judged)})" + (f"; no data: {', '.join(nodata)}" if nodata else ""))
    return ("PASS" if a else "FAIL"), why


def e4_pairs(runs: list[Run]) -> list[tuple[Run | None, Run | None]]:
    """Pairs by schedule position: runs (1, 2), (3, 4), ... Each pair holds one ON and one
    ON-LOW run. A pair counts only if both runs are valid (a re-run replaces the whole pair)."""
    by_idx = {r.index: r for r in runs}
    top = max(by_idx, default=0)
    pairs = []
    for k in range(1, top + 1, 2):
        a, b = by_idx.get(k), by_idx.get(k + 1)
        on = next((r for r in (a, b) if r and r.condition == "on"), None)
        low = next((r for r in (a, b) if r and r.condition == "on-low"), None)
        pairs.append((on, low))
    return pairs


def starved(on: Run, low: Run) -> bool:
    """A7.5: if ON never reached 2 Ready (scale-out ∞), the time rule can't mark the pair
    starved (∞ >= ∞ + 30 would be true); only the max-Ready rule applies."""
    if low.m["max_ready"] < on.m["max_ready"]:
        return True
    if on.m["scale_out_s"] == INF:
        return False
    return low.m["scale_out_s"] >= on.m["scale_out_s"] + E4_SLOWER_S


def verdict_e4(runs: list[Run], n: int = 5) -> tuple[str, str]:
    complete = [(a, b) for a, b in e4_pairs(runs) if a and b and a.valid and b.valid][:n]
    if len(complete) < n:
        return f"INCOMPLETE (complete valid pairs: {len(complete)}/{n})", ""
    k = sum(starved(a, b) for a, b in complete)
    if k >= 4:
        v = "CONFIRMED"
    elif k <= 1:
        v = "REFUTED"
    else:
        v = "INCONCLUSIVE"
    return v, f"starved pairs: {k}/{n} (CONFIRMED ≥ 4, REFUTED ≤ 1)"


def verdict_e5b(runs: list[Run], n: int = 5) -> tuple[str, str]:
    on = counted(runs, "on", n)
    if len(on) < n:
        return f"INCOMPLETE (valid runs: on {len(on)}/{n})", ""
    fr = [shed_fraction(r) for r in on]
    succ = [r.m["checkout_success"] for r in on]
    if None in fr or None in succ:
        return "INCOMPLETE (shed fraction or checkout success missing)", ""
    a = all(f <= E5B_SHED_MAX for f in fr)
    b = all(s == 1 for s in succ)
    why = (f"shed fraction ≤ 0.50% in every run: {yn(a)} (max {pct(max(fr))}); "
           f"checkout success = 100% in every run: {yn(b)} (min {pct(min(succ))})")
    return ("PASS" if a and b else "FAIL"), why


def shed_fraction(r: Run):
    c, n = r.m.get("shed_count"), r.m.get("requests")
    if c is None or not n:
        return None
    return Fraction(c) / n  # exact: Fraction(float) keeps the float's value


VERDICTS = {"E1": verdict_e1, "E2": verdict_e2, "E3": verdict_e3, "E5a": verdict_e5a,
            "E4": verdict_e4, "E5b": verdict_e5b}


# ---------- formatting (fixed, so SUMMARY.md regenerates byte-identical) ----------

def yn(b: bool) -> str:
    return "yes" if b else "no"


def pct(v) -> str:
    return "n/a" if v is None else f"{float(v) * 100:.2f}%"


def ms(v) -> str:
    return "n/a" if v is None else f"{v:.1f} ms"


def sec(v) -> str:
    if v is None:
        return "n/a"
    return "never" if v == INF else f"{v:.1f} s"


def num(v) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return f"{v:.3f}" if isinstance(v, float) else str(v)


def med_range(vals, f) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return f"{f(median(vals))} ({f(min(vals))} – {f(max(vals))})"

