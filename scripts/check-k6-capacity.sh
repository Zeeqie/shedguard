#!/usr/bin/env bash
# Check 6: can the in-cluster k6 Job (500m CPU) drive 6x with the full VU allocation?
# Usage: scripts/check-k6-capacity.sh <out_dir>
# k6/mix.js, LEVEL=6, full PLAN run shape (60 s warm-up + 300 s measure), every scenario sent
# to /livez (PATH_OVERRIDE; tags become "<route>@/livez"). /livez bypasses the shedder and
# does no work, so this produces no app result. JSON-lines output on, as the experiments
# will run it. Memory limit for this check: 1536Mi (generous; the check sets the real one).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?out_dir}"; mkdir -p "$OUT"
. .venv/bin/activate

scripts/reset-condition.sh off --no-hpa > "$OUT/reset.txt"
pod=$(kubectl -n shop get pods -l app.kubernetes.io/name=shop -o jsonpath='{.items[0].metadata.name}')
scripts/fingerprint.sh --values charts/shop/values-off.yaml > "$OUT/fingerprint.txt"
scripts/hostmem.sh before > "$OUT/host-memory.txt"
python scripts/sample_pod.py "$pod" "$OUT/app-pod.jsonl" 400 1 5 &
sp=$!
K6_JSON_OUT=1 K6_MEMORY_LIMIT=1536Mi K6_TIMEOUT_S=600 \
  scripts/k6-job.sh capacity-6x k6/mix.js "$OUT" LEVEL=6 PATH_OVERRIDE=/livez > "$OUT/job.txt" 2>&1
kill "$sp" 2>/dev/null || true
ls -l "$OUT/k6.json.gz" | awk '{print "k6_json_gz_bytes:", $5}' > "$OUT/k6-json-size.txt"
gzip -dc "$OUT/k6.json.gz" | wc -c | awk '{print "k6_json_uncompressed_bytes:", $1}' >> "$OUT/k6-json-size.txt"
scripts/hostmem.sh after >> "$OUT/host-memory.txt"
