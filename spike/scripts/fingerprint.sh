#!/bin/sh
# Environment fingerprint. Usage: fingerprint.sh > fingerprint.txt
echo "date_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "git_sha: $(git rev-parse HEAD) (+ uncommitted spike/ files)"
echo "mac_model: $(sysctl -n hw.model)"
echo "cpu: $(sysctl -n machdep.cpu.brand_string), $(sysctl -n hw.ncpu) cores (perf $(sysctl -n hw.perflevel0.physicalcpu) + eff $(sysctl -n hw.perflevel1.physicalcpu))"
echo "host_ram_bytes: $(sysctl -n hw.memsize)  # 8 GB host"
echo "macos: $(sw_vers -productVersion) ($(sw_vers -buildVersion))"
echo "docker_desktop_limits: $(docker info --format 'cpus={{.NCPU}} mem_bytes={{.MemTotal}}')  # set: 6 GB RAM, 1 GB swap, 8 CPUs"
echo "docker: $(docker version --format 'client {{.Client.Version}} / server {{.Server.Version}}')"
echo "k3d: $(k3d version | tr '\n' ' ')"
echo "k8s_node: $(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.kubeletVersion} {.items[0].status.nodeInfo.containerRuntimeVersion} kernel {.items[0].status.nodeInfo.kernelVersion}')"
echo "kubectl: $(kubectl version --client -o json | python3 -c 'import sys,json;print(json.load(sys.stdin)["clientVersion"]["gitVersion"])')"
echo "helm: $(helm version --short)"
echo "k6_host: $(k6 version | head -1)"
echo "python_host: $(python3 --version)"
APP_ID=$(docker image inspect shedguard-spike:0.1 --format '{{.Id}}')
echo "image_app: shedguard-spike:0.1 local build, ID $APP_ID (no registry digest)"
# Base image digest from the build's provenance (BuildKit keeps the base only in build cache)
BUILD=$(docker buildx history ls --format '{{.Ref}} {{.Name}}' | awk '$2=="spike"{print $1; exit}')
BASE=$(docker buildx history inspect "$BUILD" | awk '/pkg:docker\/python@3.12-slim/{print $2; exit}')
echo "image_app_base: python:3.12-slim@$BASE (from buildx history $BUILD, whose output ID must equal $APP_ID: $(docker buildx history inspect "$BUILD" | grep -c "${APP_ID#sha256:}") match)"
echo "image_k6: $(docker image inspect grafana/k6:2.3.0 --format '{{index .RepoDigests 0}}')"
echo "image_k6_in_cluster: $(kubectl get pods -l app=k6 -o jsonpath='{.items[0].status.containerStatuses[0].imageID}')"
K3S=$(docker inspect k3d-spike-server-0 --format '{{.Config.Image}}')
echo "image_k3s: $K3S $(docker image inspect "$K3S" --format '{{index .RepoDigests 0}}')"
echo "host_memory_now:"; sysctl vm.swapusage; memory_pressure -Q
