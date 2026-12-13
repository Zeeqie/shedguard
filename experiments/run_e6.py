"""E6 (PLAN.md): apply each seeded mutant to a throwaway copy of HEAD and run the unit tests.

Usage: python experiments/run_e6.py [--ref REF --out DIR]
  default   test HEAD (tree must be clean) and write experiments/results/e6/raw/
  --ref     test this commit instead (tree and mutants both come from it), e.g. the git_sha in
            the committed raw/fingerprint.json, so CI can reproduce the recorded result
  --out     write the raw files to DIR (must not exist) instead of the committed raw/

For the baseline (no patch) and each experiments/mutants/m<N>.patch (read from the commit):
  1. export the commit's tree (git archive REF) into a new temp dir; the real tree is never touched
  2. apply the patch there (git apply; outside a repository it works like patch(1))
  3. run pytest there, with this module loaded as a plugin that records every outcome by node ID
  4. write experiments/results/e6/raw/<name>.json

Raw files hold no timings, paths or dates, so a re-run of the same commit gives the same bytes.
Classification (PLAN.md row E6; a mutant is killed only if a test fails, not if the suite crashes):
  KILLED    exit 1, >= 1 failed, 0 errors
  SURVIVED  exit 0
  BROKEN    anything else: patch doesn't apply, collection/import error (exit 2/4, errors > 0),
            or no tests (exit 5). Counts as not killed.
The baseline must be CLEAN (exit 0, 0 failed, 0 errors), otherwise the mutants aren't run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MUTANTS_DIR = REPO / "experiments" / "mutants"
RAW = REPO / "experiments" / "results" / "e6" / "raw"
MUTANTS = ("m1", "m2", "m3", "m4", "m5")  # pre-registered in PLAN.md row E6
REPORT_ENV = "E6_REPORT"
PLUGIN = "experiments.run_e6"
PACKAGES = ("fastapi", "starlette", "prometheus_client", "pytest", "httpx")


# ---------- classification (pure) ----------

def classify(applied: bool, exit_code: int | None, counts: dict[str, int]) -> str:
    if not applied:
        return "BROKEN"
    if exit_code == 0:
        return "SURVIVED"
    if exit_code == 1 and counts["failed"] >= 1 and counts["errors"] == 0:
        return "KILLED"
    return "BROKEN"


def baseline_status(exit_code: int | None, counts: dict[str, int]) -> str:
    clean = exit_code == 0 and counts["failed"] == 0 and counts["errors"] == 0
    return "CLEAN" if clean else "NOT CLEAN"


def patch_description(patch_text: str) -> str:
    """First line of the patch (free text before the first `diff --git`, ignored by git apply)."""
    first = patch_text.splitlines()[0] if patch_text else ""
    return "" if first.startswith("diff --git") else first


# ---------- pytest plugin (loaded with -p experiments.run_e6 inside the temp copy) ----------

_outcomes: dict[str, str] = {}


_RANK = {"passed": 0, "skipped": 0, "failed": 1, "error": 2}


def _set(store: dict[str, str], nodeid: str, outcome: str) -> None:
    # A later report replaces an earlier one unless it is less severe, so an error in
    # teardown wins over a passed call, and a failed call isn't hidden by a clean teardown.
    old = store.get(nodeid)
    if old is None or _RANK[outcome] >= _RANK[old]:
        store[nodeid] = outcome


def record_collect(store: dict[str, str], report) -> None:
    if report.failed:
        _set(store, report.nodeid or "<collection>", "error")


def record_test(store: dict[str, str], report) -> None:
    if report.when == "call":
        _set(store, report.nodeid, "failed" if report.failed else report.outcome)
    elif report.failed:
        _set(store, report.nodeid, "error")
    elif report.when == "setup" and report.skipped:
        _set(store, report.nodeid, "skipped")


def pytest_collectreport(report) -> None:
    record_collect(_outcomes, report)


def pytest_runtest_logreport(report) -> None:
    record_test(_outcomes, report)


def pytest_sessionfinish(session, exitstatus) -> None:
    path = os.environ.get(REPORT_ENV)
    if path:
        Path(path).write_text(json.dumps(_outcomes, sort_keys=True))


def summarise_outcomes(outcomes: dict[str, str]) -> tuple[dict[str, int], list[str], list[str]]:
    counts = {k: 0 for k in ("passed", "failed", "errors", "skipped")}
    key = {"passed": "passed", "failed": "failed", "error": "errors", "skipped": "skipped"}
    for o in outcomes.values():
        counts[key[o]] += 1
    failed = sorted(n for n, o in outcomes.items() if o == "failed")
    errors = sorted(n for n, o in outcomes.items() if o == "error")
    return counts, failed, errors


# ---------- runner ----------

def run_git(*args: str, cwd: Path = REPO) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def require_clean_tree() -> None:
    """Results written into the repo must come from a committed tree: E6 tests HEAD only."""
    dirty = [line for line in run_git("status", "--porcelain").splitlines()
             if not line[3:].startswith("experiments/results/e6/")]
    if dirty:
        raise SystemExit("refusing: uncommitted changes outside experiments/results/e6/:\n"
                         + "\n".join(dirty))


def resolve(ref: str) -> str:
    return run_git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def read_patch(sha: str, mutant: str) -> bytes | None:
    proc = subprocess.run(["git", "show", f"{sha}:experiments/mutants/{mutant}.patch"],
                          cwd=REPO, capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def run_one(name: str, sha: str, patch: bytes | None) -> dict:
    with tempfile.TemporaryDirectory(prefix="e6-") as tmp:
        work = Path(tmp) / "repo"
        work.mkdir()
        archive = subprocess.run(["git", "archive", sha], cwd=REPO, check=True,
                                 capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(work)], input=archive, check=True)
        doc: dict = {"name": name}
        if patch is not None:
            doc["description"] = patch_description(patch.decode())
            doc["patch_sha256"] = hashlib.sha256(patch).hexdigest()
            applied = subprocess.run(["git", "apply", "-"], cwd=work, input=patch,
                                     capture_output=True).returncode == 0
            doc["applied"] = applied
            if not applied:
                counts, failed, errors = summarise_outcomes({})
                doc |= {"exit_code": None, "counts": counts, "failed": failed, "errors": errors,
                        "classification": classify(False, None, counts)}
                return doc
        report = Path(tmp) / "report.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST"))}
        env |= {REPORT_ENV: str(report), "PYTHONPATH": str(work), "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0"}
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", PLUGIN,
                               "-p", "no:cacheprovider"], cwd=work, env=env,
                              capture_output=True, text=True)
        outcomes = json.loads(report.read_text()) if report.is_file() else {}
        counts, failed, errors = summarise_outcomes(outcomes)
        doc |= {"exit_code": proc.returncode, "counts": counts, "failed": failed,
                "errors": errors}
        if patch is None:
            doc["status"] = baseline_status(proc.returncode, counts)
        else:
            doc["classification"] = classify(True, proc.returncode, counts)
        return doc


def sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def fingerprint(git_sha: str) -> dict:
    return {
        "git_sha": git_sha,
        "git_dirty": False,  # the tested tree is a git archive of git_sha, never the work tree
        "mac_model": sysctl("hw.model"),
        "cpu": sysctl("machdep.cpu.brand_string"),
        "host_ram_bytes": sysctl("hw.memsize"),
        "os": platform.platform(),
        "python": platform.python_version(),
        "packages": {p: metadata.version(p) for p in PACKAGES},
        "pytest_args": "-q -p experiments.run_e6 -p no:cacheprovider",
    }


def write(path: Path, doc: dict) -> None:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="E6: run the unit tests against each seeded mutant")
    ap.add_argument("--ref", default="HEAD", help="commit to test (default HEAD)")
    ap.add_argument("--out", type=Path, default=RAW, help="output folder (must not exist)")
    args = ap.parse_args(argv)
    out = args.out.resolve()
    if out == RAW:
        if args.ref != "HEAD":
            raise SystemExit("refusing: --ref needs --out (the committed raw/ is for HEAD only)")
        require_clean_tree()
    if out.exists():
        raise SystemExit(f"refusing: {out} already exists (results are never overwritten)")
    sha = resolve(args.ref)
    patches = {m: read_patch(sha, m) for m in MUTANTS}
    missing = [m for m, text in patches.items() if text is None]
    if missing:
        raise SystemExit(f"missing pre-registered mutants at {sha[:12]}: " + ", ".join(missing))
    out.mkdir(parents=True)
    write(out / "fingerprint.json", fingerprint(sha))
    base = run_one("baseline", sha, None)
    write(out / "baseline.json", base)
    print(f"baseline: {base['status']} exit {base['exit_code']} {base['counts']}")
    if base["status"] != "CLEAN":
        print("baseline not clean: mutants not run", file=sys.stderr)
        return 1
    for m, patch in patches.items():
        doc = run_one(m, sha, patch)
        write(out / f"{m}.json", doc)
        print(f"{m}: {doc['classification']} exit {doc['exit_code']} {doc['counts']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
