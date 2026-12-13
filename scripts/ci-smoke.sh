#!/usr/bin/env bash
# Smoke test on a throwaway kind cluster: build the image, load it, install condition ON with
# the HPA off and no ServiceMonitor (no CRDs here), wait Ready, then every shop route, /readyz,
# /livez and /metrics must answer 200 and the shedguard_* series must be exposed.
# Usage: KIND_NODE_IMAGE=kindest/node:vX@sha256:... scripts/ci-smoke.sh   (KEEP_CLUSTER=1 keeps it)
set -euo pipefail
cd "$(dirname "$0")/.."
CLUSTER="${CLUSTER:-shop-smoke}"
NODE_IMAGE="${KIND_NODE_IMAGE:?set KIND_NODE_IMAGE, pinned by digest}"
case "$NODE_IMAGE" in *@sha256:*) ;; *) echo "KIND_NODE_IMAGE must be pinned by digest" >&2; exit 1 ;; esac
TAG=smoke
PORT="${PORT:-18080}"
BASE="http://127.0.0.1:$PORT"
CTX="kind-$CLUSTER"
k() { kubectl --context "$CTX" -n shop "$@"; }

dump() {
  k get all,events -o wide || true
  k describe pods || true
  k logs deploy/shop --tail=200 || true
}
cleanup() {
  [ -n "${PF_PID:-}" ] && kill "$PF_PID" 2>/dev/null || true
  [ "${KEEP_CLUSTER:-0}" = 1 ] || kind delete cluster --name "$CLUSTER" || true
}
trap cleanup EXIT

kind create cluster --name "$CLUSTER" --image "$NODE_IMAGE" --wait 180s
docker build -t "shedguard:$TAG" .
kind load docker-image "shedguard:$TAG" --name "$CLUSTER"
if ! helm --kube-context "$CTX" install shop charts/shop --namespace shop --create-namespace \
    -f charts/shop/values-on.yaml \
    --set hpa.enabled=false --set serviceMonitor.enabled=false --set prometheusRule.enabled=false \
    --set image.repository=shedguard --set image.tag="$TAG" --set image.pullPolicy=Never \
    --wait --timeout 4m; then
  dump; exit 1
fi
k wait --for=condition=Ready pod -l app.kubernetes.io/name=shop --timeout=120s || { dump; exit 1; }

k port-forward svc/shop "$PORT:80" >/dev/null 2>&1 &
PF_PID=$!
for _ in $(seq 1 30); do
  curl -fsS -o /dev/null "$BASE/readyz" 2>/dev/null && break
  sleep 1
done

fail=0
for path in /checkout /search /recommendations /analytics /readyz /livez /metrics; do
  code="$(curl -sS -o /dev/null -w '%{http_code}' "$BASE$path" || echo 000)"
  echo "$path -> $code"
  [ "$code" = 200 ] || fail=1
done
metrics="$(curl -fsS "$BASE/metrics")"
for series in \
  'shedguard_requests_total{outcome="ok",priority="critical",route="/checkout"} 1.0' \
  'shedguard_requests_total{outcome="ok",priority="bulk",route="/analytics"} 1.0' \
  'shedguard_shed_total{priority="critical"} 0.0' \
  'shedguard_request_duration_seconds_bucket' \
  'shedguard_cpu_utilization'; do
  if grep -qF -- "$series" <<<"$metrics"; then echo "found: $series"; else echo "MISSING: $series" >&2; fail=1; fi
done
[ "$fail" = 0 ] || { dump; exit 1; }
echo "smoke OK"
