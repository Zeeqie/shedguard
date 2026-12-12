#!/usr/bin/env bash
# Run one k6 script as an in-cluster Job (DECISIONS.md D5) and collect its results.
# Usage: scripts/k6-job.sh <run_name> <script.js> <out_dir> [KEY=VALUE ...]
# Env:   K6_MEMORY_LIMIT (default 1536Mi), K6_JSON_OUT=1 to also write k6 JSON lines (gzip),
#        K6_TIMEOUT_S (default 600) for the whole Job.
# Writes to <out_dir>: k6.log, k6-summary.json, k6-pod.json, k6-cgroup.txt (node-side cpu.stat
# and memory.current of the k6 pod every 5 s), k6-top.txt (kubectl top every 15 s), and
# k6.json.gz if K6_JSON_OUT=1.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:?run_name}"; SCRIPT="${2:?script}"; OUT="${3:?out_dir}"; shift 3
NS=shop
NODE=k3d-shedguard-server-0
# Pinned by digest (spike/fingerprint.txt: image_k6).
K6_IMAGE="grafana/k6:2.3.0@sha256:2dd4756ec6e14e62778916e1eb850108e4b499304c02df56760fa0bdb0fba0b8"
MEM="${K6_MEMORY_LIMIT:-1536Mi}"
TIMEOUT_S="${K6_TIMEOUT_S:-600}"
JOB="k6-${NAME}"
mkdir -p "$OUT"

args=("run" "-q")
[ "${K6_JSON_OUT:-0}" = "1" ] && args+=("--out" "json=/out/${JOB}.json.gz")
for kv in "$@"; do args+=("-e" "$kv"); done
args+=("/scripts/$(basename "$SCRIPT")")
args_yaml=$(printf '"%s", ' "${args[@]}"); args_yaml="[${args_yaml%, }]"

kubectl -n "$NS" create configmap k6-scripts --from-file=k6/ --dry-run=client -o yaml | kubectl apply -f - >/dev/null
docker exec "$NODE" sh -c 'mkdir -p /tmp/k6-out && chmod 1777 /tmp/k6-out'
kubectl -n "$NS" delete job "$JOB" --ignore-not-found --wait=true >/dev/null

kubectl -n "$NS" apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata: {name: $JOB, labels: {app: k6, k6-run: "$NAME"}}
spec:
  backoffLimit: 0
  template:
    metadata: {labels: {app: k6, k6-run: "$NAME"}}
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext: {runAsNonRoot: true, runAsUser: 12345, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: k6
          image: $K6_IMAGE
          imagePullPolicy: IfNotPresent
          args: $args_yaml
          resources:
            requests: {cpu: 500m, memory: 256Mi}
            limits: {cpu: 500m, memory: $MEM}
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
          volumeMounts:
            - {name: scripts, mountPath: /scripts}
            - {name: out, mountPath: /out}
      volumes:
        - {name: scripts, configMap: {name: k6-scripts}}
        - {name: out, hostPath: {path: /tmp/k6-out, type: Directory}}
EOF

# Fail fast if the pod doesn't start (INC-3): Running within 120 s (first pull included).
pod=""
for _ in $(seq 1 240); do
  pod=$(kubectl -n "$NS" get pods -l "k6-run=$NAME" -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
  phase=$(kubectl -n "$NS" get pod "$pod" -o jsonpath='{.status.phase}' 2>/dev/null || true)
  case "$phase" in Running|Succeeded|Failed) break ;; esac
  sleep 0.5
done
if [ "$phase" != "Running" ] && [ "$phase" != "Succeeded" ] && [ "$phase" != "Failed" ]; then
  kubectl -n "$NS" describe pod "$pod" > "$OUT/k6-pod-describe.txt" 2>&1 || true
  echo "k6 pod not running after 120 s (phase=${phase:-none}); see $OUT/k6-pod-describe.txt" >&2
  exit 1
fi
uid=$(kubectl -n "$NS" get pod "$pod" -o jsonpath='{.metadata.uid}')

# k6's own CPU/memory from its pod cgroup (Burstable QoS: request < memory limit).
docker exec "$NODE" sh -c "
  d=\$(ls -d /sys/fs/cgroup/kubepods/*/pod$uid 2>/dev/null | head -1)
  while [ -n \"\$d\" ] && [ -f \$d/cpu.stat ]; do
    echo \"\$(date +%s.%N) \$(grep -E '^(usage_usec|nr_periods|nr_throttled|throttled_usec)' \$d/cpu.stat | tr '\n' ' ') memory_current \$(cat \$d/memory.current) memory_peak \$(cat \$d/memory.peak 2>/dev/null || echo na)\"
    sleep 5
  done
" > "$OUT/k6-cgroup.txt" 2>/dev/null &
cg=$!
( while kubectl -n "$NS" get pod "$pod" -o jsonpath='{.status.phase}' 2>/dev/null | grep -q Running; do
    echo "## $(date -u +%Y-%m-%dT%H:%M:%SZ)"; kubectl -n "$NS" top pod "$pod" --no-headers 2>&1 || true
    sleep 15
  done ) > "$OUT/k6-top.txt" &
tp=$!

end=$(( $(date +%s) + TIMEOUT_S ))
status=""
while [ "$(date +%s)" -lt "$end" ]; do
  status=$(kubectl -n "$NS" get job "$JOB" -o jsonpath='{.status.conditions[?(@.status=="True")].type}' 2>/dev/null || true)
  case "$status" in *Complete*|*Failed*) break ;; esac
  sleep 2
done
wait "$cg" 2>/dev/null || true
kill "$tp" 2>/dev/null || true; wait "$tp" 2>/dev/null || true

kubectl -n "$NS" get pod "$pod" -o json > "$OUT/k6-pod.json"
kubectl -n "$NS" logs "$pod" > "$OUT/k6.log" 2>&1 || true
awk '/===K6_SUMMARY_BEGIN===/{f=1; next} /===K6_SUMMARY_END===/{f=0} f' "$OUT/k6.log" > "$OUT/k6-summary.json"
if [ "${K6_JSON_OUT:-0}" = "1" ]; then
  docker cp "$NODE:/tmp/k6-out/${JOB}.json.gz" "$OUT/k6.json.gz" >/dev/null
  docker exec "$NODE" rm -f "/tmp/k6-out/${JOB}.json.gz"
fi
kubectl -n "$NS" delete job "$JOB" --wait=false >/dev/null
case "$status" in
  *Complete*) echo "k6 job $JOB complete" ;;
  *) echo "k6 job $JOB did not complete (status: ${status:-timeout})" >&2; exit 1 ;;
esac
