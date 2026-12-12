#!/usr/bin/env bash
# Create the local k3d cluster, build the app image, import it and verify the import.
# Usage: scripts/cluster-up.sh            (idempotent: reuses an existing cluster)
set -euo pipefail

CLUSTER="${CLUSTER:-shedguard}"
# Pinned by digest (spike/fingerprint.txt).
K3S_IMAGE="rancher/k3s:v1.35.5-k3s1@sha256:2074403abe1bded11ef3dde09d457e13be8e0b64c218b1c4f8269b4565cfbc65"
APP_IMAGE="${APP_IMAGE:-shedguard:dev}"
NODE="k3d-${CLUSTER}-server-0"
cd "$(dirname "$0")/.."

if k3d cluster list -o json | jq -e --arg c "$CLUSTER" 'any(.[]; .name == $c)' >/dev/null; then
  echo "cluster $CLUSTER exists, reusing"
else
  # 1 server, no agents. Traefik and servicelb disabled: no ingress, and no Service of
  # type LoadBalancer can ever get an address. --no-lb: no k3d proxy container either.
  k3d cluster create "$CLUSTER" \
    --image "$K3S_IMAGE" \
    --servers 1 --agents 0 --no-lb \
    --k3s-arg "--disable=traefik@server:0" \
    --k3s-arg "--disable=servicelb@server:0" \
    --wait --timeout 180s
fi
kubectl config use-context "k3d-${CLUSTER}" >/dev/null
kubectl wait --for=condition=Ready node --all --timeout=120s

docker build -t "$APP_IMAGE" .
k3d image import "$APP_IMAGE" -c "$CLUSTER"

# Verify (INC-3: an import that "succeeded" was not visible to the kubelet).
want=$(docker image inspect "$APP_IMAGE" --format '{{.Id}}')
ref="docker.io/library/${APP_IMAGE}"
got=$(docker exec "$NODE" ctr -n k8s.io images ls "name==${ref}" | awk 'NR==2{print $3}')
if [ "$got" != "$want" ]; then
  echo "IMPORT CHECK FAILED: node has '${got:-nothing}' for $ref, docker has $want" >&2
  exit 1
fi
if ! docker exec "$NODE" crictl images -o json | jq -e --arg r "$ref" 'any(.images[]; .repoTags | index($r))' >/dev/null; then
  echo "IMPORT CHECK FAILED: $ref not listed by crictl (kubelet would not see it)" >&2
  exit 1
fi
echo "import verified: $ref digest $got (matches docker, visible to crictl)"
