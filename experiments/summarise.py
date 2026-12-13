"""Regenerate experiments/results/<exp>/SUMMARY.md from raw/ only (byte-identical on re-run).

Usage: python experiments/summarise.py [EXP ...] [--check]
  EXP      e1 | e4 | e5b | e5info | e6 (default: every experiments/results/<exp>/ that exists)
  --check  write nothing; exit 1 if any SUMMARY.md would change (CI regeneration diff)

A results folder with no runs yet (for example only a committed schedule.txt, written before
the runs as pre-registration) is "not started": it is skipped, not summarised, and not a
--check failure. A SUMMARY.md in a folder with no runs is stale and fails --check.

Verdicts follow experiments/PLAN.md "Experiments" exactly (experiments/analysis.py). Each
condition counts its first N valid runs in run order; invalid runs are listed and counted in
"valid / attempted" but never enter a median. Too few valid runs -> INCOMPLETE, no verdict.
The secondary window (t = 240-360 s) is reported, never pass/fail.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from experiments import analysis as A  # noqa: E402
from experiments import run_e6 as E6  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"
ENV_FIELDS = ("git_sha", "mac_model", "cpu", "host_ram_bytes", "macos", "docker_desktop_limits",
              "docker", "k3d", "k8s_node", "kubectl", "helm", "kube_prometheus_stack",
              "metrics_server", "hpa_controller_flags", "k6_image", "image_app_in_cluster")
TITLES = {"e1": "E1 critical availability (+ E2, E3, E5a from the same runs)",
          "e4": "E4 ablation: wrong threshold", "e5b": "E5b no false shedding at 0.8×",
          "e5info": "E5-info shedding at exactly 1×"}


def check_stored_validity(run_dir: Path, run: A.Run) -> dict | None:
    """A8: validity.json is never edited. If it differs from the value recomputed from raw/:
    made by a different analysis (analysis_sha differs or is missing) -> return the stored doc
    so SUMMARY.md shows both; made by this same analysis -> stop (raw or stored file changed)."""
    stored_path = run_dir / "validity.json"
    if not stored_path.is_file():
        return None
    stored = A.load_json(stored_path)
    sha = stored.get("analysis_sha")
    want = json.loads(json.dumps(A.validity_doc(run)))
    if {k: v for k, v in stored.items() if k != "analysis_sha"} == want:
        return None
    if sha == A.ANALYSIS_SHA:
        raise SystemExit(f"{run_dir}: validity.json differs from the value recomputed from raw/ "
                         "with the same analysis")
    return stored


def verdict_text(doc: dict) -> str:
    v = doc.get("verdict", "?")
    reasons = doc.get("reasons") or []
    return v + (f" ({'; '.join(reasons)})" if reasons else "")


def fingerprint(run_dir: Path) -> dict[str, str]:
    p = run_dir / "fingerprint.txt"
    out = {}
    if p.is_file():
        for line in p.read_text().splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                out[k] = v
    return out


def flags(r: A.Run) -> str:
    return "; ".join(["⚠ " + w for w in r.warnings]) or ""


def status(r: A.Run, counted_ids: set[int]) -> str:
    if not r.valid:
        return "INVALID"
    return "valid, counted" if r.index in counted_ids else "valid, extra (not counted)"


def hpa_vs_gauge(run_dir: Path) -> dict:
    """E5-info, descriptive: the HPA's utilisation and the shedder's 1 s gauge in the measure
    phase. Times: hpa.jsonl is host clock (converted with the run's measured offset), the
    Prometheus export is VM clock, as in experiments/analysis.py."""
    meta = A.load_json(run_dir / "run.json")
    t0 = float(meta["t0_vm"])
    off = float(meta["clock_offset_vm_minus_host_s"])
    start, end = t0 + A.WARMUP_S, t0 + A.WARMUP_S + int(meta["measure_s"])
    hpa = [h for h in A.load_jsonl(run_dir / "hpa.jsonl")
           if start <= h["t_host"] + off <= end and h["cpu_util_pct"] is not None]
    pct_ = [h["cpu_util_pct"] for h in hpa]
    pods = A.run_pods(A.load_jsonl(run_dir / "pods-watch.jsonl"))
    gauge, _ = A.restrict_to_pods(A.load_json(run_dir / "prom" / "cpu_utilization.json"), pods)
    u = [float(v) for s in A.prom_series(gauge) for t, v in s["values"] if start <= float(t) <= end]
    return {"hpa_n": len(pct_), "hpa_med": A.median(pct_), "hpa_max": max(pct_),
            "desired": sorted({h["desired"] for h in hpa}), "u_n": len(u),
            "u_med": A.median(u), "u_max": max(u), "u_above": sum(x > 0.70 for x in u) / len(u)}


def summarise(exp: str, base: Path = RESULTS) -> str:
    if exp == "e6":
        return summarise_e6(base)
    cfg = A.EXPERIMENTS[exp]
    exp_dir = base / exp
    raw = exp_dir / "raw"
    runs = A.load_runs(raw)
    recorded = {r.path: d for r in runs if (d := check_stored_validity(raw / r.path, r)) is not None}
    n = cfg["runs"]
    conds = cfg["conditions"]
    counted = {c: A.counted(runs, c, n) for c in conds}
    counted_ids = {r.index for rs in counted.values() for r in rs}
    sched = exp_dir / "schedule.txt"
    order = A.read_schedule(sched) if sched.is_file() else []

    L: list[str] = []
    L.append(f"# {exp.upper()} results: {TITLES[exp]}")
    L.append("")
    L.append("Generated by `experiments/summarise.py` from `raw/` only; do not edit. Rules: "
             "`experiments/PLAN.md`. Counted = the first "
             f"{n} valid runs per condition in run order. Median (min – max) over counted runs.")
    L.append("")
    L.append(f"Schedule (`schedule.txt`): {', '.join(order) if order else 'none'}. "
             f"Attempted runs: {len(runs)}.")
    L.append("")

    L.append("## Verdicts")
    L.append("")
    if cfg["verdicts"] == ("E5-info",):
        L.append("E5-info is informational: no verdict (PLAN.md).")
    else:
        L.append("| Exp | Verdict | Rule check |")
        L.append("|---|---|---|")
        for v in cfg["verdicts"]:
            verdict, why = A.VERDICTS[v](runs, n)
            L.append(f"| {v} | **{verdict}** | {why or '—'} |")
    L.append("")

    L.append("## Per condition (counted runs)")
    L.append("")
    L.append("| Condition | valid / attempted | checkout success | checkout p50 | checkout p99 | "
             "server p99 (whole window) | scale-out to 2 Ready | max Ready | shed count | goodput | "
             "restarts (sum) | ⚠ runs |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for c in conds:
        rs = counted[c]
        att = [r for r in runs if r.condition == c]
        val = [r for r in att if r.valid]
        g = lambda k: [r.m[k] for r in rs]  # noqa: E731
        restarts = sum(r.m["restarts"] or 0 for r in rs) if rs else None
        warn = sum(1 for r in att if r.warnings)
        L.append(f"| {c} | {len(val)} / {len(att)} | {A.med_range(g('checkout_success'), A.pct)} | "
                 f"{A.med_range(g('checkout_p50_ms'), A.ms)} | {A.med_range(g('checkout_p99_ms'), A.ms)} | "
                 f"{A.med_range(g('server_p99_ms'), A.ms)} | {A.med_range(g('scale_out_s'), A.sec)} | "
                 f"{A.med_range(g('max_ready'), str)} | {A.med_range(g('shed_count'), A.num)} | "
                 f"{A.med_range(g('goodput_rps'), lambda v: f'{v:.2f} req/s')} | "
                 f"{A.num(restarts)} | {warn} |")
    L.append("")
    if len(counted_ids) < n * len(conds):
        L.append(f"A condition with fewer than {n} valid runs has no verdict (INCOMPLETE).")
        L.append("")

    if exp in ("e1", "e4"):
        L.append("## Secondary window (t = 240–360 s; reported, never pass/fail)")
        L.append("")
        L.append("| Condition | checkout success | checkout p50 | checkout p99 |")
        L.append("|---|---|---|---|")
        for c in conds:
            rs = counted[c]
            L.append(f"| {c} | {A.med_range([r.m['steady_success'] for r in rs], A.pct)} | "
                     f"{A.med_range([r.m['steady_p50_ms'] for r in rs], A.ms)} | "
                     f"{A.med_range([r.m['steady_p99_ms'] for r in rs], A.ms)} |")
        L.append("")

    if exp == "e4":
        L.append("## Pairs (schedule positions 1+2, 3+4, …; a pair counts if both runs are valid)")
        L.append("")
        L.append("| Pair | ON run | ON-LOW run | max Ready ON / ON-LOW | scale-out ON / ON-LOW | starved | counted |")
        L.append("|---|---|---|---|---|---|---|")
        k_counted = 0
        for i, (on, low) in enumerate(A.e4_pairs(runs), 1):
            ok = bool(on and low and on.valid and low.valid)
            use = ok and k_counted < n
            k_counted += use
            st = A.yn(A.starved(on, low)) if ok else "—"
            mr = f"{on.m['max_ready']} / {low.m['max_ready']}" if ok else "—"
            so = f"{A.sec(on.m['scale_out_s'])} / {A.sec(low.m['scale_out_s'])}" if ok else "—"
            L.append(f"| {i} | {on.path if on else 'missing'} | {low.path if low else 'missing'} | "
                     f"{mr} | {so} | {st} | {A.yn(use)} |")
        L.append("")

    if exp in ("e1", "e4", "e5b", "e5info"):
        L.append("## Shed fraction (PLAN shed count / measure-phase requests)")
        L.append("")
        hdr = "| Run | total | " + " | ".join(f"{r} ({A.ROUTE_PRIORITY[r]})" for r in A.ROUTES) + " |"
        L.append(hdr)
        L.append("|---|---|" + "---|" * len(A.ROUTES))
        for r in [r for c in conds if c != "off" for r in counted[c]]:
            cells = []
            for route in A.ROUTES:
                s = r.m["shed_by_priority"].get(A.ROUTE_PRIORITY[route])
                q = r.m["route_requests"].get(route)
                cells.append("n/a" if s is None or not q else A.pct(s / q))
            L.append(f"| {r.path} | {A.pct(A.shed_fraction(r))} | " + " | ".join(cells) + " |")
        L.append("")
        L.append("Approximate: shed counts come from Prometheus increase() (extrapolated over the "
                 "window) and requests from k6, so values near 100% can slightly exceed it.")
        L.append("")

    if exp == "e5info":
        L.append("## HPA signal vs shedder signal (descriptive; not pre-registered, no verdict)")
        L.append("")
        L.append("Measure phase (t = 60–360 s), counted runs. HPA = `hpa.jsonl` (the HPA's "
                 "reported CPU utilisation of the request, every 5 s; it scales out only above "
                 "77%, the 70% target plus the 0.1 tolerance). Shedder = "
                 "`prom/cpu_utilization.json` (the app's 1 s CPU gauge u, scraped every 5 s, "
                 "this run's pod only), shown as % of the request.")
        L.append("")
        L.append("| Run | HPA samples | HPA % median | HPA % max | HPA desired replicas | "
                 "gauge samples | gauge median | gauge max | gauge samples above 70% |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for r in counted["on"]:
            sig = hpa_vs_gauge(raw / r.path)
            L.append(f"| {r.path} | {sig['hpa_n']} | {sig['hpa_med']:g}% | {sig['hpa_max']:g}% | "
                     f"{', '.join(str(d) for d in sig['desired'])} | {sig['u_n']} | "
                     f"{sig['u_med'] * 100:.1f}% | {sig['u_max'] * 100:.1f}% | "
                     f"{sig['u_above'] * 100:.0f}% |")
        L.append("")

    L.append("## Runs (every attempted run)")
    L.append("")
    warm = exp == "e4"  # A9: E4 reports the warm-up shed (t = 60 s) instead of using it for validity
    L.append("| Run | Status | Reasons | checkout success | p99 | scale-out (watch / Prometheus) | "
             "max Ready | shed (PLAN / counter Δ / whole run) | "
             + ("warm-up shed (t = 60 s) | " if warm else "") + "achieved req/s | restarts | swap Δ | ⚠ |")
    L.append("|---|---|---|---|---|---|---|---|" + ("---|" if warm else "") + "---|---|---|---|")
    for r in runs:
        m = r.m
        if m:
            cells = (f"{A.pct(m['checkout_success'])} | {A.ms(m['checkout_p99_ms'])} | "
                     f"{A.sec(m['scale_out_s'])} / {A.sec(m['scale_out_prom_s'])} | {m['max_ready']} | "
                     f"{A.num(m['shed_count'])} / {A.num(m['shed_counter_delta'])} / {A.num(m['shed_whole_run'])} | "
                     + (f"{A.num(m['shed_at_60'])} | " if warm else "")
                     + f"{A.num(m['achieved_rps'])} | {A.num(m['restarts'])} | "
                     f"{'n/a' if m['swap_growth_mb'] is None else format(m['swap_growth_mb'], '.1f') + ' MB'}")
        else:
            cells = " | ".join(["n/a"] * (9 if warm else 8))
        L.append(f"| {r.path} | {status(r, counted_ids)} | {'; '.join(r.reasons) or '—'} | {cells} | "
                 f"{flags(r) or '—'} |")
    L.append("")

    if recorded:
        L.append("## Stored validity differs from the recomputed one (A8)")
        L.append("")
        L.append("`validity.json` was written at run time by an earlier analysis and is kept unedited. "
                 "Every table above follows the recomputed validity (current analysis). "
                 "The current analysis hash isn't printed, so an unrelated edit to the analysis "
                 "doesn't change this file.")
        L.append("")
        L.append("| Run | As recorded | Recomputed (current analysis) | Recorded analysis |")
        L.append("|---|---|---|---|")
        by_path = {r.path: r for r in runs}
        for path, doc in sorted(recorded.items()):
            now = A.validity_doc(by_path[path])
            sha = doc.get("analysis_sha")
            L.append(f"| {path} | {verdict_text(doc)} | {verdict_text(now)} | "
                     f"{'`' + sha[:12] + '`' if sha else 'not recorded'} |")
        L.append("")

    L.append("## Environment (fingerprint.txt per run; distinct values)")
    L.append("")
    L.append("| Field | Value | Runs |")
    L.append("|---|---|---|")
    fps = {r.index: fingerprint(raw / r.path) for r in runs}
    for key in ENV_FIELDS + tuple(f"values_file[{c}]" for c in conds):
        seen: dict[str, list[int]] = {}
        for r in runs:
            fk = "values_file" if key.startswith("values_file[") else key
            if key.startswith("values_file[") and r.condition != key[12:-1]:
                continue
            seen.setdefault(fps[r.index].get(fk, "missing"), []).append(r.index)
        for v, idx in sorted(seen.items()):
            L.append(f"| {key} | {v} | {', '.join(f'{i:02d}' for i in idx)} |")
    L.append("")
    return "\n".join(L)


# ---------- E6: test the tests (raw = one JSON per mutant from experiments/run_e6.py) ----------

def load_e6(raw: Path) -> tuple[dict | None, dict[str, dict]]:
    """Baseline and mutant docs. A stored classification that differs from the one recomputed
    from the same file's exit code and counts means raw/ was edited: stop."""
    base_path = raw / "baseline.json"
    base = A.load_json(base_path) if base_path.is_file() else None
    if base is not None and base["status"] != E6.baseline_status(base["exit_code"], base["counts"]):
        raise SystemExit(f"{base_path}: stored status differs from the recomputed one")
    docs = {}
    for m in E6.MUTANTS:
        path = raw / f"{m}.json"
        if not path.is_file():
            continue
        d = A.load_json(path)
        if d["classification"] != E6.classify(d["applied"], d["exit_code"], d["counts"]):
            raise SystemExit(f"{path}: stored classification differs from the recomputed one")
        docs[m] = d
    return base, docs


def verdict_e6(base: dict | None, docs: dict[str, dict]) -> tuple[str, str]:
    """PLAN.md row E6: PASS if every mutant gives >= 1 failing test (KILLED)."""
    if base is None:
        return "INCOMPLETE", "no baseline run"
    if base["status"] != "CLEAN":
        return "INVALID", f"baseline not clean (exit {base['exit_code']}, " \
            f"{base['counts']['failed']} failed, {base['counts']['errors']} errors)"
    missing = [m for m in E6.MUTANTS if m not in docs]
    if missing:
        return "INCOMPLETE", "not run: " + ", ".join(missing)
    not_killed = [f"{m} {d['classification']}" for m, d in docs.items()
                  if d["classification"] != "KILLED"]
    if not_killed:
        return "FAIL", "not killed: " + ", ".join(not_killed)
    return "PASS", f"{len(docs)} / {len(E6.MUTANTS)} KILLED"


def patch_matches(mutants_dir: Path, d: dict) -> str:
    p = mutants_dir / f"{d['name']}.patch"
    if not p.is_file():
        return "patch file missing"
    return "yes" if hashlib.sha256(p.read_bytes()).hexdigest() == d["patch_sha256"] else "NO"


def summarise_e6(base_dir: Path = RESULTS, mutants_dir: Path = E6.MUTANTS_DIR) -> str:
    raw = base_dir / "e6" / "raw"
    base, docs = load_e6(raw)
    verdict, why = verdict_e6(base, docs)
    L: list[str] = []
    L.append("# E6 results: test the tests (seeded mutants)")
    L.append("")
    L.append("Generated by `experiments/summarise.py` from `raw/` only; do not edit. Rules: "
             "`experiments/PLAN.md` row E6. Raw: `experiments/run_e6.py` (each mutant applied "
             "to a temp copy of the committed tree, full pytest suite, 1 run per mutant). "
             "KILLED = exit 1, ≥ 1 failed, 0 errors; SURVIVED = exit 0; BROKEN = anything else "
             "(not killed).")
    L.append("")
    L.append("## Verdict")
    L.append("")
    L.append("| Exp | Verdict | Rule check |")
    L.append("|---|---|---|")
    L.append(f"| E6 | **{verdict}** | {why} |")
    L.append("")
    L.append("## Runs")
    L.append("")
    L.append("| Run | What it breaks | Applied | Exit | Passed | Failed | Errors | Skipped | "
             "Result | Patch = committed file |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    rows = ([base] if base else []) + [docs[m] for m in E6.MUTANTS if m in docs]
    for d in rows:
        c = d["counts"]
        is_base = d["name"] == "baseline"
        what = "nothing (no patch)" if is_base else d["description"].split(": ", 1)[-1]
        L.append(f"| {d['name']} | {what} | {'—' if is_base else ('yes' if d['applied'] else 'NO')} "
                 f"| {A.num(d['exit_code'])} | {c['passed']} | {c['failed']} | {c['errors']} | "
                 f"{c['skipped']} | **{d['status'] if is_base else d['classification']}** | "
                 f"{'—' if is_base else patch_matches(mutants_dir, d)} |")
    L.append("")
    L.append("## Failing tests per run (sorted node IDs)")
    L.append("")
    for d in rows:
        ids = [("failed", n) for n in d["failed"]] + [("error", n) for n in d["errors"]]
        L.append(f"**{d['name']}** ({len(ids)})" + (":" if ids else ": none"))
        L.append("")
        for kind, n in ids:
            L.append(f"- {kind}: `{n}`")
        if ids:
            L.append("")
    L.append("## Environment (raw/fingerprint.json)")
    L.append("")
    L.append("| Field | Value |")
    L.append("|---|---|")
    fp_path = raw / "fingerprint.json"
    fp = A.load_json(fp_path) if fp_path.is_file() else {}
    for k in sorted(fp):
        v = fp[k]
        if isinstance(v, dict):
            v = ", ".join(f"{pk} {pv}" for pk, pv in sorted(v.items()))
        L.append(f"| {k} | {v} |")
    if not fp:
        L.append("| fingerprint | missing |")
    L.append("")
    return "\n".join(L)


SUMMARISED = (*A.EXPERIMENTS, "e6")


def started(exp: str, base: Path = RESULTS) -> bool:
    """At least one run is in raw/: a run folder (E1-E5) or the E6 baseline result."""
    raw = base / exp / "raw"
    if exp == "e6":
        return (raw / "baseline.json").is_file()
    return bool(A.load_runs(raw))


def main(argv: list[str]) -> int:
    check = "--check" in argv
    exps = [a for a in argv if not a.startswith("--")]
    if not exps:
        exps = [e for e in SUMMARISED if (RESULTS / e).is_dir()]
    changed = []
    for exp in exps:
        if exp not in SUMMARISED:
            print(f"unknown experiment: {exp}", file=sys.stderr)
            return 2
        out = RESULTS / exp / "SUMMARY.md"
        if not started(exp, RESULTS):
            if out.is_file():
                print(f"{exp}: SUMMARY.md exists but raw/ has no runs", file=sys.stderr)
                changed.append(str(out))
            else:
                print(f"not started: {exp} (no runs in raw/)")
            continue
        text = summarise(exp, RESULTS)
        if check:
            if not out.is_file() or out.read_text() != text:
                changed.append(str(out))
        else:
            out.write_text(text)
            print(f"wrote {out}")
    if changed:
        print("would change: " + ", ".join(changed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
