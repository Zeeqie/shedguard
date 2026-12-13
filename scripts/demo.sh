#!/usr/bin/env bash
# DEMO, not an experiment: a short 6x run on the local cluster for docs/demo.gif.
# Usage: scripts/demo.sh on|off
# Resets the condition, runs k6/mix.js at LEVEL=6 for 60 s with no warm-up (in-cluster Job),
# and every 5 s prints: Ready replicas, 10 /checkout probes sent from the host through one
# port-forward (so they reach one pod; started 0.3 s apart), and the shed count per priority
# from Prometheus.
# Nothing is written to experiments/; no number from this script is reported anywhere.
set -euo pipefail
cd "$(dirname "$0")/.."
cond="${1:?usage: scripts/demo.sh on|off}"
case "$cond" in on|off) ;; *) echo "usage: scripts/demo.sh on|off" >&2; exit 2 ;; esac
NS=shop
APP_PORT=18080
PROM_PORT=19090
DURATION_S=60
tmp="$(mktemp -d)"
pids=()
cleanup() {
  for p in "${pids[@]:-}"; do
    [ -n "$p" ] || continue
    kill "$p" 2>/dev/null || true
    wait "$p" 2>/dev/null || true
  done
  rm -rf "$tmp"
}
trap cleanup EXIT

label="$(echo "$cond" | tr '[:lower:]' '[:upper:]')"
echo "DEMO (not an experiment): shedding $label, 6x load (90 req/s) for ${DURATION_S} s"
printf 'resetting to a fresh single pod... '
scripts/reset-condition.sh "$cond" >"$tmp/reset.log" 2>&1
echo "ready"

kubectl -n "$NS" port-forward svc/shop "$APP_PORT:80" >/dev/null 2>&1 & pids+=($!)
kubectl -n monitoring port-forward svc/kps-kube-prometheus-stack-prometheus "$PROM_PORT:9090" >/dev/null 2>&1 & pids+=($!)
scripts/k6-job.sh "demo-$cond" k6/mix.js "$tmp/k6" LEVEL=6 WARMUP=0 "MEASURE_DURATION=${DURATION_S}s" \
  >"$tmp/k6-job.log" 2>&1 & k6_pid=$!
for _ in $(seq 1 120); do
  phase="$(kubectl -n "$NS" get pods -l "k6-run=demo-$cond" -o jsonpath='{.items[0].status.phase}' 2>/dev/null || true)"
  [ "$phase" = Running ] && break
  sleep 0.5
done

shed() {
  curl -s --max-time 2 "http://127.0.0.1:$PROM_PORT/api/v1/query" \
    --data-urlencode 'query=sum by (priority) (shedguard_shed_total{namespace="shop"})' |
    python3 -c '
import json, sys
try:
    r = {s["metric"]["priority"]: int(float(s["value"][1])) for s in json.load(sys.stdin)["data"]["result"]}
except Exception:
    r = {}
print("  ".join(f"{p} {r.get(p, 0):>5}" for p in ("bulk", "best_effort", "degraded", "critical")))'
}

printf '\n%-5s %-6s %-30s %s\n' "t" "Ready" "/checkout x10 from host" "shed so far (bulk, best_effort, degraded, critical)"
start=$(date +%s)
while :; do
  t=$(( $(date +%s) - start ))
  [ "$t" -gt "$DURATION_S" ] && break
  ready="$(kubectl -n "$NS" get deploy shop -o jsonpath='{.status.readyReplicas}' 2>/dev/null || echo 0)"
  for i in $(seq 0 9); do
    sleep 0.3
    curl -s -o /dev/null -w '%{http_code}\n' --max-time 3 "http://127.0.0.1:$APP_PORT/checkout" \
      >"$tmp/probe-$i" 2>/dev/null &
  done
  wait_probes=$(jobs -pr | grep -v -x -F -f <(printf '%s\n' "${pids[@]}" "$k6_pid") || true)
  for p in $wait_probes; do wait "$p" 2>/dev/null || true; done
  codes="$(cat "$tmp"/probe-* 2>/dev/null || true)"
  rm -f "$tmp"/probe-*
  ok=$(grep -c '^200$' <<<"$codes" || true)
  shed503=$(grep -c '^503$' <<<"$codes" || true)
  slow=$(grep -c '^000$' <<<"$codes" || true)
  printf '%-5s %-6s %-30s %s\n' "${t}s" "${ready:-0}" "200:$ok  503:$shed503  timeout:$slow" "$(shed)"
  sleep 5
done
wait "$k6_pid" || true
echo "load stopped. DEMO only: see experiments/results/ for the measured runs."
