#!/usr/bin/env bash
# Environment fingerprint for every check and result file (experiments/PLAN.md "Fingerprint").
# Usage: scripts/fingerprint.sh [--values FILE] [--run-index N] [--exclude-path P ...] > fingerprint.txt
#   --exclude-path  leave P out of the git dirty check (the run's own output folder); the
#                   git_sha field then names every excluded path
# Every field is measured; a field that can't be read prints UNAVAILABLE, never a guess.
set -uo pipefail
cd "$(dirname "$0")/.."

CLUSTER="${CLUSTER:-shedguard}"
NODE="k3d-${CLUSTER}-server-0"
APP_IMAGE="${APP_IMAGE:-shedguard:dev}"
K6_IMAGE="${K6_IMAGE:-grafana/k6:2.3.0}"
VALUES=""
RUN_INDEX=""
EXCLUDES=()
while [ $# -gt 0 ]; do
  case "$1" in
    --values) VALUES="$2"; shift 2 ;;
    --run-index) RUN_INDEX="$2"; shift 2 ;;
    --exclude-path) EXCLUDES+=("$2"); shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

# field <key> <command...>: print "key: output" (newlines folded), or UNAVAILABLE.
field() {
  local key="$1"; shift
  local out
  if out=$("$@" 2>/dev/null) && [ -n "$out" ]; then
    echo "$key: $(printf '%s' "$out" | tr '\n' ' ' | sed 's/ *$//')"
  else
    echo "$key: UNAVAILABLE"
  fi
}

git_state() {
  local sha dirty spec=(-- .) note="" i
  sha=$(git rev-parse HEAD) || return 1
  for ((i = 0; i < ${#EXCLUDES[@]}; i++)); do
    spec+=(":(exclude)${EXCLUDES[i]}"); note="$note, excluding ${EXCLUDES[i]}"
  done
  if [ -n "$(git status --porcelain --untracked-files=normal "${spec[@]}")" ]; then dirty="dirty"; else dirty="clean"; fi
  echo "$sha ($dirty$note)"
}
cpu_desc() {
  echo "$(sysctl -n machdep.cpu.brand_string), $(sysctl -n hw.ncpu) cores (perf $(sysctl -n hw.perflevel0.physicalcpu) + eff $(sysctl -n hw.perflevel1.physicalcpu))"
}
dd_settings() {
  local f="$HOME/Library/Group Containers/group.com.docker/settings-store.json"
  [ -f "$f" ] || return 1
  # Keys absent from the file are at Docker Desktop's defaults; say so rather than guess them.
  jq -r '"memoryMiB=\(.MemoryMiB // "not-set") swapMiB=\(.SwapMiB // "not-set") cpus=\(.Cpus // "not-set")"' "$f"
}
vm_swap() { docker exec "$NODE" grep -E '^(MemTotal|SwapTotal):' /proc/meminfo; }
node_info() {
  kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.kubeletVersion} {.items[0].status.nodeInfo.containerRuntimeVersion} kernel {.items[0].status.nodeInfo.kernelVersion}'
}
k3s_image() {
  local img; img=$(docker inspect "$NODE" --format '{{.Config.Image}}') || return 1
  echo "$img $(docker image inspect "$img" --format '{{index .RepoDigests 0}}')"
}
k3s_args() { docker inspect "$NODE" --format '{{json .Args}}'; }
hpa_flags() {
  local a; a=$(k3s_args) || return 1
  local f; f=$(printf '%s' "$a" | grep -o 'horizontal-pod-autoscaler[^"]*' || true)
  if [ -z "$f" ]; then echo "none in k3s server args (controller defaults)"; else echo "$f"; fi
}
metrics_server() {
  kubectl -n kube-system get deploy metrics-server -o json \
    | jq -r '.spec.template.spec.containers[0] | "\(.image) \([.args[] | select(startswith("--metric-resolution"))] | join(" "))"'
}
kps_chart() { helm -n monitoring list -o json | jq -r '.[] | select(.name=="kps") | "\(.chart) app \(.app_version)"'; }
app_image_local() { docker image inspect "$APP_IMAGE" --format '{{.Id}}'; }
app_image_cluster() {
  kubectl -n shop get pods -l app.kubernetes.io/name=shop -o json \
    | jq -r '[.items[].status.containerStatuses[]? | .imageID] | unique | join(" ")'
}
base_image() { awk 'toupper($1)=="FROM"{print $2; exit}' Dockerfile; }
k6_image() { docker image inspect "$K6_IMAGE" --format '{{index .RepoDigests 0}}'; }
kubectl_version() { kubectl version --client -o json | jq -r .clientVersion.gitVersion; }
values_hash() { [ -n "$VALUES" ] || return 1; echo "$VALUES sha256:$(shasum -a 256 "$VALUES" | awk '{print $1}')"; }
host_memory() { sysctl -n vm.swapusage; memory_pressure -Q | tail -1; }

field date_utc date -u +%Y-%m-%dT%H:%M:%SZ
field git_sha git_state
field mac_model sysctl -n hw.model
field cpu cpu_desc
field host_ram_bytes sysctl -n hw.memsize
field macos sh -c 'echo "$(sw_vers -productVersion) ($(sw_vers -buildVersion))"'
field docker_desktop_limits docker info --format 'cpus={{.NCPU}} mem_bytes={{.MemTotal}}'
field docker_desktop_settings dd_settings
field docker_vm_meminfo vm_swap
field docker docker version --format 'client {{.Client.Version}} / server {{.Server.Version}}'
field k3d k3d version
field k8s_node node_info
field k3s_image k3s_image
field k3s_server_args k3s_args
field hpa_controller_flags hpa_flags
field metrics_server metrics_server
field kubectl kubectl_version
field helm helm version --short
field kube_prometheus_stack kps_chart
field k6_host sh -c 'k6 version | head -1'
field k6_image k6_image
field image_app_local app_image_local
field image_app_in_cluster app_image_cluster
field image_app_base base_image
field values_file values_hash
[ -n "$RUN_INDEX" ] && echo "run_index: $RUN_INDEX"
field host_memory_now host_memory
