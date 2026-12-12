#!/usr/bin/env bash
# helm lint + kubeconform (strict) for every condition's values file.
# Built-in kinds: kubeconform's default schemas for the cluster's Kubernetes version.
# ServiceMonitor: schema generated from the CRD in kube-prometheus-stack 96.2.1
# (scripts/crd-to-jsonschema.py), committed under schemas/.
set -euo pipefail
cd "$(dirname "$0")/.."
KUBE_VERSION="${KUBE_VERSION:-1.35.5}"
for v in off on on-low; do
  f="charts/shop/values-$v.yaml"
  echo "== $f"
  helm lint charts/shop -f "$f" --strict
  helm template shop charts/shop -f "$f" --kube-version "$KUBE_VERSION" \
    | kubeconform -strict -summary -output text \
        -kubernetes-version "$KUBE_VERSION" \
        -schema-location default \
        -schema-location 'schemas/kube-prometheus-stack-96.2.1/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
done
