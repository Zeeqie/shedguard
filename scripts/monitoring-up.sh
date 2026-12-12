#!/usr/bin/env bash
# Install the trimmed kube-prometheus-stack (DECISIONS.md D6), chart pinned to 96.2.1.
set -euo pipefail
cd "$(dirname "$0")/.."
CHART_VERSION="96.2.1"
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null
helm upgrade --install kps prometheus-community/kube-prometheus-stack \
  --version "$CHART_VERSION" \
  --namespace monitoring --create-namespace \
  -f monitoring/kube-prometheus-stack-values.yaml \
  --wait --timeout 10m
kubectl -n monitoring wait --for=condition=Ready pod --all --timeout=300s
kubectl -n monitoring get pods -o wide
