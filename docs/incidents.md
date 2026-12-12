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

## INC-4 — Shedding right after startup (2026-12-12, Day 1 smoke test)

| | |
|---|---|
| Timeline | About 13:25. Smoke test of the new image with `docker run --cpus 0.25 -e CPU_REQUEST_MILLICORES=250`, with each route curled once as soon as `/livez` answered. `/analytics` (BULK) returned 503, and `shedguard_cpu_utilization` read above the BULK edge (0.70) in a single `/metrics` scrape (value not saved; smoke test, no numbers recorded). In a second container, curled after it had been idle, all four routes returned 200 and nothing was shed |
| Root cause | **SUSPECTED, not yet confirmed on k3d.** CPU spent on start-up (interpreter, imports, uvicorn/app startup) fell inside the sampler's 1 s window. At a 0.25-core limit, a few hundred ms of start-up CPU is enough to pass 0.70. The sampler began measuring at construction, before startup had finished |
| Impact | Smoke test only. In the experiments, a replica the HPA has just added could shed BULK (or more) for about its first second while it is already receiving traffic, during the scale-out period E1 and E3 measure. Run starts aren't affected, because the reset waits until the pod is idle |
| Fix | (1) The sampler's first window starts only when FastAPI lifespan startup has finished (`CpuSampler.begin()` in `start()`, which drops every earlier sample). Until one full clean window exists, u = 0 (fail open), and `/readyz` returns 503 so Kubernetes doesn't route traffic to the pod. (2) Fail-open is now visible: `shedguard_cpu_sampler_stale` = 1 when no `cpu.stat` read has succeeded for 3 s. Fake-clock tests in `tests/test_warmup.py` |
| To check | Checkpoint 2, on k3d: start a pod and confirm that `/readyz` goes 503 → 200, that no shed happens before Ready, and how much later Ready arrives. This is identical in OFF and ON (readiness doesn't depend on `SHEDDING_ENABLED`), so E3 compares like with like, but it adds to the measured scale-out time |
| Lesson | A signal used for decisions must not include the process's own start-up. "Ready" should mean the shedder can see its CPU signal, not only that the port is open |
