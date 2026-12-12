#!/usr/bin/env bash
# Check 3: CPU cost of a shed request (PLAN.md "Known unknowns").
# Usage: scripts/check-shed-cost.sh <out_dir>
# 1 replica, HPA off, check-only values "shedall" (every priority shed at any u).
# Load: /analytics only (k6/fixed.js; never /checkout) at 20, 45, 90 req/s, 3 x 70 s each.
# Baseline: 3 x 60 s idle. CPU from the pod cgroup on the node, counters every 1 s (same
# sampling in baseline and load, so the sampler's own cost cancels).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?out_dir}"; mkdir -p "$OUT"
. .venv/bin/activate

scripts/reset-condition.sh check:shedall --no-hpa > "$OUT/reset.txt"
pod=$(kubectl -n shop get pods -l app.kubernetes.io/name=shop -o jsonpath='{.items[0].metadata.name}')
scripts/fingerprint.sh --values charts/shop/check-values/shedall.yaml > "$OUT/fingerprint.txt"
scripts/hostmem.sh before > "$OUT/host-memory.txt"

for i in 1 2 3; do
  python scripts/sample_pod.py "$pod" "$OUT/idle-$i.jsonl" 60 1 1
  echo "idle $i done"
done
for rate in 20 45 90; do
  for i in 1 2 3; do
    d="$OUT/rate-$rate/rep-$i"; mkdir -p "$d"
    python scripts/sample_pod.py "$pod" "$d/pod.jsonl" 100 1 1 &
    sp=$!
    scripts/k6-job.sh "shedcost-$rate-$i" k6/fixed.js "$d" PATH_TO=/analytics "RATE=$rate" DURATION=70s > "$d/job.txt" 2>&1
    wait "$sp"
    echo "rate $rate rep $i done"
  done
done
scripts/hostmem.sh after >> "$OUT/host-memory.txt"
