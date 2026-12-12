"""Sample one shop pod every ~1 s: cgroup CPU (read on the k3d node) + request counters.

Usage: python scripts/sample_pod.py <pod_name> <out.jsonl> <duration_s> [interval_s=1] [req_every=1]
  req_every=N reads the request counters only every Nth tick (N=5 at 1 s = the Prometheus
  scrape interval), so checks that measure CPU itself don't add extra /metrics reads.

Each line: {"t": VM clock (epoch s), "usage_usec", "nr_periods", "nr_throttled",
"throttled_usec", "req": {outcome: count}, "t_req": host clock when the counters were read}.

CPU is read with `docker exec <node> cat .../pod<uid>/cpu.stat`, outside the pod, so the
sampler adds no CPU to the pod (INC-2). Counters come from the pod's /metrics through the
API server proxy (no exec, no port-forward). The /metrics read costs the pod a little CPU;
it happens at the same rate in every check, including the idle baselines.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time

NODE = "k3d-shedguard-server-0"
NS = "shop"
REQ_RE = re.compile(r'^shedguard_requests_total\{([^}]*)\} (\S+)$', re.M)


def run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=10).stdout


def pod_uid(pod: str) -> str:
    return run("kubectl", "-n", NS, "get", "pod", pod, "-o", "jsonpath={.metadata.uid}").strip()


def cgroup_read(uid: str) -> dict:
    out = run("docker", "exec", NODE, "sh", "-c",
              f"date +%s.%N; cat /sys/fs/cgroup/kubepods/pod{uid}/cpu.stat")
    lines = out.splitlines()
    d: dict = {"t": float(lines[0])}
    for line in lines[1:]:
        k, v = line.split()
        if k in ("usage_usec", "nr_periods", "nr_throttled", "throttled_usec"):
            d[k] = int(v)
    return d


def counters(pod: str) -> dict:
    text = run("kubectl", "get", "--raw", f"/api/v1/namespaces/{NS}/pods/{pod}:8000/proxy/metrics")
    by_outcome: dict[str, float] = {}
    for labels, value in REQ_RE.findall(text):
        outcome = re.search(r'outcome="([^"]+)"', labels).group(1)
        by_outcome[outcome] = by_outcome.get(outcome, 0.0) + float(value)
    return by_outcome


def main(pod: str, out_path: str, duration_s: float, interval_s: float = 1.0,
         req_every: int = 1) -> None:
    uid = pod_uid(pod)
    end = time.monotonic() + duration_s
    nxt = time.monotonic()
    tick = 0
    with open(out_path, "w") as f:
        while time.monotonic() < end:
            rec = cgroup_read(uid)
            if tick % req_every == 0:
                try:
                    rec["req"] = counters(pod)
                except (subprocess.SubprocessError, AttributeError) as exc:
                    rec["req"] = None
                    rec["req_error"] = type(exc).__name__
                rec["t_req"] = time.time()
            tick += 1
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            nxt += interval_s
            time.sleep(max(0.0, nxt - time.monotonic()))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], float(sys.argv[3]),
         float(sys.argv[4]) if len(sys.argv) > 4 else 1.0,
         int(sys.argv[5]) if len(sys.argv) > 5 else 1)
