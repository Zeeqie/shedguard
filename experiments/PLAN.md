# Experiment plan (pre-registered)

Status: **DRAFT — every threshold is PROPOSED** until this file is committed. After the commit, changes go only into "Changes to this plan" (dated, with a reason) and are never edited silently. No experiment runs before this file is committed.

## Fixed setup (all local experiments)

| Item | Value |
|---|---|
| Cluster | k3d, 1 server node, Traefik disabled, Docker Desktop 6 GB / 8 CPUs (D1) |
| App pod | CPU request = limit = 250m, memory 128Mi (D2) |
| HPA | `averageUtilization: 70` (175m) (D3); minReplicas 1, **maxReplicas 3 (PROPOSED)**; scale-down stabilisation 300 s (default) |
| HPA controller defaults (k3s, not overridden) | tolerance **0.1** (`--horizontal-pod-autoscaler-tolerance`), sync period **15 s** (`--horizontal-pod-autoscaler-sync-period`), scale-up stabilisation 0 s, scale-down 300 s. **metrics-server resolution: not yet known.** It's read from the deployment args on Day 1 (`kubectl -n kube-system get deploy metrics-server -o jsonpath='{..args}'`) and recorded in the fingerprint. The spike saw `kubectl top` lag about 15 s, but that wasn't measured precisely |
| Why tolerance matters (E4) | The HPA only acts when \|u / 0.70 − 1\| > 0.1, so scale-out needs u > 0.77. If a policy holds u around 0.6–0.75, the ratio stays within ±10% and **no scale-out happens**. That's the mechanism E4 tests |
| Probes (identical in every condition) | readiness `GET /readyz` and liveness `GET /livez`, both **outside the shedder** (never shed) and doing no simulated work. Readiness: period 5 s, timeout 1 s, failureThreshold 3. Liveness (lenient, so OFF isn't turned into a restart experiment): period 10 s, timeout 10 s, failureThreshold 6 (≈ 60 s of failures before a restart). Probes still share the uvicorn worker (INC-1), so OFF can still fail them. That's real behaviour and it's counted, not hidden. PROPOSED values |
| Container restarts | counted per run (`restartCount` before and after, cross-checked with `increase(kube_pod_container_status_restarts_total[run])`) and **reported next to E1** for every condition |
| Why maxReplicas 3 | 3 replicas at their 250m limit serve about 3 × (1× / 0.7) ≈ 4.3×. At 6× the cluster stays overloaded even after full scale-out, so shedding has something to do the whole time (Netflix's case is overload beyond what autoscaling absorbs). With maxReplicas ≥ 6 the overload would end once scale-out finished. |
| Per-request cost | work_ms = 10 on every route (equal cost, so the mix % = CPU share) |
| Load generator | k6 2.3.0 as an in-cluster Job (D5), CPU request/limit 500m (a choice, verified Day 2), `constant-arrival-rate` (open model) with `timeUnit: 1m` so every rate is an integer, timeout 5 s. **VUs per route scenario: `preAllocatedVUs = maxVUs = ceil(rate/s × 5 s × 1.5)`** (≈ 680 total at 6×), so a collapsed server can't run k6 out of VUs. In the spike, VU shortage caused `dropped_iterations` (240 at 60 req/s). k6 memory at this VU count is unmeasured; it's measured on Day 2 and sets the Job's memory limit |
| 1× | **15.0 req/s** (SPIKE, D4). Re-measured on Day 1 with the real app. A move > 10% → change entry |
| 6× | **90 req/s** total |
| Retries | k6 does **not** retry (measures the server, not client behaviour). Retry-After is checked for presence only (E6) |

### Fixed traffic mix (PROPOSED)

| Route | Priority | Share | 0.5× (warm-up) | 0.8× (E5b) | 1× | 6× |
|---|---|---|---|---|---|---|
| `/checkout` | CRITICAL | 20% | 180/2min | 144/min | 180/min | 1080/min |
| `/search` | DEGRADED | 35% | 315/2min | 252/min | 315/min | 1890/min |
| `/recommendations` | BEST_EFFORT | 30% | 270/2min | 216/min | 270/min | 1620/min |
| `/analytics` | BULK | 15% | 135/2min | 108/min | 135/min | 810/min |
| total | | 100% | 7.5 req/s | 12 req/s | 15 req/s | 90 req/s |

Each route is its own k6 scenario at a fixed rate (not random sampling), so every run sends exactly the same request counts. Requests carry the tag `route:<name>`.

### Shedding policy bands (PROPOSED; u = pod CPU / request, 1 s window)

| u | Shed |
|---|---|
| ≤ 0.70 (HPA target) | nothing |
| 0.70 – 0.80 | BULK |
| 0.80 – 0.90 | + BEST_EFFORT |
| 0.90 – 0.97 | + DEGRADED |
| > 0.97 | + CRITICAL |

Shed = immediate 503 with `Retry-After: 1`, counted in `shedguard_shed_total{priority}`.

### Run shape (every load run)

| Phase | Duration | Load |
|---|---|---|
| Reset | — | `helm upgrade --install` with the condition's values; wait until 1 replica is Ready and the pod is idle (< 25m CPU for 10 s) |
| Warm-up | 60 s | **0.5× = 7.5 req/s** (u ≈ 0.35): the 1× per-route rates with `timeUnit: 2m`, so they stay integers. Below every shedding band and the HPA threshold, so no shedding or scaling happens before measurement. Scenario tag `phase:warmup`, excluded from every metric |
| Measure | 300 s | 6× (E1–E4), 0.8× (E5b) or 1× (E5-info); scenarios start at `startTime: 60s`, tag `phase:measure` |
| Cool-down | 60 s | 0, still recording replicas |

### Measurement window (E1, E2, E3, E4)

**Primary window = the whole 300 s measure phase, t = 60 s → 360 s of the run, including the scale-out period.** Scale-out isn't excluded because the minutes before new replicas are Ready are exactly when shedding has to protect /checkout, and excluding them would flatter both conditions. Warm-up (0–60 s) and cool-down are always excluded. **Secondary window** (reported, never pass/fail): the last 120 s (t = 240 → 360 s), the steady state once scale-out is done. E3 scale-out time is measured from t = 60 s (6× start).

Conditions are **interleaved** (OFF, ON, OFF, ON, …), not blocked, so host drift and swap growth don't line up with a condition. Run order is in each results file.

### Metric sources

| Name | Source (exact) |
|---|---|
| checkout success | k6 summary `metrics["checks{route:checkout,phase:measure}"].values.rate` (check = status 200). The submetric is forced by a threshold on those tags |
| checkout latency | k6 `metrics["http_req_duration{route:checkout,phase:measure}"].values["p(50)"]`, `["p(99)"]` (all responses, including errors/timeouts, so failures aren't hidden) |
| secondary window | the same k6 fields are computed from the run's k6 JSON-lines output (`--out json`), filtered to t = 240–360 s by the summariser |
| server-side cross-check | PromQL `histogram_quantile(0.99, sum by (le) (rate(shedguard_request_duration_seconds_bucket{route="/checkout"}[1m])))` |
| shed count | PromQL `sum(increase(shedguard_shed_total[<measure window>]))` |
| replicas Ready | PromQL `kube_deployment_status_replicas_ready{deployment="shop"}` (5 s scrape), plus a `kubectl get pods -w` timestamp log as the primary source |
| scale-out time | first time `replicas_ready ≥ 2` minus the start of the 6× phase (s) |
| goodput | k6 `metrics["http_reqs{expected_response:true,phase:measure}"].values.count` / 300, across all routes |
| validity | k6 `metrics["dropped_iterations"].values.count` (measure phase); achieved rate = `metrics["http_reqs{phase:measure}"].values.count` / 300 |

## Experiments

| Exp | Hypothesis | Metric | Method | Runs | Pass / fail (PROPOSED) |
|---|---|---|---|---|---|
| **E1** Critical availability | With shedding ON, /checkout stays available at 6×. With it OFF it degrades | checkout success | 6×, mix above, OFF vs ON, interleaved | 5 + 5 | PASS if the ON median ≥ 99.0% **and** the ON minimum > the OFF maximum. Restarts reported alongside. **Known risk (1-pod phase, before scale-out):** /checkout alone is 18 req/s × 10 ms = 180m = **u 0.72** before shed overhead. With the spike's measured all-in cost (175m / 15 req/s ≈ 11.7 ms per request) it's ≈ 210m = **u 0.84**. On top of that comes the cost of shedding the other 72 req/s, which is unmeasured. If the total passes 0.97, CRITICAL is shed during the 1-pod phase and 99% may be missed. The Day 1 shed-cost check decides whether an amend commit is needed before E1. The 99% threshold stays |
| **E2** Critical latency | ON keeps /checkout p99 near unloaded latency | checkout p50/p99 (k6), server p99 cross-check | same runs as E1 | (E1) | PASS if the ON median p99 ≤ 250 ms **and** ON median p99 < OFF median p99. 250 ms ≈ 10× the spike's p99 at 5 req/s (25.5 ms) |
| **E3** Autoscaling still works | Shedding above the target doesn't delay scale-out | scale-out time; max Ready replicas | same runs as E1 | (E1) | PASS if ON reaches maxReplicas (3) in every run **and** ON median scale-out time ≤ OFF median + 15 s (one HPA sync) |
| **E4** Ablation: wrong threshold | Shedding starting **below** the target (ON-LOW: every band moved down 0.20, so BULK sheds above u = 0.50) caps CPU under 70% and starves the HPA | max Ready replicas, scale-out time, goodput, checkout success | 6×, ON (correct bands) vs ON-LOW, interleaved as pairs | 5 + 5 | Per pair, **starved** = ON-LOW max Ready replicas < ON max Ready replicas, **or** ON-LOW scale-out time ≥ ON scale-out time + 30 s (never reaching 2 replicas counts as ∞). **CONFIRMED** if ≥ 4 of 5 pairs are starved; **REFUTED** if ≤ 1 of 5; otherwise **INCONCLUSIVE**. Goodput and checkout success are reported for both, not pass/fail. The result is reported whichever way it goes |
| **E5a** Negative control: OFF | No shedding when disabled | shed count | all E1 OFF runs | (5) | PASS if shed count = 0 exactly in every run |
| **E5b** Negative control: no false shedding | At 0.8× (12 req/s, u ≈ 0.56) nothing is shed | shed count / total requests; checkout success | 0.8× for 300 s, ON | 5 | PASS if the shed fraction ≤ 0.5% in every run **and** checkout success = 100%. Not run at 1×, because 1× is *defined* as u = 0.70, exactly the BULK threshold (a knife-edge) |
| **E5-info** Shedding at exactly 1× | (none: informational) | shed fraction per route | 1× for 300 s, ON | 5 | **Not pass/fail.** Shed fraction reported per run (median, min/max) |
| **E6** Test the tests | The unit tests catch broken policies | pytest exit code per mutant | apply each seeded mutant (patch in `experiments/mutants/`), run the unit tests, revert | 1 per mutant (deterministic) | PASS if every mutant gives ≥ 1 failing test: (m1) inverted priority order, (m2) threshold off-by-one (`<` vs `≤` at 0.70), (m3) CRITICAL shed first, (m4) `Retry-After` missing, (m5) sheds below the HPA target |
| **E7** Optional cloud | The E1 ON result holds on real nodes | checkout success, p99, scale-out time | E1 ON only on EKS, same mix and load in req/s, k6 in-cluster. Only if D7 = GO | 3 | Reported side by side with local, not pass/fail (different hardware). Same run shape |

## Fingerprint (required in every results file)

`date_utc, git_sha (+dirty flag), mac_model, cpu (model, perf/eff cores), host_ram_bytes, macos, docker_desktop_limits (cpus, mem_bytes), docker client/server, k3d, k3s/k8s node version, container runtime, kernel, kubectl, helm, kube-prometheus-stack chart version, k6 version + image digest, app image digest, base image digest, condition values file hash, run order index, host swap/memory_pressure before and after (+ ⚠ if swap grew > 100 MB), validity verdict (VALID / INVALID + reason)`. For E7, add region, instance types, node AMI, and cluster version.

## Run validity rules

| Rule | Consequence |
|---|---|
| k6 `dropped_iterations` > 0 in the measure phase | run **INVALID** |
| achieved rate < 98% of target (6×: < 88.2 req/s; 1×: < 14.7 req/s; 0.8×: < 11.76 req/s) | run **INVALID** |
| at the start of the measure phase (t = 60 s): Ready replicas > 1, **or** `shedguard_shed_total` > 0 since the reset | run **INVALID** (the warm-up already scaled or shed, so the run didn't start from the defined state) |
| host swap grew > 100 MB between before and after | run **flagged ⚠** in the summary (still valid). If ⚠ runs cluster in one condition, that's noted next to the result |

Invalid runs are **kept in raw/, counted in the summary** ("valid n / attempted n" per condition) **and re-run** until each condition has its required number of valid runs. They're never silently dropped. If more than 2 runs in one condition are invalid, stop and investigate before re-running (new incident entry).

## Known unknowns (checked before any experiment)

| Unknown | Check | When |
|---|---|---|
| CPU cost of a shed 503 (middleware + metrics + response). The bands assume a shed request costs much less than the 10 ms of work | Measure cgroup CPU per shed request at a fixed rate with everything forced to shed | Day 1, before any experiment |
| 1× with the real app (middleware, metrics) | Repeat Q3 (3 runs) | Day 1 |
| k6 CPU/memory at about 680 VUs in-cluster | `kubectl top` during a dry run (no results recorded) | Day 2, before E1 |
| Monitoring stack RAM | `kubectl top pods -n monitoring` after install | Day 1 |

If any check changes a number or threshold in this plan, the change goes in its **own commit** (`docs: amend experiments plan – <what>`) with a dated row below giving the measured reason, before any experiment that depends on it runs.

## Reporting rules

Raw k6 JSON and Prometheus range exports are committed under `experiments/results/<exp>/raw/`. Summaries are regenerated by script and must be byte-identical (checked in CI). Every run is reported, including failures and outliers. Excluding a run requires a dated change entry giving the reason (for example swap ⚠), and the excluded run stays in raw/.

## Changes to this plan

| Date | Change | Reason |
|---|---|---|
| 2026-12-12 | **A1.** Grafana is scaled to 0 replicas for every load run (before the reset, back to 1 after the cool-down), in every condition. Prometheus keeps scraping, so no metric source in this plan changes | Grafana is the largest monitoring pod, 460–467 Mi (D6, `checks/monitoring-ram/`), and no metric source reads from it. Host swap used was 3.7–4.4 GB across every checkpoint-3 check, and one check (`one-x`) grew 334.8 MB, which would be flagged ⚠ under the > 100 MB rule (`checks/*/host-memory.txt`). This shows how much RAM Grafana holds, not that Grafana caused the swap growth |
| 2026-12-12 | **A2.** E1's pass threshold stays **ON median ≥ 99.0%**. Recorded before E1: a shed request costs **0.894–1.422 ms** of CPU (median at 90 / 45 / 20 req/s: 0.894 / 1.166 / 1.422 ms). A static model (**an estimate, not an experiment result**) puts one replica at 6× at 276.7m (u 1.11), above the CRITICAL edge (242.5m, u 0.97). There it serves **81.5%** of /checkout, so 99% over the 300 s window needs the one-replica phase to last **≤ 16.2 s** | Known-unknown "CPU cost of a shed 503" (`checks/shed-cost/`, `checks/SUMMARY.md` §1, §3). Lowering the threshold or excluding the scale-out period would flatter the result after seeing the risk, so neither is done. If E1 misses 99%, that is the reported result |
| 2026-12-12 | **A3.** 1× stays **15.0 req/s**. Note only, no change | Re-measured with the real app: 14.62 / 14.65 / 14.72 req/s, median 14.65 = −2.3% vs 15.0, inside the 10% bound (`checks/one-x/`, `SUMMARY.md` §2) |
| 2026-12-12 | **A4.** k6 Job resources: CPU request = limit = **500m** (confirmed); memory request **512Mi**, limit **896Mi**. The runner refuses to start an experiment run if the Job spec differs | Measured with the A6 script at 6× to `/livez` (1,354 VUs, JSON-lines on): memory.peak **417.2 MiB**, CPU **175.2m of 500m** (4.0% throttled), 0 dropped, 90.02 req/s (`checks/k6-capacity-a6/`, `SUMMARY.md` §6b). Limit = 2 × 417.2 = 834.4 MiB, rounded up to the next 128Mi = 896Mi; request = the peak rounded up the same way = 512Mi. Before A6 (735 VUs) the peak was 226.1 MiB (`checks/k6-capacity/`), so VU count drives k6 memory. This replaces "≈ 680 total at 6×" in Fixed setup: the real total is 1,354 VUs (A6) |
| 2026-12-12 | **A5.** Idle in the reset step = **average pod CPU < 25m over a 10 s window**, measured from the pod cgroup (`cpu.stat`), replacing the per-second reading of "< 25m CPU for 10 s" | Under the per-second reading (10 consecutive 1 s windows, each < 25m), idle noise of 4–29m made the ON-LOW reset wait 29 samples (29.3 s) because of two 1 s windows at 26.7m and 29.4m, while OFF and ON took 10 (`checks/runner-reset/`, `SUMMARY.md` §7). An average over 10 s still rejects a pod that is doing work |
| 2026-12-12 | **A6.** (1) **Secondary window:** each route's measure phase runs as two k6 scenarios, t = 60–240 s and t = 240–360 s. Both carry `phase:measure`, so the primary window is unchanged; the second also carries `window:steady`. The secondary-window values come from the k6 summary submetrics `{route:<r>,window:steady}`, not from JSON-lines. Overlap: requests still in flight in the first scenario at t = 240 s finish without the `window:steady` tag, so the boundary blurs by **at most one 5 s timeout**. (2) **Raw data:** E1–E4 commit the per-run k6 summary JSON and the Prometheus range exports under `raw/`. The k6 JSON-lines output is kept locally, and its sha256 is recorded in the results file (D8) | (1) Gives the secondary window straight from k6, with no post-processing step; checked in `checks/k6-capacity-a6/` (steady-window rates 18.01 / 31.51 / 27.01 / 13.51 req/s vs 18 / 31.5 / 27 / 13.5 planned). (2) JSON-lines is 4.5 MB gzip / about 122–125 MB uncompressed per 6× run (`checks/k6-capacity*/k6-json-size.txt`), about 90 MB gzip for E1–E4. With (1), no reported metric needs it (D8) |
| 2026-12-12 | **A7.1** Grafana is at 0 replicas for the **whole campaign**: scaled to 0 before the first run, restored to 1 only after the last run. This replaces A1's "back to 1 after the cool-down" for each run. The runner refuses to start while Grafana isn't at 0, and never scales Grafana itself | If Grafana were restored after every run, it would start (460–467 Mi, D6) between runs, so each reset would follow a Grafana start-up, and the next run's A1 guard would refuse. No metric source reads Grafana (A1), so nothing measured changes |
| 2026-12-12 | **A7.2** E4 pairs are schedule positions (1, 2), (3, 4), …, each one ON and one ON-LOW run. If either run of a pair is INVALID, the **whole pair is re-run** as a new pair appended to `schedule.txt` (committed before it runs). The incomplete pair stays in `raw/` and in the summary, marked not counted. The first 5 complete valid pairs are counted | The plan didn't say what happens to a pair with an invalid run. Re-running only the invalid half would pair runs taken at different times and host states, which is what pairing is meant to avoid |
| 2026-12-12 | **A7.3** E5a covers **every attempted E1 OFF run, valid or not**, and uses the **whole-run** shed increase (warm-up, measure and cool-down: the increase of `shedguard_shed_total` over the run's full Prometheus range, from 0 after the reset, counter resets counted): PASS if it is 0 in every attempted OFF run that has Prometheus shed data. A run without shed data is listed as "no data" and can't pass or fail E5a. E5a stays INCOMPLETE until E1 has its 5 valid OFF runs | A negative control shouldn't lose evidence because a run was invalid for an unrelated reason (for example dropped iterations). OFF must never shed, so a shed in the warm-up fails it too; the measure-window shed count stays the metric for E5b and the per-condition tables |
| 2026-12-12 | **A7.4** `dropped_iterations` (validity rule) is counted in the **measure phase only**, as the sum of `dropped_iterations{scenario:<s>}` over the `measure_<route>` and `steady_<route>` scenarios. `k6/mix.js` adds an always-true threshold per scenario so that k6 reports these submetrics. If any of these submetrics is missing from the summary, the run is INVALID. The whole-run total is reported, never used | Checked with the pinned k6 2.3.0 (`checks/k6-dropped-tags/`): k6 tags `dropped_iterations` with `scenario` only. `dropped_iterations{phase:measure}` read **0** while `{scenario:meas}` read **55** of 110, so a `{phase:measure}` submetric would silently pass every run |
| 2026-12-12 | **A7.5** E3 scale-out time and max Ready replicas (E3, E4) are taken from the pods watch **within t = 60–360 s** (the measure phase). Not reaching 2 Ready replicas within that window counts as ∞. The cool-down is excluded | The plan didn't set a window. A replica that becomes Ready after the load stops can't have protected /checkout during the measure phase, and counting the cool-down would let late scale-outs count as scaled out. In E4, if ON never reaches 2 Ready, the time rule can't mark that pair starved (∞ is not 30 s later than ∞); only the max-Ready rule applies |
| 2026-12-12 | **A7.6** "Run shape" Reset is **`helm uninstall` + `helm install`**: wait until no shop pod is left, then 1 replica Ready, idle (A5), `shedguard_shed_total` = 0. This replaces `helm upgrade --install` | An upgrade keeps the running replicas and the HPA state; with the 300 s scale-down stabilisation, the previous run's replicas would still be there at the next run's start. The uninstall + install reset is what `scripts/reset-condition.sh` does (`checks/runner-reset/`) |
| 2026-12-13 | **A8** All pod-labelled metrics are restricted to the run's own pods (pods watch); validity is recomputed from raw with the current analysis; stored verdicts are kept and shown. Per export: `shed_total`, `requests_total`, `cpu_utilization` and `restarts` keep only the run's pods. `replicas_ready` is not filtered (its `pod` label is the kube-state-metrics exporter pod). The aggregated queries (`shed_increase`, `shed_increase_by_priority`, `requests_increase`, `checkout_p99_window`, and the two `checkout_*_1m` aggregates) have no pod label and cover only the measure window; a foreign app pod with samples in that window is a ⚠ warning. `validity.json` records `analysis_sha`. If a stored `validity.json` differs from the recomputed one, the summariser shows both when the analysis differs, and stops when it is the same | INC-6: the Prometheus export window opens at t0 − 30 s, about 3.5 s before the reset's `helm uninstall`, so it contained the previous run's pod. E5b run-02-on was INVALID because of run-01-on's 5 BULK sheds. In E1's OFF/ON interleaving every OFF run would have carried the preceding ON pod's shed count into E5a |
| 2026-12-13 | **A9** E4 only (both ON and ON-LOW): the t = 60 s start-state validity check is Ready replicas = 1; `shedguard_shed_total` at t = 60 s is recorded and reported, not a validity rule. E1/E5 unchanged | ON-LOW's BULK band starts at u 0.50, inside normal 0.5× warm-up CPU (gauge 0.31–0.49, 1 s peaks higher), so warm-up shedding is that condition's expected behaviour, not a bad start state. Disclosure: amended after run-02-on-low (INVALID under the old rule) was observed; per A8 all runs are recomputed with the current rules |
