"""INC-6 / A8: recompute every recorded run with the current analysis and show what the
previous run's pod contributed. Reads raw run folders only; writes nothing but stdout.

Usage: .venv/bin/python experiments/checks/stale-series/recompute.py > experiments/checks/stale-series/output.txt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from experiments import analysis as A  # noqa: E402

RUNS = ["experiments/checks/runner-smoke/run-01-on", "experiments/checks/runner-smoke/run-02-on",
        "experiments/results/e5b/raw/run-01-on", "experiments/results/e5b/raw/run-02-on"]
METRICS = ("shed_at_60", "shed_whole_run", "shed_counter_delta", "shed_count")


def unfiltered(run_dir: Path) -> A.Run:
    """The same analysis with the A8 pod filter switched off (what the stored verdict saw)."""
    real = A.restrict_to_pods
    A.restrict_to_pods = lambda doc, pods: (doc, [])
    try:
        return A.read_run(run_dir)
    finally:
        A.restrict_to_pods = real


def verdict(doc: dict) -> str:
    return doc["verdict"] + (f" ({'; '.join(doc['reasons'])})" if doc["reasons"] else "")


def fmt(v) -> str:
    return "n/a" if v is None else f"{v:g}"


def main() -> None:
    print(f"analysis_sha: {A.ANALYSIS_SHA}")
    print()
    print("| Run | Stored verdict | Recomputed verdict | ⚠ recomputed | Previous run's pod "
          "(series dropped per pod-filtered export) | Stale contribution (unfiltered → filtered) |")
    print("|---|---|---|---|---|---|")
    for rel in RUNS:
        d = REPO / rel
        stored = json.loads((d / "validity.json").read_text())
        now, old = A.read_run(d), unfiltered(d)
        pods = A.run_pods(A.load_jsonl(d / "pods-watch.jsonl"))
        per_export = []
        for p in sorted((d / "prom").glob("*.json")):
            if p.stem not in A.APP_POD_EXPORTS + A.SUBJECT_POD_EXPORTS:
                continue
            stale = set(now.m.get("excluded_pods") or [])
            n = sum(1 for x in A.restrict_to_pods(A.load_json(p), pods)[1] if x["metric"]["pod"] in stale)
            if n:
                per_export.append(f"{p.stem} {n}")
        contrib = []
        for k in METRICS:
            a, b = old.m.get(k), now.m.get(k)
            if a != b:
                contrib.append(f"{k} {fmt(a)} → {fmt(b)} (Δ {fmt(None if a is None or b is None else a - b)})")
        print(f"| {rel.split('/')[-3] if 'results' in rel else 'smoke'}/{d.name} | {verdict(stored)} | "
              f"{verdict(A.validity_doc(now))} | {'; '.join(now.warnings) or 'none'} | {', '.join(now.m.get('excluded_pods') or []) or '—'}"
              f"{' (' + ', '.join(per_export) + ')' if per_export else ''} | {'; '.join(contrib) or 'none'} |")


if __name__ == "__main__":
    main()
