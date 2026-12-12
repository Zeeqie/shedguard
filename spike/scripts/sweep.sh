#!/usr/bin/env bash
# Stepped load sweep against the spike pod. Exploratory only (not an experiment).
# Usage: sweep.sh <host|cluster> <out_dir> "<rate1 rate2 ...>" [duration]
# Writes, per level: k6 summary JSON, kubectl top samples, cgroup cpu.stat
# before/after, load-generator CPU samples, host memory before/after.
set -euo pipefail
MODE=$1; OUT=$2; LEVELS=$3; DUR=${4:-40s}
HERE=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$OUT"
PF_PORT=8080

kubectl port-forward svc/spike ${PF_PORT}:80 >"$OUT/port-forward.log" 2>&1 &
PF_PID=$!
trap 'kill $PF_PID 2>/dev/null || true; kill $(jobs -p) 2>/dev/null || true' EXIT
sleep 3
# Read cgroup cpu.stat via exec, NOT via the app: under overload the app's queue
# delays any HTTP read (attempt 1 timed out). Timestamp taken on the host.
cpu_stat() {
  kubectl exec deploy/spike -- cat /sys/fs/cgroup/cpu.stat \
    | python3 -c 'import sys,json,time;d={l.split()[0]:int(l.split()[1]) for l in sys.stdin};d["t_ns"]=time.time_ns();print(json.dumps(d))'
}

wait_idle() {  # wait until the pod has burned <50 ms CPU in 2 s (queue drained)
  for _ in $(seq 1 30); do
    a=$(cpu_stat | python3 -c 'import sys,json;print(json.load(sys.stdin)["usage_usec"])')
    sleep 2
    b=$(cpu_stat | python3 -c 'import sys,json;print(json.load(sys.stdin)["usage_usec"])')
    [ $((b - a)) -lt 50000 ] && return 0
  done
  echo "WARN: pod not idle after 60s" >&2
}

for R in $LEVELS; do
  P="$OUT/r$(printf %03d "$R")"
  wait_idle
  "$HERE/scripts/hostmem.sh" before >"$P.hostmem.txt"
  cpu_stat >"$P.cpu_before.json"
  ( while true; do echo "## $(date -u +%H:%M:%S)"; kubectl top pod --no-headers 2>&1; sleep 5; done ) >"$P.top.txt" &
  TOP_PID=$!

  if [ "$MODE" = host ]; then
    k6 run -q -e RATE="$R" -e DURATION="$DUR" -e TARGET="http://localhost:${PF_PORT}" \
      "$HERE/k6/step.js" >"$P.k6.out" 2>"$P.k6.err" &
    K6_PID=$!
    ( while kill -0 $K6_PID 2>/dev/null; do
        echo "$(date -u +%H:%M:%S) k6 $(ps -o %cpu= -p $K6_PID) port-forward $(ps -o %cpu= -p $PF_PID)"
        sleep 2; done ) >"$P.loadgen_cpu.txt" &
    wait $K6_PID || true
  else
    JOB="k6-r$R"
    kubectl delete job "$JOB" --ignore-not-found >/dev/null
    kubectl apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata: {name: $JOB, labels: {app: k6}}
spec:
  backoffLimit: 0
  template:
    metadata: {labels: {app: k6}}
    spec:
      restartPolicy: Never
      containers:
      - name: k6
        image: grafana/k6:2.3.0
        imagePullPolicy: IfNotPresent  # Never failed: k3d import did not register the tag
        args: ["run", "-q", "-e", "RATE=$R", "-e", "DURATION=$DUR", "-e", "TARGET=http://spike", "/scripts/step.js"]
        volumeMounts: [{name: s, mountPath: /scripts}]
      volumes: [{name: s, configMap: {name: k6-step}}]
EOF
    kubectl wait --for=condition=complete --timeout=180s "job/$JOB" >/dev/null || echo "WARN: job $JOB not complete" >&2
    kubectl logs "job/$JOB" >"$P.k6.out" 2>"$P.k6.err" || true
  fi

  cpu_stat >"$P.cpu_after.json"
  kill $TOP_PID 2>/dev/null || true
  "$HERE/scripts/hostmem.sh" after >>"$P.hostmem.txt"
  echo "level $R done"
done
