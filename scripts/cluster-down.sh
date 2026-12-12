#!/usr/bin/env bash
# Delete the local k3d cluster and confirm nothing is left.
set -euo pipefail
CLUSTER="${CLUSTER:-shedguard}"
k3d cluster delete "$CLUSTER"
left=$(docker ps -a --filter "name=k3d-${CLUSTER}" --format '{{.Names}}')
if [ -n "$left" ]; then
  echo "containers still present: $left" >&2
  exit 1
fi
echo "cluster $CLUSTER deleted, no containers left"
