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
| Root cause | **SUPPORTED by the k3d re-check, not reproduced.** The pre-fix sampler took its first sample when the app lifespan started, shortly before the app began answering, and reported u over that partial window (anything from 100 ms up). The pod runs at its CPU limit while starting, so a partial window that reaches back into start-up reads u ≈ 1.0. **Correction (2026-12-12, checkpoint 2):** the first version of this entry said the sampler "began measuring at construction". That was wrong: the thread, and its first sample, started in the lifespan. The short partial window is the part that matters |
| Impact | Smoke test only. In the experiments, a replica the HPA has just added could shed BULK (or more) for about its first second while it is already receiving traffic, during the scale-out period E1 and E3 measure. Run starts aren't affected, because the reset waits until the pod is idle |
| Fix | (1) The sampler's first window starts only when FastAPI lifespan startup has finished (`CpuSampler.begin()` in `start()`, which drops every earlier sample). Until one full clean window exists, u = 0 (fail open), and `/readyz` returns 503 so Kubernetes doesn't route traffic to the pod. (2) Fail-open is now visible: `shedguard_cpu_sampler_stale` = 1 when no `cpu.stat` read has succeeded for 3 s. Fake-clock tests in `tests/test_warmup.py` |
| Re-check (k3d, checkpoint 2) | 3 fresh pod starts, idle (`experiments/checks/inc4-startup/SUMMARY.md`, generated from raw). **Fix works:** `/readyz` went connection refused → 503 → 200 in all 3, the 503 lasted 941–1008 ms, and `shedguard_shed_total` = 0 and `shedguard_cpu_sampler_stale` = 0 after each start. **Mechanism:** in the 1 s before the first HTTP response the pod used 225–249 ms of CPU (u 0.90–1.00 of the 250m request); after it the pod used 27–29 ms per second (u 0.11–0.12). Replaying the pre-fix algorithm on these samples gives a max u of 0.13 if its first sample coincided with the first response, 0.46–0.53 at 0.1 s before (0.13 in start-1), and 0.97–1.17 at 0.25 s or 0.5 s before. Values above 1.0 come from interpolating 100 ms samples. The gap between lifespan start and the first response isn't measured, so this supports the cause without proving it. **What protects:** the full-window requirement. The first sample is still taken at lifespan start, as before, but u now covers a full 1 s, which dilutes any start-up overlap that a 100 ms partial window magnified. The largest 1 s CPU between the first response and the first 200 was u 0.11–0.12 (any window starting before the first response isn't covered by that figure) |
| Cost of the fix | Ready − container start was 6, 11 and 7 s (1 s resolution). Most of that is start-up itself: 819–1975 ms of CPU before the first response, at a 250m limit. The kubelet never saw a 503 (its 7 probe failures were all connection refused); the 5 s readiness period decides when Ready lands. Identical in OFF and ON. Counted in E3 scale-out time, not hidden |
| Lesson | A signal used for decisions must not include the process's own start-up. "Ready" should mean the shedder can see its CPU signal, not only that the port is open |

## INC-5 — Grafana OOMKilled on first monitoring install (2026-12-12, Day 1 checkpoint 2)

| | |
|---|---|
| Timeline | 13:49 `scripts/monitoring-up.sh` (kube-prometheus-stack 96.2.1, trimmed values from the spike). Operator, Prometheus and kube-state-metrics become Ready. The `grafana` container (`grafana/grafana:13.4.0-distroless`) is OOMKilled (exit 137) three times in about 2 minutes and goes into BackOff. 13:51 the install is stopped by hand; Helm marks the release `failed` |
| Root cause | The Grafana memory limit in the trimmed values (256Mi) was set during the spike without being exercised, because the spike's monitoring RAM measurement was cut (INC-3). Grafana 13.4.0 needs more than 256Mi while starting |
| Impact | About 3 minutes. No experiment data involved |
| Fix | Grafana `limits.memory` 256Mi → 512Mi in `monitoring/kube-prometheus-stack-values.yaml` (request unchanged at 128Mi). The re-install came up with 0 restarts. What Grafana actually uses is measured in `experiments/checks/monitoring-ram/` |
| Lesson | A limit nobody has measured is a guess. Set limits from a measurement (or give generous headroom and measure straight after) |
| Evidence | `experiments/checks/monitoring-install-attempt1/` (container status with `OOMKilled`, events, install log) |

## INC-6 — Stale Prometheus series from the previous run's pod (2026-12-12, E5b)

| | |
|---|---|
| Timeline | 23:13 E5b run-01-on: VALID. Its pod `shop-6778b885cd-pc7fq` shed 5 BULK requests after t = 60 s. 23:21 run-02-on: the runner records INVALID, "shed_total 5 > 0 at t = 60 s". The pods watch for run-02 shows only `shop-6778b885cd-xvczw`, but its `prom/shed_total.json` also holds `pc7fq` (one sample at t = −30 s, value 5). The campaign was stopped after run 2, as the campaign rules require; no re-run |
| Root cause | The Prometheus range exports start at t0 − 30 s. The reset (`helm uninstall` + `helm install`) starts about 26.5 s before t0 and the uninstall completes about 24.5 s before t0. So the first sample of each export comes from **before the reset**, when the previous run's pod was still running. The t = 60 s check takes each series' last sample up to t = 60 s, and for `pc7fq` that was its final value, 5. An earlier explanation (Prometheus keeps returning a deleted pod's series for about 5 minutes) was wrong: the pod was still alive. The reset's own `shed_total = 0` check isn't affected, because it reads the new pod's `/metrics` directly |
| Impact | One run wrongly INVALID (E5b run-02-on). `shed_whole_run` overstated by the previous pod's count (run-02: 23 instead of 18). **Risk avoided:** in E1 every OFF run follows an ON run, so it would have carried that ON pod's shed count into E5a and failed the negative control on an artifact (whole-run shed ≠ 0), and been marked INVALID by the t = 60 s rule. Not affected: `shed_count` (the PLAN's measure-window increase), `replicas_ready`, the pods watch, `restarts.json`. Recompute of all 4 recorded runs: `experiments/checks/stale-series/output.txt` |
| Fix | A8: every pod-labelled export keeps only the run's own pods from the pods watch (`restrict_to_pods`, per-export table in `experiments/analysis.py`). The first fix filtered on any `pod` label; checked against the recorded runs, it dropped `replicas_ready`, whose `pod` label is the kube-state-metrics exporter pod. That made every run INVALID before anything was committed, so the classification is now explicit per export and the fixtures use the real label sets. `validity.json` now records `analysis_sha`. The summariser shows recorded and recomputed validity side by side when the analysis differs, and still stops when the analysis is the same. Raw files unchanged. Tests: a stale series from a previous pod is not counted; own-pod shedding still counts; an E1-style OFF-after-ON series gives E5a PASS; each test fails with the fix reverted |
| Result | Recomputed: E5b run-02-on INVALID → **VALID** (stale contribution: shed at t = 60 s 5 → 0, whole-run shed 23 → 18). run-01-on and smoke run-02-on stay VALID. Smoke run-01-on stays INVALID (A7.4). All runs follow the recomputed verdict, no per-run exceptions; `SUMMARY.md` lists the stored verdict next to it |
| Lesson | A time-window query is not a run boundary. Scope every per-pod series to the pods the run actually created, and check a fix against real recorded data, not only synthetic fixtures: here the real label sets broke the first fix |
| Evidence | `experiments/results/e5b/raw/run-0{1,2}-on/`, `experiments/checks/stale-series/` (`recompute.py`, `output.txt`) |
