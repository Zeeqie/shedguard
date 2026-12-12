"""Run one pre-registered experiment run (experiments/PLAN.md) end to end.

Usage: scripts/run-experiment.sh EXP CONDITION RUN_INDEX
       scripts/run-experiment.sh --smoke CONDITION RUN_INDEX   (runner check, not an experiment)

  EXP        e1 | e4 | e5b | e5info (experiments/analysis.py EXPERIMENTS, from PLAN.md)
  CONDITION  off | on | on-low (charts/shop/values-<cond>.yaml)
  RUN_INDEX  1-based; must be the next run and match line RUN_INDEX of
             experiments/results/<exp>/schedule.txt (committed before the first run)

Steps (each refusal exits 3 and records nothing as a run):
  1. Guards: schedule order; git tree clean (the experiment's own raw/ and SUMMARY.md
     excepted); values file committed unchanged; Grafana at 0 replicas (A1; A7.1: for the
     whole campaign, so the runner never scales it back up); no other k6
     pod running; k6 Job spec = A4 as rendered.
  2. Reset: scripts/reset-condition.sh (helm uninstall + install, 1 Ready, idle per A5,
     shed_total 0); then `helm get values` must equal the values file.
  3. k6 Job created suspended; the live Job spec is read back and must equal A4; then it is
     unsuspended and the live pod's resources must equal A4 too. Only now does the run folder
     exist: experiments/results/<exp>/raw/run-<NN>-<cond>/.
  4. While k6 runs (warm-up 60 s at 0.5x, measure at the experiment's level) and through the
     60 s cool-down: pods watch (primary scale-out source), HPA status every 5 s, k6 cgroup.
  5. Collect: k6 summary, Prometheus range/instant exports, restarts, host memory after,
     JSON-lines to experiments/local/ (sha256 + bytes only in the run folder, D8),
     validity.json (experiments/analysis.py, PLAN.md "Run validity rules").
A run folder is never deleted: an aborted run keeps whatever it collected and is INVALID.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from experiments import analysis as A  # noqa: E402

NS = "shop"
MON = "monitoring"
NODE = "k3d-shedguard-server-0"
APP_SEL = "app.kubernetes.io/name=shop"
GRAFANA_DEPLOY = "kps-grafana"
PROM = "/api/v1/namespaces/monitoring/services/kps-kube-prometheus-stack-prometheus:9090/proxy"
# Pinned by digest (spike/fingerprint.txt: image_k6), same as scripts/k6-job.sh.
K6_IMAGE = "grafana/k6:2.3.0@sha256:2dd4756ec6e14e62778916e1eb850108e4b499304c02df56760fa0bdb0fba0b8"
# PLAN.md A4: CPU request = limit = 500m; memory request 512Mi, limit 896Mi.
A4 = {"requests": {"cpu": "500m", "memory": "512Mi"}, "limits": {"cpu": "500m", "memory": "896Mi"}}
SMOKE_DIR = REPO / "experiments" / "checks" / "runner-smoke"
RESULTS = REPO / "experiments" / "results"
LOCAL = REPO / "experiments" / "local"
POLL_S = 5


class Refused(Exception):
    """A guard failed: exit non-zero, nothing recorded as a run."""


# ---------- pure helpers (unit-tested) ----------

def parse_cpu(q: str) -> int:
    """Kubernetes CPU quantity -> millicores."""
    q = str(q)
    return int(q[:-1]) if q.endswith("m") else round(float(q) * 1000)


_MEM = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "k": 10**3, "M": 10**6, "G": 10**9}


def parse_mem(q: str) -> int:
    """Kubernetes memory quantity -> bytes."""
    q = str(q)
    for suf in ("Ki", "Mi", "Gi", "k", "M", "G"):
        if q.endswith(suf):
            return int(float(q[: -len(suf)]) * _MEM[suf])
    return int(q)


def a4_mismatches(resources: dict | None) -> list[str]:
    """Differences between a container's resources and PLAN.md A4 (empty = matches)."""
    res = resources or {}
    out = []
    for kind in ("requests", "limits"):
        got = res.get(kind) or {}
        for r, parse in (("cpu", parse_cpu), ("memory", parse_mem)):
            want = A4[kind][r]
            have = got.get(r)
            if have is None or parse(have) != parse(want):
                out.append(f"{kind}.{r} = {have!r}, want {want}")
        extra = set(got) - {"cpu", "memory"}
        if extra:
            out.append(f"{kind} has extra resources {sorted(extra)}")
    return out


