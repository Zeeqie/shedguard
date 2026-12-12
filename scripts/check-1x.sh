#!/usr/bin/env bash
# Check 4: re-measure 1x with the real app (PLAN.md "Known unknowns"; spike Q3 method).
# Usage: scripts/check-1x.sh <out_dir>
# SHEDDING_ENABLED=0 (values-off), HPA off, 1 replica. Full mix (k6/mix.js, TOTAL_RPS) at
# 13, 15, 17 req/s, 70 s each, no warm-up; 3 runs. 1x = req/s where pod cgroup CPU crosses
# 175m (linear interpolation, as spike/scripts/summarise.py rps_at_target).
# Counters every 5 s (the Prometheus scrape interval), cgroup CPU every 1 s.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?out_dir}"; mkdir -p "$OUT"
. .venv/bin/activate

scripts/reset-condition.sh off --no-hpa > "$OUT/reset.txt"
pod=$(kubectl -n shop get pods -l app.kubernetes.io/name=shop -o jsonpath='{.items[0].metadata.name}')
scripts/fingerprint.sh --values charts/shop/values-off.yaml > "$OUT/fingerprint.txt"
scripts/hostmem.sh before > "$OUT/host-memory.txt"

for run in 1 2 3; do
  for rps in 13 15 17; do
    d="$OUT/run-$run/rps-$rps"; mkdir -p "$d"
    python scripts/sample_pod.py "$pod" "$d/pod.jsonl" 100 1 5 &
    sp=$!
    scripts/k6-job.sh "onex-$run-$rps" k6/mix.js "$d" "TOTAL_RPS=$rps" WARMUP=0 MEASURE_DURATION=70s > "$d/job.txt" 2>&1
    wait "$sp"
    echo "run $run rps $rps done"
  done
done
scripts/hostmem.sh after >> "$OUT/host-memory.txt"
