#!/usr/bin/env bash
# INC-4 re-check: fresh shop pod starts, idle (no traffic except probes and the poller).
# Usage: scripts/check-inc4-startup.sh <out_dir> [starts=3]
#
# Per start: delete the shop pod, then record
#   timeline.txt    /readyz status changes, polled every 50 ms from a separate prober pod
#                   (VM kernel clock, epoch seconds)
#   cgroup-cpu.txt  pod cgroup usage_usec read on the node every 100 ms for 30 s
#                   (outside the pod, so the measurement adds no CPU to the pod; same clock)
#   pod.json        pod status after Ready (container startedAt, Ready lastTransitionTime)
#   events.txt      pod events (readiness probe failures)
#   metrics.txt     the pod's /metrics after the 30 s window (idle)
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?usage: check-inc4-startup.sh <out_dir> [starts]}"
STARTS="${2:-3}"
NS=shop
SEL=app.kubernetes.io/name=shop
NODE=k3d-shedguard-server-0
mkdir -p "$OUT"

POLL='
import sys, time, urllib.request, urllib.error
url = "http://%s:8000/readyz" % sys.argv[1]
last = None
deadline = time.time() + 120
while time.time() < deadline:
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=0.5) as r:
            st = str(r.status)
    except urllib.error.HTTPError as e:
        st = str(e.code)
    except Exception as e:
        st = "conn:" + type(e).__name__
    if st != last:
        print("%.3f %s" % (t, st), flush=True)
        last = st
    if st == "200":
        break
    time.sleep(0.05)
'
FETCH='
import sys, urllib.request
print(urllib.request.urlopen("http://%s:8000/metrics" % sys.argv[1], timeout=5).read().decode(), end="")
'

# Prober pod: the app image (has python), not selected by the shop Service.
kubectl -n "$NS" apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata: {name: prober, labels: {app: prober}}
spec:
  automountServiceAccountToken: false
  securityContext: {runAsNonRoot: true, runAsUser: 10001, seccompProfile: {type: RuntimeDefault}}
  containers:
    - name: prober
      image: shedguard:dev
      imagePullPolicy: IfNotPresent
      command: ["sleep", "infinity"]
      resources: {requests: {cpu: 50m, memory: 64Mi}, limits: {cpu: 200m, memory: 64Mi}}
      securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
EOF
kubectl -n "$NS" wait --for=condition=Ready pod/prober --timeout=60s >/dev/null

scripts/fingerprint.sh > "$OUT/fingerprint.txt"

for i in $(seq 1 "$STARTS"); do
  d="$OUT/start-$i"
  mkdir -p "$d"
  kubectl -n "$NS" wait --for=condition=Ready pod -l "$SEL" --timeout=120s >/dev/null
  old=$(kubectl -n "$NS" get pods -l "$SEL" -o jsonpath='{.items[0].metadata.name}')
  echo "start $i: deleting $old"
  # macOS date has no %N; the Day 1 raw host.txt files show the resulting "…%3N" artefact.
  echo "$(python3 -c 'import datetime as d; print(d.datetime.now(d.timezone.utc).isoformat(timespec="milliseconds"))') delete $old (host clock)" > "$d/host.txt"
  kubectl -n "$NS" delete pod "$old" --wait=false >/dev/null

  new=""; uid=""
  until [ -n "$new" ]; do
    read -r new uid < <(kubectl -n "$NS" get pods -l "$SEL" -o json \
      | jq -r --arg old "$old" '.items[] | select(.metadata.name != $old) | "\(.metadata.name) \(.metadata.uid)"' | head -1) || true
    [ -n "$new" ] || sleep 0.05
  done
  echo "new pod $new uid $uid" >> "$d/host.txt"

  # Node-side CPU sampler for this pod's cgroup (Guaranteed QoS: kubepods/pod<uid>).
  docker exec "$NODE" sh -c "
    f=/sys/fs/cgroup/kubepods/pod$uid/cpu.stat
    n=0; while [ ! -f \$f ] && [ \$n -lt 600 ]; do sleep 0.02; n=\$((n+1)); done
    i=0; while [ \$i -lt 300 ]; do echo \"\$(date +%s.%N) \$(grep usage_usec \$f)\"; sleep 0.1; i=\$((i+1)); done
  " > "$d/cgroup-cpu.txt" &
  sampler=$!

  ip=""
  until [ -n "$ip" ]; do
    ip=$(kubectl -n "$NS" get pod "$new" -o jsonpath='{.status.podIP}')
    [ -n "$ip" ] || sleep 0.05
  done
  kubectl -n "$NS" exec prober -- python -c "$POLL" "$ip" > "$d/timeline.txt"
  kubectl -n "$NS" wait --for=condition=Ready "pod/$new" --timeout=90s >/dev/null
  wait "$sampler"
  kubectl -n "$NS" get pod "$new" -o json > "$d/pod.json"
  kubectl -n "$NS" get events --field-selector "involvedObject.name=$new" \
    -o custom-columns=FIRST:.firstTimestamp,LAST:.lastTimestamp,COUNT:.count,REASON:.reason,MESSAGE:.message > "$d/events.txt"
  kubectl -n "$NS" exec prober -- python -c "$FETCH" "$ip" > "$d/metrics.txt"
  kubectl -n "$NS" wait --for=delete "pod/$old" --timeout=90s >/dev/null 2>&1 || true
  echo "start $i: $(grep -E '^shedguard_shed_total' "$d/metrics.txt" | awk '{s+=$2} END {print "shed_total sum", s}')"
done

{ echo "## after $(date -u +%Y-%m-%dT%H:%M:%SZ)"; sysctl vm.swapusage; memory_pressure -Q | tail -1; } > "$OUT/host-memory-after.txt"
kubectl -n "$NS" delete pod prober --wait=false >/dev/null