def check_order(schedule: list[str], existing: list[int], cond: str, run_index: int) -> None:
    """Refuse unless run_index is the next run and the schedule says this condition."""
    want = list(range(1, len(existing) + 1))
    if sorted(existing) != want:
        raise Refused(f"existing run indices {sorted(existing)} are not 1..{len(existing)}")
    nxt = len(existing) + 1
    if run_index != nxt:
        raise Refused(f"run index {run_index} is out of order: the next run is {nxt}")
    if run_index > len(schedule):
        raise Refused(f"schedule has {len(schedule)} runs; append run {run_index} and commit it first")
    if schedule[run_index - 1] != cond:
        raise Refused(f"schedule line {run_index} is {schedule[run_index - 1]!r}, not {cond!r}")


def job_manifest(name: str, k6_args: list[str], suspend: bool = True) -> dict:
    labels = {"app": "k6", "k6-run": name}
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": f"k6-{name}", "namespace": NS, "labels": labels},
        "spec": {
            "suspend": suspend, "backoffLimit": 0,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never", "automountServiceAccountToken": False,
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 12345,
                                        "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{
                        "name": "k6", "image": K6_IMAGE, "imagePullPolicy": "IfNotPresent",
                        "args": k6_args,
                        "resources": json.loads(json.dumps(A4)),
                        "securityContext": {"allowPrivilegeEscalation": False,
                                            "capabilities": {"drop": ["ALL"]}},
                        "volumeMounts": [{"name": "scripts", "mountPath": "/scripts"},
                                         {"name": "out", "mountPath": "/out"}],
                    }],
                    "volumes": [{"name": "scripts", "configMap": {"name": "k6-scripts"}},
                                {"name": "out", "hostPath": {"path": "/tmp/k6-out", "type": "Directory"}}],
                },
            },
        },
    }


def rfc3339_to_epoch(s: str) -> float:
    s = s.rstrip("Z")
    base, _, frac = s.partition(".")
    t = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    return t + (float("0." + frac) if frac else 0.0)


def t0_from_jsonl(path: Path, first_n: int = 500) -> float | None:
    """k6 test start (VM clock): the earliest request start (sample time - duration) among
    the first `first_n` http_req_duration points. vus/vus_max points are emitted during VU
    initialisation, before the test starts, so they are not used."""
    best = None
    seen = 0
    with gzip.open(path, "rt") as f:
        for line in f:
            if '"http_req_duration"' not in line or '"Point"' not in line:
                continue
            d = json.loads(line)
            start = rfc3339_to_epoch(d["data"]["time"]) - d["data"]["value"] / 1000.0
            best = start if best is None else min(best, start)
            seen += 1
            if seen >= first_n:
                break
    return best


# ---------- shell helpers ----------

def sh(*cmd: str, check: bool = True, timeout: float = 60, input: str | None = None) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input, cwd=REPO)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({r.returncode}): {r.stderr.strip()}")
    return r.stdout


def kjson(*args: str) -> dict:
    return json.loads(sh("kubectl", *args, "-o", "json"))


def log(msg: str) -> None:
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def clock_offset() -> dict:
    """VM - host clock (s), best of 3 by round trip."""
    best = None
    for _ in range(3):
        h1 = time.time()
        vm = float(sh("docker", "exec", NODE, "date", "+%s.%N").strip())
        h2 = time.time()
        cand = {"offset_s": vm - (h1 + h2) / 2, "rtt_s": h2 - h1}
        if best is None or cand["rtt_s"] < best["rtt_s"]:
            best = cand
    return best


# ---------- guards ----------

def git_dirty(excludes: list[str]) -> list[str]:
    spec = ["--", "."] + [f":(exclude){e}" for e in excludes]
    out = sh("git", "status", "--porcelain", "--untracked-files=normal", *spec)
    return [line for line in out.splitlines() if line.strip()]


def committed_unchanged(path: Path) -> bool:
    rel = str(path.relative_to(REPO))
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=REPO,
                             capture_output=True).returncode == 0
    same = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", rel], cwd=REPO).returncode == 0
    return tracked and same


