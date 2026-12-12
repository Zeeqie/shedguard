#!/usr/bin/env bash
# Install or switch the shop to one condition. Usage: scripts/deploy-shop.sh off|on|on-low
set -euo pipefail
cd "$(dirname "$0")/.."
cond="${1:?usage: deploy-shop.sh off|on|on-low}"
values="charts/shop/values-${cond}.yaml"
[ -f "$values" ] || { echo "no such condition: $cond" >&2; exit 1; }
helm upgrade --install shop charts/shop \
  --namespace shop --create-namespace \
  -f "$values" \
  --wait --timeout 5m
kubectl -n shop rollout status deploy/shop --timeout=180s
kubectl -n shop get pods -o wide
