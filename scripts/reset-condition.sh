#!/usr/bin/env bash
# Reset the shop to a clean start for one condition (PLAN.md "Run shape": Reset).
# Usage: scripts/reset-condition.sh <off|on|on-low|check:NAME> [--no-hpa]
#   off|on|on-low  PLAN conditions: charts/shop/values-<cond>.yaml
#   check:NAME     check-only values: charts/shop/check-values/NAME.yaml (never a PLAN condition)
#   --no-hpa       hpa.enabled=false (checks pin 1 replica; experiments always keep the HPA)
# Steps: helm uninstall (wait until no shop pod is left) -> helm install -> exactly 1 replica
# Ready -> pod idle (10 consecutive 1 s windows each < 25m, read on the node) -> shed_total = 0.
# Prints "key: value" timings (VM clock, epoch s) to stdout; exits non-zero if any step fails.
set -euo pipefail
cd "$(dirname "$0")/.."
NS=shop
SEL=app.kubernetes.io/name=shop
NODE=k3d-shedguard-server-0
cond="${1:?usage: reset-condition.sh <off|on|on-low|check:NAME> [--no-hpa]}"
hpa_args=()
[ "${2:-}" = "--no-hpa" ] && hpa_args=(--set hpa.enabled=false)
case "$cond" in
  check:*) values="charts/shop/check-values/${cond#check:}.yaml" ;;
  *) values="charts/shop/values-${cond}.yaml" ;;
esac
[ -f "$values" ] || { echo "no values file: $values" >&2; exit 1; }
vm_now() { docker exec "$NODE" date +%s.%N; }

echo "condition: $cond"
echo "values_file: $values sha256:$(shasum -a 256 "$values" | awk '{print $1}')"
echo "hpa: $([ ${#hpa_args[@]} -eq 0 ] && echo enabled || echo disabled)"
echo "t_start: $(vm_now)"
if helm -n "$NS" status shop >/dev/null 2>&1; then
  helm -n "$NS" uninstall shop --wait --timeout 3m >/dev/null
fi
kubectl -n "$NS" wait --for=delete pod -l "$SEL" --timeout=180s >/dev/null 2>&1 || true
if [ -n "$(kubectl -n "$NS" get pods -l "$SEL" -o name)" ]; then
  echo "FAIL: shop pods still present after uninstall" >&2; exit 1
fi
echo "t_uninstalled: $(vm_now)"

helm upgrade --install shop charts/shop -n "$NS" --create-namespace -f "$values" ${hpa_args[@]+"${hpa_args[@]}"} \
  --wait --timeout 3m >/dev/null
echo "t_installed: $(vm_now)"
kubectl -n "$NS" wait --for=condition=Ready pod -l "$SEL" --timeout=180s >/dev/null
n=$(kubectl -n "$NS" get pods -l "$SEL" --field-selector=status.phase=Running -o name | wc -l | tr -d ' ')
[ "$n" = "1" ] || { echo "FAIL: $n running shop pods, want 1" >&2; exit 1; }
pod=$(kubectl -n "$NS" get pods -l "$SEL" -o jsonpath='{.items[0].metadata.name}')
uid=$(kubectl -n "$NS" get pod "$pod" -o jsonpath='{.metadata.uid}')
echo "pod: $pod"
echo "t_ready: $(vm_now)"

# Idle: 10 consecutive 1 s windows, each under 25 ms of CPU (25m), within 180 s.
idle_log=$(docker exec "$NODE" sh -c "
  f=/sys/fs/cgroup/kubepods/pod$uid/cpu.stat
  prev=\$(grep usage_usec \$f | awk '{print \$2}'); ok=0; i=0
  while [ \$i -lt 180 ]; do
    sleep 1; cur=\$(grep usage_usec \$f | awk '{print \$2}'); d=\$((cur - prev)); prev=\$cur; i=\$((i+1))
    echo \"\$(date +%s.%N) delta_usec \$d\"
    if [ \$d -lt 25000 ]; then ok=\$((ok+1)); else ok=0; fi
    [ \$ok -ge 10 ] && { echo IDLE; exit 0; }
  done
  echo NOT_IDLE; exit 1
") || { echo "$idle_log" | sed 's/^/idle_sample: /'; echo "FAIL: pod not idle within 180 s" >&2; exit 1; }
echo "$idle_log" | grep -v IDLE | sed 's/^/idle_sample: /'
echo "t_idle: $(vm_now)"

shed=$(kubectl get --raw "/api/v1/namespaces/$NS/pods/$pod:8000/proxy/metrics" \
  | awk '/^shedguard_shed_total\{/ {s += $2} END {print s + 0}')
echo "shed_total: $shed"
[ "$shed" = "0" ] || { echo "FAIL: shed_total = $shed after reset" >&2; exit 1; }
echo "t_done: $(vm_now)"
echo "reset: OK"
