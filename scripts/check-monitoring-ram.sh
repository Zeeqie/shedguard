#!/usr/bin/env bash
# Monitoring stack RAM (PLAN.md "Known unknowns"): kubectl top pods -n monitoring, 3 samples 30 s apart.
# Usage: scripts/check-monitoring-ram.sh <out_dir>
# Settled = every monitoring pod Ready, then 120 s with no new container restarts
# (metrics-server resolution is 15 s, so the first sample is several windows after startup).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?usage: check-monitoring-ram.sh <out_dir>}"
mkdir -p "$OUT"
restarts() { kubectl -n monitoring get pods -o json | jq '[.items[].status.containerStatuses[].restartCount] | add'; }

kubectl -n monitoring wait --for=condition=Ready pod --all --timeout=300s >/dev/null
r0=$(restarts)
sleep 120
r1=$(restarts)
{
  echo "settle: all monitoring pods Ready, then 120 s; container restarts before=$r0 after=$r1"
  [ "$r0" = "$r1" ] && echo "settled: yes" || echo "settled: NO (restarts during settle window)"
} > "$OUT/settle.txt"

scripts/fingerprint.sh > "$OUT/fingerprint.txt"
kubectl get pods -A -o wide > "$OUT/pods-all.txt"
for i in 1 2 3; do
  { echo "## sample $i $(date -u +%Y-%m-%dT%H:%M:%SZ)"; kubectl top pods -n monitoring; } > "$OUT/top-$i.txt"
  { echo "## sample $i $(date -u +%Y-%m-%dT%H:%M:%SZ)"; kubectl top pods -n monitoring --containers; } > "$OUT/top-containers-$i.txt"
  [ "$i" -lt 3 ] && sleep 30
done
{ echo "## after $(date -u +%Y-%m-%dT%H:%M:%SZ)"; kubectl top nodes; } > "$OUT/top-node-after.txt"
{ echo "## after $(date -u +%Y-%m-%dT%H:%M:%SZ)"; sysctl vm.swapusage; memory_pressure -Q | tail -1; } > "$OUT/host-memory-after.txt"
cat "$OUT/settle.txt" "$OUT"/top-[123].txt
