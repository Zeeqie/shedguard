#!/usr/bin/env bash
# Check 5: why the spike saw cgroup 204m vs kubectl top 251m (D5 anomaly, 30 req/s in-cluster).
# Usage: scripts/check-cpu-tools.sh <out_dir>
# SHEDDING_ENABLED=0, HPA off, 1 replica. /search only (k6/fixed.js; never /checkout),
# 130 s at 15 req/s (below saturation) and at 30 req/s (the spike's anomalous level).
# Records, side by side:
#   pod.jsonl          pod cgroup cpu.stat every 1 s, read on the node
#   metrics-api.jsonl  metrics.k8s.io for the pod every 15 s (what kubectl top shows:
#                      timestamp, window, per-container usage), host clock added
#   top.txt            kubectl top pod --containers every 15 s
#   spike-style.json   cgroup read just before the Job is created and just after it ends
#                      (the spike's before/after method)
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?out_dir}"; mkdir -p "$OUT"
NODE=k3d-shedguard-server-0
. .venv/bin/activate

scripts/reset-condition.sh off --no-hpa > "$OUT/reset.txt"
pod=$(kubectl -n shop get pods -l app.kubernetes.io/name=shop -o jsonpath='{.items[0].metadata.name}')
uid=$(kubectl -n shop get pod "$pod" -o jsonpath='{.metadata.uid}')
scripts/fingerprint.sh --values charts/shop/values-off.yaml > "$OUT/fingerprint.txt"
scripts/hostmem.sh before > "$OUT/host-memory.txt"
cg() { docker exec "$NODE" sh -c "date +%s.%N; grep -E '^(usage_usec|nr_periods|nr_throttled)' /sys/fs/cgroup/kubepods/pod$uid/cpu.stat" | tr '\n' ' '; echo; }

for rate in 15 30; do
  d="$OUT/rate-$rate"; mkdir -p "$d"
  python scripts/sample_pod.py "$pod" "$d/pod.jsonl" 170 1 5 &
  sp=$!
  ( end=$(( $(date +%s) + 170 ))
    while [ "$(date +%s)" -lt "$end" ]; do
      kubectl get --raw "/apis/metrics.k8s.io/v1beta1/namespaces/shop/pods/$pod" \
        | python3 -c 'import json,sys,time; d=json.load(sys.stdin); d["host_t"]=time.time(); print(json.dumps(d, sort_keys=True))' || true
      sleep 15
    done ) > "$d/metrics-api.jsonl" &
  mp=$!
  ( end=$(( $(date +%s) + 170 ))
    while [ "$(date +%s)" -lt "$end" ]; do
      echo "## $(date -u +%Y-%m-%dT%H:%M:%SZ)"; kubectl -n shop top pod "$pod" --containers --no-headers || true
      sleep 15
    done ) > "$d/top.txt" &
  tp=$!
  echo "before $(cg)" > "$d/spike-style.txt"
  scripts/k6-job.sh "cputools-$rate" k6/fixed.js "$d" PATH_TO=/search "RATE=$rate" DURATION=130s > "$d/job.txt" 2>&1
  echo "after $(cg)" >> "$d/spike-style.txt"
  wait "$sp" "$mp" "$tp"
  echo "rate $rate done"
  # Let the queue drain before the next level (30 req/s is past saturation).
  kubectl -n shop wait --for=condition=Ready pod "$pod" --timeout=120s >/dev/null
done
scripts/hostmem.sh after >> "$OUT/host-memory.txt"