def grafana_state() -> dict:
    d = kjson("-n", MON, "get", "deploy", GRAFANA_DEPLOY)
    pods = kjson("-n", MON, "get", "pods", "-l", "app.kubernetes.io/name=grafana")["items"]
    return {"spec_replicas": d["spec"].get("replicas"), "status_replicas": d["status"].get("replicas", 0),
            "pods": [p["metadata"]["name"] for p in pods]}


def guard_grafana() -> dict:
    g = grafana_state()
    if g["spec_replicas"] != 0 or g["status_replicas"] or g["pods"]:
        raise Refused(f"Grafana must be at 0 replicas (A1): {g}. "
                      f"Run: kubectl -n {MON} scale deploy {GRAFANA_DEPLOY} --replicas=0")
    return g


def guard_no_k6_running() -> None:
    pods = kjson("-n", NS, "get", "pods", "-l", "app=k6")["items"]
    live = [p["metadata"]["name"] for p in pods if p["status"].get("phase") in ("Pending", "Running")]
    if live:
        raise Refused(f"another k6 pod is running: {live}")


# ---------- background recorders ----------

class PodsWatch(threading.Thread):
    """kubectl get pods -w (watch events), one compact JSON line per event, host-timestamped."""

    def __init__(self, out: Path):
        super().__init__(daemon=True)
        self.f = open(out, "w")
        self.stop_ev = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.max_restarts: dict[str, int] = {}

    def run(self) -> None:
        dec = json.JSONDecoder()
        while not self.stop_ev.is_set():
            self.proc = subprocess.Popen(
                ["kubectl", "-n", NS, "get", "pods", "-l", APP_SEL, "-w", "--output-watch-events", "-o", "json"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=REPO)
            buf = ""
            while True:
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                t_host = time.time()
                buf += chunk.decode()
                while True:
                    s = buf.lstrip()
                    if not s:
                        buf = ""
                        break
                    try:
                        ev, end = dec.raw_decode(s)
                    except json.JSONDecodeError:
                        buf = s
                        break
                    buf = s[end:]
                    self._write(t_host, ev)
            self.proc.wait()
            if not self.stop_ev.is_set():
                self.f.write(json.dumps({"t_host": time.time(), "type": "WATCH_RESTART"}) + "\n")
                self.f.flush()

    def _write(self, t_host: float, ev: dict) -> None:
        o = ev.get("object", {})
        st = o.get("status", {})
        ready = next((c for c in st.get("conditions", []) if c.get("type") == "Ready"), {})
        cs = st.get("containerStatuses") or [{}]
        name = o.get("metadata", {}).get("name", "")
        restarts = int(cs[0].get("restartCount", 0))
        self.max_restarts[name] = max(self.max_restarts.get(name, 0), restarts)
        rec = {"t_host": t_host, "type": ev.get("type"), "pod": name, "phase": st.get("phase"),
               "ready": ready.get("status") == "True", "ready_ltt": ready.get("lastTransitionTime"),
               "restarts": restarts, "deleting": bool(o.get("metadata", {}).get("deletionTimestamp"))}
        self.f.write(json.dumps(rec, sort_keys=True) + "\n")
        self.f.flush()

    def stop(self) -> None:
        self.stop_ev.set()
        if self.proc:
            self.proc.terminate()
        self.join(timeout=10)
        self.f.close()


class Poller(threading.Thread):
    """Calls fn() every POLL_S seconds and writes its dict as a JSON line."""

    def __init__(self, out: Path, fn):
        super().__init__(daemon=True)
        self.f = open(out, "w")
        self.fn = fn
        self.stop_ev = threading.Event()

    def run(self) -> None:
        nxt = time.monotonic()
        while not self.stop_ev.is_set():
            rec = {"t_host": time.time()}
            try:
                rec.update(self.fn())
            except Exception as exc:  # recorded, never fatal: a missed poll is visible in the log
                rec["error"] = f"{type(exc).__name__}: {exc}"[:200]
            self.f.write(json.dumps(rec, sort_keys=True) + "\n")
            self.f.flush()
            nxt += POLL_S
            self.stop_ev.wait(max(0.0, nxt - time.monotonic()))

    def stop(self) -> None:
        self.stop_ev.set()
        self.join(timeout=15)
        self.f.close()


def hpa_status() -> dict:
    h = kjson("-n", NS, "get", "hpa", "shop")
    st = h.get("status", {})
    util = None
    for m in st.get("currentMetrics") or []:
        util = m.get("resource", {}).get("current", {}).get("averageUtilization")
    return {"current": st.get("currentReplicas"), "desired": st.get("desiredReplicas"),
            "cpu_util_pct": util, "last_scale_time": st.get("lastScaleTime"),
            "conditions": [[c["type"], c["status"], c.get("reason")] for c in st.get("conditions", [])]}


def k6_cgroup(uid: str):
    script = (f"d=$(ls -d /sys/fs/cgroup/kubepods/*/pod{uid} /sys/fs/cgroup/kubepods/pod{uid} 2>/dev/null | head -1); "
              "date +%s.%N; grep -E '^(usage_usec|nr_periods|nr_throttled|throttled_usec)' $d/cpu.stat; "
              "echo memory_current $(cat $d/memory.current); echo memory_peak $(cat $d/memory.peak)")

    def read() -> dict:
        lines = sh("docker", "exec", NODE, "sh", "-c", script, timeout=10).splitlines()
        d = {"t_vm": float(lines[0])}
        for line in lines[1:]:
            k, v = line.split()
            d[k] = int(v)
        return d
    return read


def shop_restarts() -> dict[str, int]:
    pods = kjson("-n", NS, "get", "pods", "-l", APP_SEL)["items"]
    return {p["metadata"]["name"]: sum(c.get("restartCount", 0) for c in p["status"].get("containerStatuses") or [])
            for p in pods}


# ---------- Prometheus exports ----------

def prom_get(path: str, params: dict) -> dict:
    out = sh("kubectl", "get", "--raw", f"{PROM}{path}?{urllib.parse.urlencode(params)}", check=False, timeout=60)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"status": "error", "error": out[:500]}


