#!/usr/bin/env bash
# helm lint + kubeconform (strict) for every condition's values file.
# Built-in kinds: kubeconform's default schemas for the cluster's Kubernetes version.
# ServiceMonitor, PrometheusRule: schemas generated from the CRDs in kube-prometheus-stack 96.2.1
# (scripts/crd-to-jsonschema.py), committed under schemas/.
set -euo pipefail
cd "$(dirname "$0")/.."
KUBE_VERSION="${KUBE_VERSION:-1.35.5}"
# PLAN conditions, plus check-only values with the HPA off (how checks pin 1 replica), plus the
# CI smoke install (condition ON, HPA off, no ServiceMonitor or PrometheusRule: kind has no
# Prometheus CRDs), plus the dashboard and SLO alert toggled off.
SPECS=(
  "values-off.yaml"
  "values-on.yaml"
  "values-on-low.yaml"
  "check-values/shedall.yaml --set hpa.enabled=false"
  "values-off.yaml --set hpa.enabled=false"
  "values-on.yaml --set hpa.enabled=false --set serviceMonitor.enabled=false --set prometheusRule.enabled=false"
  "values-on.yaml --set grafanaDashboard.enabled=false --set prometheusRule.enabled=false"
)
# Every values file in the chart (values.yaml is the base of each) must be linted above.
for f in charts/shop/values-*.yaml charts/shop/check-values/*.yaml; do
  rel="${f#charts/shop/}"
  covered=0
  for spec in "${SPECS[@]}"; do [ "${spec%% *}" = "$rel" ] && covered=1; done
  [ "$covered" = 1 ] || { echo "not linted: $f (add it to SPECS)" >&2; exit 1; }
done
for spec in "${SPECS[@]}"; do
  read -r v extra <<<"$spec"
  f="charts/shop/$v"
  echo "== $f ${extra}"
  # shellcheck disable=SC2086
  helm lint charts/shop -f "$f" $extra --strict
  # shellcheck disable=SC2086
  helm template shop charts/shop -f "$f" $extra --kube-version "$KUBE_VERSION" \
    | kubeconform -strict -summary -output text \
        -kubernetes-version "$KUBE_VERSION" \
        -schema-location default \
        -schema-location 'schemas/kube-prometheus-stack-96.2.1/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
done
