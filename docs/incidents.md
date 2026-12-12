# Incidents

Blameless notes on things that went wrong during the build. Times are local (UTC+8). Raw evidence is under the paths cited.

## INC-1 — Readiness probe fails under overload (2026-12-12, spike)

| | |
|---|---|
| Timeline | 04:02 host sweep at 30 req/s against one pod (250m limit). Requests time out at 5 s, and the kubelet logs `Readiness probe failed: … context deadline exceeded` |
| Root cause | `/healthz` is served by the same single uvicorn worker and request queue as `/work`. When the queue is seconds deep, the probe waits behind the CPU work and misses its 1 s timeout |
| Impact | Spike only: one pod, so it was never removed from endpoints. With several replicas the busiest pod would leave the Service, its load would go to the others, and they'd fail too: a cascade |
| Fix | None needed in the spike. For the real app: the shedder runs **before** handler work and never sheds probe paths; probes stay cheap. Readiness and liveness stay separate (liveness must not restart a pod just because it's overloaded) |
| Lesson | Overload hits the health signal too. Shedding has to protect probes, or Kubernetes amplifies the overload |
| Evidence | `kubectl get events` output in the spike session; `spike/raw/q1_host_attempt1/` |

## INC-2 — CPU reading through the app timed out under overload (2026-12-12, spike)

| | |
|---|---|
| Timeline | 04:02 sweep attempt 1, level 30 req/s. The post-level `curl /cpu` (5 s timeout) returns nothing, the summariser crashes on the empty JSON, and the sweep stops |
| Root cause | The CPU counter was read through the app's own HTTP endpoint, which sat in the same overloaded queue as INC-1 |
| Impact | Attempt 1 was lost at levels ≥ 30 req/s, about 7 minutes. Levels 5–25 were valid but were re-run anyway so one method covers every level |
| Fix | `sweep.sh` reads `/sys/fs/cgroup/cpu.stat` with `kubectl exec … cat`, which doesn't go through uvicorn, and timestamps on the host. Attempt 1 is kept in `spike/raw/q1_host_attempt1/` |
| Lesson | Don't measure a system under overload through the path that's overloaded |

## INC-3 — k6 Jobs stuck in ErrImageNeverPull (2026-12-12, spike)

| | |
|---|---|
| Timeline | About 04:11–04:35. All 8 in-cluster k6 Jobs show `ErrImageNeverPull`; each level waits its full 180 s `kubectl wait` timeout. Noticed only when the sweep finished |
| Root cause | **Not fully confirmed.** `k3d image import grafana/k6:2.3.0` printed success, yet the kubelet reported the image "not present" and the Job used `imagePullPolicy: Never`. The node wasn't inspected at the time. Now `crictl images` shows `docker.io/grafana/k6:2.3.0`, but that may be the later `IfNotPresent` pull, so whether the import failed or registered under a different reference is unknown. Contributing cause: the import result was never checked |
| Impact | About 24 minutes of the 1 h spike box lost. The in-cluster sweep was cut from 8 to 4 levels, and the monitoring RAM measurement was pushed to Day 1 |
| Fix | `imagePullPolicy: IfNotPresent` with the pinned tag. The in-cluster image digest is recorded in `spike/fingerprint.txt` (it matches the host's) |
| Lesson | Check that an image import worked (`docker exec k3d-<node> crictl images`) before a long run, and make the runner fail fast when a Job's pod isn't Running within about 30 s, instead of waiting out the full timeout |
| Evidence | `spike/raw/q2_cluster_attempt1.log`, `spike/raw/q2_cluster_attempt1/` |