def prom_exports(run_dir: Path, start: float, end: float, m_end: float, measure_s: int) -> None:
    d = run_dir / "prom"
    d.mkdir(exist_ok=True)
    w = f"[{measure_s}s]"
    ck = 'shedguard_request_duration_seconds_bucket{namespace="shop",route="/checkout"}'
    ranges = {
        "replicas_ready": 'kube_deployment_status_replicas_ready{namespace="shop",deployment="shop"}',
        "shed_total": 'sum by (pod, priority) (shedguard_shed_total{namespace="shop"})',
        "requests_total": 'sum by (pod, route, priority, outcome) (shedguard_requests_total{namespace="shop"})',
        "cpu_utilization": 'shedguard_cpu_utilization{namespace="shop"}',
        "checkout_bucket_rate_1m": f"sum by (le) (rate({ck}[1m]))",
        "checkout_p99_1m": f"histogram_quantile(0.99, sum by (le) (rate({ck}[1m])))",
        "restarts": 'kube_pod_container_status_restarts_total{namespace="shop"}',
    }
    instants = {
        "shed_increase": f'sum(increase(shedguard_shed_total{{namespace="shop"}}{w}))',
        "shed_increase_by_priority": f'sum by (priority) (increase(shedguard_shed_total{{namespace="shop"}}{w}))',
        "requests_increase": f'sum by (route, outcome) (increase(shedguard_requests_total{{namespace="shop"}}{w}))',
        "checkout_p99_window": f"histogram_quantile(0.99, sum by (le) (increase({ck}{w})))",
    }
    queries = {}
    for name, q in ranges.items():
        params = {"query": q, "start": f"{start:.3f}", "end": f"{end:.3f}", "step": str(POLL_S)}
        (d / f"{name}.json").write_text(json.dumps(prom_get("/api/v1/query_range", params), sort_keys=True))
        queries[name] = params
    for name, q in instants.items():
        params = {"query": q, "time": f"{m_end:.3f}"}
        (d / f"{name}.json").write_text(json.dumps(prom_get("/api/v1/query", params), sort_keys=True))
        queries[name] = params
    (d / "queries.json").write_text(json.dumps(queries, indent=1, sort_keys=True) + "\n")


# ---------- the run ----------

def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")


