"""Summarise the checkpoint-3 known-unknown checks from raw files only (deterministic).

Usage: python scripts/summarise_checks.py experiments/checks  ->  writes experiments/checks/SUMMARY.md

All CPU numbers come from the pod cgroup's cpu.stat read on the k3d node (VM clock).
m = millicores = ms of CPU per second. Windows are chosen from the request counters:
the load start is the first counter read that shows new requests.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

HPA_TARGET_M = 175.0  # 70% of the 250m request (D3)
SPIKE_1X = 15.0       # spike/SUMMARY.md, median of 3 (D4)


# ---------- helpers ----------

def fmt(v, spec=".1f") -> str:
    return "n/a" if v is None else format(v, spec)


def med_min_max(vals, spec=".1f") -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "n/a"
    return f"{format(statistics.median(vals), spec)} ({format(min(vals), spec)}–{format(max(vals), spec)})"


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def req_total(rec: dict) -> float | None:
    req = rec.get("req")
    return None if not req else sum(req.values())


def cpu_m(a: dict, b: dict) -> float:
    return (b["usage_usec"] - a["usage_usec"]) / (b["t"] - a["t"]) / 1000


def throttled_pct(a: dict, b: dict) -> float | None:
    dp = b["nr_periods"] - a["nr_periods"]
    return None if dp <= 0 else 100 * (b["nr_throttled"] - a["nr_throttled"]) / dp


def load_window(samples: list[dict], lead_s: float, length_s: float):
    """(start, end) samples that carry counters, inside [t_s + lead, t_s + lead + length],
    where t_s is the first counter read showing new requests. None if no load is seen."""
    with_req = [s for s in samples if req_total(s) is not None]
    if len(with_req) < 2:
        return None
    base = req_total(with_req[0])
    t_s = next((s["t"] for s in with_req if req_total(s) > base), None)
    if t_s is None:
        return None
    inside = [s for s in with_req if t_s + lead_s <= s["t"] <= t_s + lead_s + length_s]
    if len(inside) < 2:
        return None
    return inside[0], inside[-1]


def k6_metrics(path: Path) -> dict:
    return json.loads(path.read_text())["metrics"]


def k6_value(m: dict, name: str, field: str):
    return m.get(name, {}).get("values", {}).get(field)


def kv_file(path: Path) -> dict:
    out = {}
    for line in path.read_text().splitlines():
        if ": " in line and not line.startswith("idle_sample"):
            k, v = line.split(": ", 1)
            out[k] = v
    return out


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def cpu_quantity_m(q: str) -> float:
    if q.endswith("n"):
        return int(q[:-1]) / 1e6
    if q.endswith("u"):
        return int(q[:-1]) / 1e3
    if q.endswith("m"):
        return float(q[:-1])
    return float(q) * 1000


def usage_at(samples: list[dict], t: float):
    for a, b in zip(samples, samples[1:]):
        if a["t"] <= t <= b["t"]:
            return a["usage_usec"] + (b["usage_usec"] - a["usage_usec"]) * (t - a["t"]) / (b["t"] - a["t"])
    return None


# ---------- sections ----------

def section_reset(root: Path) -> list[str]:
    d = root / "runner-reset"
    lines = ["## 7. Runner reset (`helm uninstall` + `install`, no load)", "",
             "Source: `runner-reset/reset-*.txt` (VM clock). Idle = 10 consecutive 1 s windows each < 25m.", "",
             "| condition | uninstall (s) | install → Helm done (s) | → 1 replica Ready (s) | → idle (s) | 1 s samples until idle | total (s) | shed_total |",
             "|---|---|---|---|---|---|---|---|"]
    for c in ("off", "on", "on-low"):
        f = d / f"reset-{c}.txt"
        if not f.exists():
            continue
        kv = kv_file(f)
        t = {k: float(kv[k]) for k in ("t_start", "t_uninstalled", "t_installed", "t_ready", "t_idle", "t_done")}
        n_idle = sum(1 for line in f.read_text().splitlines() if line.startswith("idle_sample"))
        lines.append(
            f"| {c} | {t['t_uninstalled'] - t['t_start']:.1f} | {t['t_installed'] - t['t_uninstalled']:.1f} "
            f"| {t['t_ready'] - t['t_installed']:.1f} | {t['t_idle'] - t['t_ready']:.1f} | {n_idle} "
            f"| {t['t_done'] - t['t_start']:.1f} | {kv['shed_total']} |")
    lines += ["", "The OFF reset started with the shop already uninstalled (a script error in attempt 1, kept in "
              "`runner-reset/attempt1-script-error/`), so its uninstall time is not comparable.", ""]
    return lines


def section_shed_cost(root: Path) -> tuple[list[str], dict]:
    d = root / "shed-cost"
    idle = []
    for f in sorted(d.glob("idle-*.jsonl")):
        s = load_jsonl(f)
        idle.append(cpu_m(s[0], s[-1]))
    idle_med = statistics.median(idle)
    lines = ["## 3. CPU cost of a shed request", "",
             "1 replica, HPA off, check-only values `shedall` (every priority shed). Load on `/analytics` only. "
             "Window: 60 s starting 5 s after the first counted request. Cost = (CPU − idle CPU) / achieved rate.", "",
             f"Idle baseline (3 × 60 s, m): {', '.join(f'{v:.1f}' for v in idle)}; median {idle_med:.1f}", "",
             "| rate | rep | achieved req/s | shed fraction | CPU (m) | throttled % | cost (ms/request) | k6 dropped |",
             "|---|---|---|---|---|---|---|---|"]
    per_rate: dict[int, list[float]] = {}
    cpu_by_rate: dict[int, list[float]] = {}
    for rate_dir in sorted(d.glob("rate-*"), key=lambda p: int(p.name.split("-")[1])):
        rate = int(rate_dir.name.split("-")[1])
        for rep in sorted(rate_dir.glob("rep-*")):
            s = load_jsonl(rep / "pod.jsonl")
            w = load_window(s, 5, 60)
            m = k6_metrics(rep / "k6-summary.json")
            dropped = k6_value(m, "dropped_iterations", "count")
            if w is None:
                lines.append(f"| {rate} | {rep.name} | n/a | n/a | n/a | n/a | n/a | {fmt(dropped, '.0f')} |")
                continue
            a, b = w
            dt = b["t"] - a["t"]
            dtot = req_total(b) - req_total(a)
            dshed = b["req"].get("shed", 0) - a["req"].get("shed", 0)
            achieved = dtot / dt
            c = cpu_m(a, b)
            cost = (c - idle_med) / achieved
            per_rate.setdefault(rate, []).append(cost)
            cpu_by_rate.setdefault(rate, []).append(c)
            lines.append(f"| {rate} | {rep.name} | {achieved:.1f} | {dshed / dtot:.3f} | {c:.1f} "
                         f"| {fmt(throttled_pct(a, b))} | {cost:.3f} | {fmt(dropped, '.0f')} |")
    lines += ["", "| rate | cost ms/request, median (min–max) | CPU m, median (min–max) |", "|---|---|---|"]
    for rate in sorted(per_rate):
        lines.append(f"| {rate} | {med_min_max(per_rate[rate], '.3f')} | {med_min_max(cpu_by_rate[rate])} |")
    lines.append("")
    return lines, {"cost": per_rate, "idle": idle_med}


def section_1x(root: Path) -> tuple[list[str], dict]:
    d = root / "one-x"
    lines = ["## 4. 1× re-measure (real app, shedding OFF)", "",
             "1 replica, HPA off, values-off. Full mix (`k6/mix.js`, `TOTAL_RPS`), no warm-up, 70 s per level. "
             "Window: 50 s starting 10 s after the first counted request (counters every 5 s). "
             "1× = achieved req/s where CPU crosses 175m (linear interpolation, levels with k6 check rate > 0.99; "
             "same formula as `spike/scripts/summarise.py`). Achieved req/s = 200 responses counted by the app in the window.", "",
             "| run | target req/s | achieved req/s | CPU (m) | throttled % | k6 check rate | k6 dropped |",
             "|---|---|---|---|---|---|---|"]
    results = []
    at15: list[tuple[float, float]] = []
    for run in sorted(d.glob("run-*")):
        pts = []
        for lvl in sorted(run.glob("rps-*"), key=lambda p: int(p.name.split("-")[1])):
            s = load_jsonl(lvl / "pod.jsonl")
            w = load_window(s, 10, 50)
            m = k6_metrics(lvl / "k6-summary.json")
            ok = k6_value(m, "checks", "rate")
            dropped = k6_value(m, "dropped_iterations", "count")
            if w is None:
                lines.append(f"| {run.name} | {lvl.name[4:]} | n/a | n/a | n/a | {fmt(ok, '.4f')} | {fmt(dropped, '.0f')} |")
                continue
            a, b = w
            achieved = (b["req"].get("ok", 0) - a["req"].get("ok", 0)) / (b["t"] - a["t"])
            c = cpu_m(a, b)
            lines.append(f"| {run.name} | {lvl.name[4:]} | {achieved:.2f} | {c:.1f} | {fmt(throttled_pct(a, b))} "
                         f"| {fmt(ok, '.4f')} | {fmt(dropped, '.0f')} |")
            if ok is not None and ok > 0.99:
                pts.append((c, achieved))
            if lvl.name == "rps-15":
                at15.append((c, achieved))
        pts.sort()
        x = None
        for (c0, a0), (c1, a1) in zip(pts, pts[1:]):
            if c0 <= HPA_TARGET_M <= c1 and c1 > c0:
                x = a0 + (a1 - a0) * (HPA_TARGET_M - c0) / (c1 - c0)
        results.append(x)
        lines.append(f"| {run.name} | **1× (req/s at 175m)** | **{fmt(x, '.2f')}** | | | | |")
    valid = [r for r in results if r is not None]
    med = statistics.median(valid) if valid else None
    diff = None if med is None else 100 * (med - SPIKE_1X) / SPIKE_1X
    lines += ["", f"**1× (real app): median {med_min_max(valid, '.2f')} req/s, n = {len(valid)}.** "
              f"SPIKE 1× = {SPIKE_1X}. Difference: {fmt(diff, '+.1f')}% "
              f"({'> 10%: PLAN amendment needed' if diff is not None and abs(diff) > 10 else 'within 10%: no amendment needed'}).", ""]
    return lines, {"median": med, "diff_pct": diff, "runs": results, "at15": at15}


def section_e1_estimate(shed: dict, onex: dict) -> list[str]:
    """Static estimate of the E1 one-replica phase (before scale-out) from the measured costs."""
    idle = shed["idle"]
    c_shed = statistics.median(shed["cost"][90])
    c_served = statistics.median((c - idle) / a for c, a in onex["at15"])
    critical_edge_m = 0.97 * 250
    checkout, others = 0.20 * 90, 0.80 * 90
    demand = idle + others * c_shed + checkout * c_served
    # Fraction f of /checkout served when u settles at the CRITICAL edge (everything else shed):
    # idle + others*c_shed + checkout*(f*c_served + (1-f)*c_shed) = critical_edge
    f = (critical_edge_m - idle - others * c_shed - checkout * c_shed) / (checkout * (c_served - c_shed))
    f = max(0.0, min(1.0, f))
    t_max = 0.01 * 300 / (1 - f) if f < 1 else None
    label = "static estimate (not an experiment result)"
    return [f"## E1 risk: the one-replica phase at 6× — {label}", "",
            f"**Every number in this section is a {label}.** It is arithmetic on the check results above, "
            "not a measurement of E1, and it doesn't replace the pre-registered E1 runs.", "",
            "Inputs, all from the tables above: idle CPU = shed-cost idle median; shed cost = median at 90 req/s; "
            "served cost = (CPU at 15 req/s − idle) / achieved, median of 3 runs. One replica, 90 req/s, mix 20% "
            "/checkout. Ignores the 1 s window dynamics, CFS throttling and queueing, so it is a rough guide for the "
            "pre-registered E1 decision only.", "",
            f"| quantity | {label} |", "|---|---|",
            f"| idle CPU (m) | {idle:.1f} |",
            f"| shed cost (ms/request, 90 req/s) | {c_shed:.3f} |",
            f"| served cost (ms/request, 15 req/s, full mix) | {c_served:.2f} |",
            f"| CPU if all 18 req/s /checkout are served and 72 req/s shed (m) | {demand:.1f} (u {demand / 250:.2f}) |",
            f"| CRITICAL edge (m) | {critical_edge_m:.1f} (u 0.97) |",
            f"| /checkout fraction served at the CRITICAL edge | {f:.3f} |",
            f"| longest one-replica phase that still allows 99.0% over the 300 s window (s) | {fmt(t_max)} |", ""]


def section_cpu_tools(root: Path) -> list[str]:
    d = root / "cpu-tools"
    lines = ["## 5. cgroup vs `kubectl top` (the spike's 204m vs 251m)", "",
             "1 replica, HPA off, values-off, `/search` only, 130 s per level. "
             "`metrics.k8s.io` (what `kubectl top` shows) reports the `app` container's CPU averaged over its own "
             "`window` ending at `timestamp`; the comparison column is the pod cgroup over exactly that interval "
             "(interpolated between 1 s node-side samples). Spike-style = cgroup read before the k6 Job is "
             "created and after it completes, the spike's method.", ""]
    for rate_dir in sorted(d.glob("rate-*"), key=lambda p: int(p.name.split("-")[1])):
        s = load_jsonl(rate_dir / "pod.jsonl")
        w = load_window(s, 10, 110)
        steady = None if w is None else cpu_m(*w)
        thr = None if w is None else throttled_pct(*w)
        ss = {}
        for line in (rate_dir / "spike-style.txt").read_text().splitlines():
            parts = line.split()
            ss[parts[0]] = {"t": float(parts[1]), "usage_usec": int(parts[3])}
        spike_style = (ss["after"]["usage_usec"] - ss["before"]["usage_usec"]) / (ss["after"]["t"] - ss["before"]["t"]) / 1000
        span = ss["after"]["t"] - ss["before"]["t"]
        lines += [f"### {rate_dir.name.replace('-', ' ')} req/s", "",
                  f"- steady-state cgroup (110 s window from 10 s after load start): **{fmt(steady)} m**, throttled {fmt(thr)}%",
                  f"- spike-style before/after over {span:.1f} s (includes Job start-up and tail): **{spike_style:.1f} m**", "",
                  "| metrics.k8s.io timestamp | window (s) | `app` container (m) | pod cgroup same interval (m) | difference (m) |",
                  "|---|---|---|---|---|"]
        for rec in load_jsonl(rate_dir / "metrics-api.jsonl"):
            t_end = ts(rec["timestamp"])
            win = float(rec["window"].rstrip("s"))
            app = next((c for c in rec["containers"] if c["name"] == "app"), None)
            app_m = None if app is None else cpu_quantity_m(app["usage"]["cpu"])
            u0, u1 = usage_at(s, t_end - win), usage_at(s, t_end)
            cg = None if u0 is None or u1 is None else (u1 - u0) / win / 1000
            diff = None if app_m is None or cg is None else app_m - cg
            lines.append(f"| {rec['timestamp']} | {win:g} | {fmt(app_m)} | {fmt(cg)} | {fmt(diff, '+.1f')} |")
        lines.append("")
    # The spike's own before/after span at the anomalous level (spike/raw/q2_cluster/r030).
    spike = Path(__file__).resolve().parent.parent / "spike" / "raw" / "q2_cluster"
    a = json.loads((spike / "r030.cpu_before.json").read_text())
    b = json.loads((spike / "r030.cpu_after.json").read_text())
    span = (b["t_ns"] - a["t_ns"]) / 1e9
    m = (b["usage_usec"] - a["usage_usec"]) / span / 1000
    lines += ["### The spike's 30 req/s level, re-read", "",
              f"- `spike/raw/q2_cluster/r030.cpu_before/after.json`: span **{span:.1f} s**, cgroup average **{m:.1f} m**.",
              "- The k6 run at that level was 40 s (`spike/scripts/sweep.sh` default `DUR=${4:-40s}`; the duration "
              f"isn't in the raw log). So {100 * (span - 40) / span:.0f}% of the averaging span had no k6 load, which "
              "pulls a saturated 250m down. `kubectl top` reported a single 10–20 s window inside the saturated period.", ""]
    return lines


def section_k6_capacity(root: Path, name: str = "k6-capacity",
                        title: str = "## 6. k6 capacity at 6× (target `/livez`, no app result)",
                        script: str = "`k6/mix.js`") -> tuple[list[str], dict]:
    d = root / name
    m = k6_metrics(d / "k6-summary.json")
    dropped = k6_value(m, "dropped_iterations", "count")
    measured = k6_value(m, "http_reqs{phase:measure}", "count")
    achieved = None if measured is None else measured / 300
    cg = []
    for line in (d / "k6-cgroup.txt").read_text().splitlines():
        p = line.split()
        if len(p) >= 13:
            cg.append({"t": float(p[0]), "usage_usec": int(p[2]), "nr_periods": int(p[4]),
                       "nr_throttled": int(p[6]), "mem": int(p[10]),
                       "peak": None if p[12] == "na" else int(p[12])})
    t0 = cg[0]["t"]
    meas = [r for r in cg if t0 + 60 <= r["t"] <= t0 + 360]
    k6_cpu = None if len(meas) < 2 else cpu_m(meas[0], meas[-1])
    k6_thr = None if len(meas) < 2 else throttled_pct(meas[0], meas[-1])
    max_cur = max(r["mem"] for r in cg) / 2**20
    peaks = [r["peak"] for r in cg if r["peak"] is not None]
    peak = max(peaks) / 2**20 if peaks else None
    pod = json.loads((d / "k6-pod.json").read_text())
    term = pod["status"]["containerStatuses"][0]["state"].get("terminated", {})
    size = kv_file(d / "k6-json-size.txt")
    # /livez bypasses the shedder, so the request counters don't move: align the app window on
    # the k6 pod's cgroup samples instead (same VM clock), measure phase 70-350 s.
    app = load_jsonl(d / "app-pod.jsonl")
    inside = [r for r in app if t0 + 70 <= r["t"] <= t0 + 350]
    app_m = None if len(inside) < 2 else cpu_m(inside[0], inside[-1])
    app_thr = None if len(inside) < 2 else throttled_pct(inside[0], inside[-1])
    top = re.findall(r"^\S+\s+(\d+)m\s+(\d+)Mi", (d / "k6-top.txt").read_text(), re.M)
    vus_max = k6_value(m, "vus_max", "max")
    lines = [title, "",
             f"{script} LEVEL=6, full run shape (60 s warm-up + 300 s measure), all scenarios to `/livez`, "
             "JSON-lines output on, Job CPU 500m request = limit, memory limit 1536Mi for this check. "
             "k6 CPU/memory from its pod cgroup on the node every 5 s; measure phase = 60–360 s after the first sample.", "",
             "| measure | value |", "|---|---|",
             f"| dropped_iterations (whole run) | {fmt(dropped, '.0f')} |",
             f"| vus_max (allocated VUs, whole run) | {fmt(vus_max, '.0f')} |",
             f"| achieved req/s in measure (http_reqs{{phase:measure}} / 300) | {fmt(achieved, '.2f')} (target 90) |",
             f"| k6 CPU in measure phase (m) | {fmt(k6_cpu)} of 500 |",
             f"| k6 CFS throttled periods in measure phase | {fmt(k6_thr)}% |",
             f"| k6 memory.current, max of 5 s samples (MiB) | {max_cur:.1f} |",
             f"| k6 memory.peak, max (MiB) | {fmt(peak)} |",
             f"| kubectl top k6 pod, max CPU / memory | {max((int(c) for c, _ in top), default=0)}m / {max((int(x) for _, x in top), default=0)}Mi ({len(top)} samples) |",
             f"| k6 container exit code / reason | {term.get('exitCode', 'n/a')} / {term.get('reason', 'n/a')} |",
             f"| k6 JSON output gzip / uncompressed (bytes) | {size.get('k6_json_gz_bytes', 'n/a')} / {size.get('k6_json_uncompressed_bytes', 'n/a')} |",
             f"| app pod CPU while serving /livez at 90 req/s, 70–350 s (m) | {fmt(app_m)}, throttled {fmt(app_thr)}% |", ""]
    return lines, {"peak_mib": peak, "max_cur_mib": max_cur, "dropped": dropped, "achieved": achieved, "m": m}


def main(root_dir: str) -> None:
    root = Path(root_dir)
    doc = ["# Checkpoint 3 checks: summary", "",
           "Generated by `scripts/summarise_checks.py` from the raw files under `experiments/checks/`. Do not edit.",
           "Known-unknown checks (PLAN.md), not experiments: no run here records /checkout at 6×. "
           "Environment: the `fingerprint.txt` in each check folder; host swap before/after in each `host-memory.txt`.", ""]
    sc, shed = section_shed_cost(root)
    doc += sc
    ox, onex = section_1x(root)
    doc += ox
    doc += section_e1_estimate(shed, onex)
    doc += section_cpu_tools(root)
    kc, _ = section_k6_capacity(root)
    doc += kc
    if (root / "k6-capacity-a6").exists():
        ka, a6 = section_k6_capacity(
            root, "k6-capacity-a6", "## 6b. k6 capacity at 6×, A6 split scenarios (target `/livez`, no app result)",
            "`k6/mix.js` at the A6 commit (measure = 180 s + 120 s `window:steady` scenarios per route),")
        doc += ka
        doc += ["Secondary window (`window:steady`, last 120 s) per route, from the same summary JSON:", "",
                "| route tag | http_reqs | req/s over 120 s |", "|---|---|---|"]
        for key in sorted(k for k in a6["m"] if k.startswith("http_reqs{") and "window:steady" in k):
            n = k6_value(a6["m"], key, "count")
            doc.append(f"| `{key}` | {fmt(n, '.0f')} | {fmt(None if n is None else n / 120, '.2f')} |")
        doc.append("")
    doc += section_reset(root)
    doc += ["## Host swap (from each check's `host-memory.txt`)", "", "| check | before | after |", "|---|---|---|"]
    for name in ("runner-reset", "shed-cost", "one-x", "cpu-tools", "k6-capacity", "k6-capacity-a6"):
        f = root / name / "host-memory.txt"
        if f.exists():
            used = re.findall(r"used = (\S+)", f.read_text())
            doc.append(f"| {name} | {used[0] if used else 'n/a'} | {used[1] if len(used) > 1 else 'n/a'} |")
    doc.append("")
    (root / "SUMMARY.md").write_text("\n".join(doc))


if __name__ == "__main__":
    main(sys.argv[1])