def main(argv: list[str]) -> int:
    smoke = argv[:1] == ["--smoke"]
    args = argv[1:] if smoke else argv
    if len(args) != (2 if smoke else 3):
        print(__doc__, file=sys.stderr)
        return 2
    if smoke:
        exp, cfg = "smoke", A.SMOKE
        cond, idx_s = args
    else:
        exp, cond, idx_s = args
        cfg = A.EXPERIMENTS.get(exp)
    try:
        return run(exp, cond, int(idx_s), cfg, smoke)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


def run(exp: str, cond: str, run_index: int, cfg: dict | None, smoke: bool) -> int:
    # ----- 1. guards -----
    if cfg is None:
        raise Refused(f"unknown experiment {exp!r}; one of {sorted(A.EXPERIMENTS)}")
    if cond not in cfg["conditions"]:
        raise Refused(f"condition {cond!r} is not part of {exp} ({cfg['conditions']})")
    level, measure_s = cfg["level"], cfg["measure_s"]
    tag = f"{exp}-{run_index:02d}-{cond}"
    if smoke:
        out_root = SMOKE_DIR
        excludes = [str(SMOKE_DIR.relative_to(REPO))]
    else:
        out_root = RESULTS / exp / "raw"
        excludes = [f"experiments/results/{exp}/raw", f"experiments/results/{exp}/SUMMARY.md"]
        sched = RESULTS / exp / "schedule.txt"
        if not sched.is_file() or not committed_unchanged(sched):
            raise Refused(f"{sched.relative_to(REPO)} must exist and be committed unchanged before any run")
        existing = [int(m.group(1)) for p in out_root.glob("run-*")
                    if (m := A.RUN_DIR_RE.match(p.name))] if out_root.is_dir() else []
        check_order(A.read_schedule(sched), existing, cond, run_index)
    run_dir = out_root / f"run-{run_index:02d}-{cond}"
    if run_dir.exists():
        raise Refused(f"{run_dir.relative_to(REPO)} already exists (runs are never overwritten)")
    dirty = git_dirty(excludes)
    if dirty and not smoke:
        raise Refused("git tree is not clean:\n  " + "\n  ".join(dirty))
    values = REPO / "charts" / "shop" / f"values-{cond}.yaml"
    if not committed_unchanged(values):
        raise Refused(f"{values.relative_to(REPO)} must be committed unchanged")
    values_sha = sha256(values)
    mix = REPO / "k6" / "mix.js"
    mix_committed = committed_unchanged(mix)
    if not mix_committed and not smoke:
        raise Refused("k6/mix.js must be committed unchanged")
    mix_sha = sha256(mix)  # smoke may run an uncommitted mix.js (like the dirty tree); its hash is recorded
    guard_grafana()
    guard_no_k6_running()
    k6_args = ["run", "-q", "--out", f"json=/out/k6-{tag}.json.gz",
               "-e", f"LEVEL={level}", "-e", f"MEASURE_DURATION={measure_s}s", "/scripts/mix.js"]
    manifest = job_manifest(tag, k6_args)
    rendered = manifest["spec"]["template"]["spec"]["containers"][0]["resources"]
    if (bad := a4_mismatches(rendered)):
        raise Refused(f"rendered k6 Job differs from A4: {bad}")
    log(f"guards passed: {tag} (level {level}, measure {measure_s}s){' [smoke, git dirty allowed]' if smoke else ''}")

    # ----- 2. reset (staging dir: nothing is a run until the live Job passes A4) -----
    staging = LOCAL / "staging" / tag
    if staging.exists():
        shutil.rmtree(staging)  # local scratch from an earlier refused attempt, never a run
    staging.mkdir(parents=True)
    log(f"reset {cond}")
    r = subprocess.run(["scripts/reset-condition.sh", cond], cwd=REPO, capture_output=True, text=True)
    (staging / "reset.txt").write_text(r.stdout + r.stderr)
    if r.returncode != 0:
        raise Refused(f"reset failed (log: {(staging / 'reset.txt').relative_to(REPO)})")
    helm_vals = json.loads(sh("helm", "-n", NS, "get", "values", "shop", "-o", "json"))
    if helm_vals != yaml.safe_load(values.read_text()):
        raise Refused(f"helm get values {helm_vals} != {values.name}")
    guard_grafana()
    fp_args = ["scripts/fingerprint.sh", "--values", str(values.relative_to(REPO)), "--run-index", str(run_index)]
    for e in excludes:
        fp_args += ["--exclude-path", e]
    (staging / "fingerprint.txt").write_text(sh(*fp_args, timeout=120))
    (staging / "hostmem.txt").write_text(sh("scripts/hostmem.sh", "before"))
    restarts_before = shop_restarts()
    off_start = clock_offset()

    # ----- 3. k6 Job: suspended -> read back -> unsuspend -> pod read back -----
    watch = PodsWatch(staging / "pods-watch.jsonl")
    watch.start()
    hpa = Poller(staging / "hpa.jsonl", hpa_status)
    hpa.start()
    job = f"k6-{tag}"
    cm = sh("kubectl", "-n", NS, "create", "configmap", "k6-scripts", "--from-file=k6/", "--dry-run=client", "-o", "yaml")
    sh("kubectl", "apply", "-f", "-", input=cm)
    sh("docker", "exec", NODE, "sh", "-c", "mkdir -p /tmp/k6-out && chmod 1777 /tmp/k6-out")
    sh("kubectl", "-n", NS, "delete", "job", job, "--ignore-not-found", "--wait=true")
    sh("kubectl", "apply", "-f", "-", input=json.dumps(manifest))

    def abort(reason: str) -> None:
        sh("kubectl", "-n", NS, "delete", "job", job, "--wait=false", check=False)
        watch.stop()
        hpa.stop()
        raise Refused(reason)

    live = kjson("-n", NS, "get", "job", job)
    live_c = live["spec"]["template"]["spec"]["containers"][0]
    if (bad := a4_mismatches(live_c.get("resources"))):
        abort(f"live k6 Job differs from A4: {bad}")
    if live_c["image"] != K6_IMAGE or live_c["args"] != k6_args:
        abort("live k6 Job image/args differ from the rendered Job")
    sh("kubectl", "-n", NS, "patch", "job", job, "--type=merge", "-p", '{"spec":{"suspend":false}}')
    pod = None
    for _ in range(240):  # INC-3: fail fast if the pod isn't Running within 120 s
        items = kjson("-n", NS, "get", "pods", "-l", f"k6-run={tag}")["items"]
        if items and items[0]["status"].get("phase") in ("Running", "Succeeded", "Failed"):
            pod = items[0]
            break
        time.sleep(0.5)
    if pod is None:
        abort("k6 pod not Running within 120 s")
    if (bad := a4_mismatches(pod["spec"]["containers"][0].get("resources"))):
        abort(f"live k6 pod differs from A4: {bad}")
    out_root.mkdir(parents=True, exist_ok=True)
    os.rename(staging, run_dir)  # open log files keep writing (same filesystem)
    meta = {"exp": exp, "condition": cond, "run_index": run_index, "level": level, "measure_s": measure_s,
            "warmup_s": A.WARMUP_S, "cooldown_s": A.COOLDOWN_S, "status": "started", "smoke": smoke,
            "git_dirty_paths": dirty, "values_file": str(values.relative_to(REPO)), "values_sha256": values_sha,
            "mix_js_sha256": mix_sha, "mix_js_committed": mix_committed,
            "k6_job": job, "k6_image": K6_IMAGE, "k6_args": k6_args,
            "a4": {"rendered": rendered, "live_job": live_c.get("resources"),
                   "live_pod": pod["spec"]["containers"][0].get("resources"),
                   "qos_class": pod["status"].get("qosClass")},
            "grafana": grafana_state(), "clock_start": off_start}
    write_json(run_dir / "run.json", meta)
    log(f"run started: {run_dir.relative_to(REPO)}")
    k6_pod = pod["metadata"]["name"]
    cg = Poller(run_dir / "k6-cgroup.jsonl", k6_cgroup(pod["metadata"]["uid"]))
    cg.start()

    # ----- 4. wait for k6, then the cool-down -----
    deadline = time.monotonic() + A.WARMUP_S + measure_s + 30 + 180
    status = "timeout"
    while time.monotonic() < deadline:
        conds = kjson("-n", NS, "get", "job", job)["status"].get("conditions") or []
        done = [c["type"] for c in conds if c["status"] == "True" and c["type"] in ("Complete", "Failed")]
        if done:
            status = done[0]
            break
        time.sleep(2)
    log(f"k6 job: {status}; cool-down {A.COOLDOWN_S} s")
    cg.stop()
    kp = kjson("-n", NS, "get", "pod", k6_pod)
    term = (kp["status"].get("containerStatuses") or [{}])[0].get("state", {}).get("terminated", {})
    logs = sh("kubectl", "-n", NS, "logs", k6_pod, check=False)
    if "===K6_SUMMARY_BEGIN===" in logs:
        before, rest = logs.split("===K6_SUMMARY_BEGIN===", 1)
        body, after = rest.split("===K6_SUMMARY_END===", 1)
        (run_dir / "k6-summary.json").write_text(body.strip() + "\n")
        (run_dir / "k6.log").write_text(before + "[summary: k6-summary.json]\n" + after)
    else:
        (run_dir / "k6.log").write_text(logs)
    time.sleep(A.COOLDOWN_S + 10)  # cool-down, plus one more scrape for the last sample
    t_end_host = time.time()
    watch.stop()
    hpa.stop()
    off_end = clock_offset()

    # ----- 5. collect -----
    (run_dir / "hostmem.txt").write_text((run_dir / "hostmem.txt").read_text() + sh("scripts/hostmem.sh", "after"))
    after = shop_restarts()
    pods_all = set(after) | set(watch.max_restarts) | set(restarts_before)
    per_pod = {p: max(after.get(p, 0), watch.max_restarts.get(p, 0)) for p in sorted(pods_all)}
    write_json(run_dir / "restarts.json", {"before": restarts_before, "after": after,
                                           "watch_max": dict(sorted(watch.max_restarts.items())),
                                           "total": sum(per_pod.values()) - sum(restarts_before.values())})
    local = LOCAL / exp
    local.mkdir(parents=True, exist_ok=True)
    jl = local / f"{run_dir.name}.k6.json.gz"
    t0 = t0_src = None
    if subprocess.run(["docker", "cp", f"{NODE}:/tmp/k6-out/{job}.json.gz", str(jl)], capture_output=True).returncode == 0:
        sh("docker", "exec", NODE, "rm", "-f", f"/tmp/k6-out/{job}.json.gz")
        write_json(run_dir / "k6-jsonl.json", {"file": str(jl.relative_to(REPO)), "sha256": sha256(jl),
                                               "bytes": jl.stat().st_size})
        t0, t0_src = t0_from_jsonl(jl), "k6 JSON-lines: earliest request start"
    t0_alt = None
    if term.get("finishedAt") and (run_dir / "k6-summary.json").is_file():
        dur_ms = json.loads((run_dir / "k6-summary.json").read_text())["state"]["testRunDurationMs"]
        t0_alt = rfc3339_to_epoch(term["finishedAt"]) - dur_ms / 1000.0
    if t0 is None:
        t0, t0_src = t0_alt, "k6 container finishedAt - testRunDurationMs (1 s resolution)"
    offset = (off_start["offset_s"] + off_end["offset_s"]) / 2
    meta.update({"status": "complete" if status == "Complete" else f"k6 {status}",
                 "k6_exit_code": term.get("exitCode"), "k6_terminated": term,
                 "k6_image_id": (kp["status"].get("containerStatuses") or [{}])[0].get("imageID"),
                 "t0_vm": t0, "t0_source": t0_src, "t0_alt_vm": t0_alt,
                 "t0_check_s": None if t0 is None or t0_alt is None else t0 - t0_alt,
                 "clock_end": off_end, "clock_offset_vm_minus_host_s": offset,
                 "t_end_vm": t_end_host + offset, "grafana_end": grafana_state()})
    if t0 is not None:
        m_end = t0 + A.WARMUP_S + measure_s
        prom_exports(run_dir, t0 - 30, t_end_host + offset - 10, m_end, measure_s)
    write_json(run_dir / "run.json", meta)
    sh("kubectl", "-n", NS, "delete", "job", job, "--wait=false", check=False)
    v = A.validity_record(A.read_run(run_dir))
    write_json(run_dir / "validity.json", v)
    log(f"validity: {v['verdict']} {v['reasons'] or ''} {v['warnings'] or ''}")
    log(f"done: {run_dir.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
