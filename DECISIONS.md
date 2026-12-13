# Decisions

Format: **X over Y because …**. Numbers cite `spike/SUMMARY.md` (generated from `spike/raw/`). Spike numbers are exploratory, not experiment results.

## D1 — Docker Desktop 6 GB RAM on an 8 GB host (2026-12-12)

**6 GB (1 GB swap, 8 CPUs) over the 2 GB default or a smaller 4–5 GB** because k3s, kube-prometheus-stack, up to 3 app replicas and an in-cluster load generator have to fit together. The default 1.92 GiB was too small. The catch: macOS keeps about 2 GB, so the host swaps. Host swap was already 2.80 GB used before the cluster existed and about 4.1 GB during the spike. **Mitigation:** every run logs `sysctl vm.swapusage` and `memory_pressure -Q` before and after into its `raw/` folder, and the summariser flags swap growth > 50 MB (⚠). Heavy apps stay closed during runs. Docker reports `MemTotal` = 6210043904 B (see `spike/fingerprint.txt`).

## D2 — Pod CPU request = limit = 250m

**250m over 500m/1000m** because this laptop has to reach 6× the HPA-target load of one replica. In the spike (work_ms=10), one pod reached the 70% HPA target at 15.0 req/s (1×, D4) and saturated at about 20–21 req/s. So 6× = 6 × 15.0 = 90 req/s total. 6× is relative to the HPA target, not to saturation (6 × saturation would be about 120–126 req/s). The highest level tested was 60 req/s, which host k6 drove with ≤7.2% of one core. 90 req/s itself wasn't tested in the spike. **request = limit over request < limit** because with no burst headroom "100% of request" is a hard ceiling, CPU utilisation means one thing, and the HPA and the shedding policy read the same number. The catch: CFS throttling (97–100% of periods throttled once saturated) makes overload very sharp. That's acceptable because overload is what we're studying.

## D3 — HPA target 70% of request (175m)

**70% over 50% or 80–90%** because it leaves 30% headroom for the roughly 15–30 s it takes the HPA to react (metrics-server window plus the 15 s sync), and the shedding bands need room between the target and saturation. At 50% the gap to the target would be too large, and the cluster would scale out on noise. At 80–90% overload would arrive during the scale-up delay, before shedding had any CPU range to act in. The spike shows the knee between 20 req/s (222m, p99 15 ms) and 25 req/s (245m, p99 5 s timeout), so 175m sits well before it.

## D4 — Definition of 1× and 6×

**1× = the req/s at which one replica's cgroup CPU averages 175m (the HPA target)**, measured with the same per-request cost, over "1× = the max one pod can serve" because the HPA is driven by the target, not by saturation. That also matches Netflix's "6× the autoscale volume". **SPIKE 1× = 15.0 req/s** (median of 3 runs, min/max in SUMMARY.md). **6× = 6 × 1×**, a total across all routes with the fixed mix in `experiments/PLAN.md`. Re-check on Day 1 with the real app, because middleware and metrics add CPU per request. If it moves by more than 10%, the plan gets a dated change entry.

## D5 — k6 placement: in-cluster Job

**In-cluster k6 Job (pinned `grafana/k6:2.3.0`, own CPU request/limit 500m) over host k6 via `kubectl port-forward`** because port-forward to a Service tunnels to **a single pod** and does no load balancing. Once the HPA adds replicas, host k6 would keep loading only the first pod, so E1–E4 would be invalid. The skew numbers (SUMMARY.md Q1/Q2) say in-cluster k6 is affordable:

| | host k6 + port-forward | in-cluster k6 |
|---|---|---|
| achieved r/s at 10 / 20 / 60 target | 10.0 / 20.0 / 48.0 | 10.0 / 20.0 / 48.0 |
| p99 ms at 10 / 20 r/s (healthy) | 20.5 / 15.4 | 16.2 / 42.3 |
| load-generator CPU at 60 r/s | k6 7.2% + port-forward 8.0% of a core | k6 pod 67m |
| saturation point | between 20 and 25 r/s | between 20 and 30 r/s |

**The k6 Job's 500m CPU request/limit is a choice, not a measurement.** The spike's k6 Jobs ran unbounded and used 23–67m. Day 2 will verify, before E1, that k6 stays well under 500m at 6× (and isn't throttled). The catch: k6 shares the node's 8 CPUs with the app. At 67m for 60 r/s it's under 1% of node CPU, and its CPU is logged in every run (`kubectl top`), so we can see if it grows. In-cluster is also exactly how E7 runs on EKS, so local and cloud share one method. One anomaly that needs a re-check on Day 1, unexplained for now: at 30 r/s in-cluster, the cgroup counter read 204m while `kubectl top` read 251m (89% throttled).

## D6 — Monitoring: trimmed kube-prometheus-stack (chart 96.2.1)

**kube-prometheus-stack with trimmed values over plain Prometheus + Grafana manifests, or the full stack**, because the Operator gives a real `ServiceMonitor` workflow (the brief's chart ships one) and keeps upgrades to `helm upgrade`. The full stack, with Alertmanager, node-exporter, about 100 default rules and about 30 dashboards, doesn't fit a 6 GB VM next to the experiments. We keep Operator, Prometheus, Grafana and kube-state-metrics (needed for E3 replica-ready timestamps). We disable Alertmanager, node-exporter, default rules and default dashboards, and set memory requests/limits on every component (`monitoring/kube-prometheus-stack-values.yaml`, moved from `spike/monitoring/` on Day 1). `serviceMonitorSelectorNilUsesHelmValues: false` lets our own ServiceMonitor be picked up without the release label. The SLO alert will be a Prometheus rule viewed in the Prometheus/Grafana UI (no Alertmanager routing). **Real RAM use (Day 1, measured):** `kubectl top pods -n monitoring`, 3 samples 30 s apart after a 120 s settle with no restarts (`experiments/checks/monitoring-ram/`, shop installed and idle):

| Pod | sample 1 / 2 / 3 | limit |
|---|---|---|
| Grafana (pod) | 467 / 467 / 460 Mi | per container |
| — `grafana` container | 312 / 312 / 305 Mi | 512Mi |
| — 2 sidecars (`grafana-sc-*`) | 77 + 77 Mi each sample | none set |
| Prometheus | 360 / 362 / 363 Mi | 768Mi |
| Operator | 63 / 61 / 62 Mi | 128Mi |
| kube-state-metrics | 47 / 48 / 48 Mi | 64Mi |

`kubectl top nodes` after the samples: 2596Mi (43%) for the whole node. **Grafana's limit was raised from 256Mi to 512Mi** after it was OOMKilled on startup (INC-5); the 256Mi value had never been exercised. kube-state-metrics runs at 73–75% of its limit, so it's the next one to watch.

**Limits changed after this measurement (Day 1):** Grafana sidecars get request 96Mi / limit 128Mi (they had none, at 77Mi used) and kube-state-metrics' limit goes 64Mi → 128Mi, so no limited monitoring container runs close to its OOM ceiling. **One exception:** Prometheus's `config-reloader` sidecar still has no memory limit (36Mi in use, `settle-after-limits.txt`); it's left at the chart default. Usage is unchanged, so the table above stands; 0 restarts after the change (`experiments/checks/monitoring-ram/settle-after-limits.txt`).

## D7 — EKS (E7) go/no-go: CONDITIONAL GO

**Conditional GO over NO-GO**, because the read-only pre-flight (`spike/aws-preflight.md`, Results 2026-12-12) shows:
- the account is on the FREE plan, status ACTIVE, with $159.97 in credits until 2027-04-23;
- EKS is listed among the services included in the Free Tier;
- a $5/month gross-cost budget already exists;
- the estimated cost of one 2 h session is $0.75 / RM3.13, excluding EBS (not yet priced), which is well under the RM10 cap.

**Final GO is decided at the E7 pre-flight, and only if all of these hold:**

| Condition | Why |
|---|---|
| A **$2 budget alert** scoped to the run, in place before `terraform apply` | catches a leak within the session, far below the RM10 cap |
| An **auto-destroy timer** (≤ 2 h), started before `apply` and independent of the laptop session | a forgotten cluster is the main cost risk |
| **No NAT gateway, no LoadBalancer Services** (public subnets for nodes; port-forward / in-cluster k6) | these are the lines that bill per hour regardless of load |
| **Node type chosen** and recorded, with the reason | see below |
| EBS gp3 priced, and the total re-checked against RM10 | the only unpriced line |
| Destroy verified empty: EKS, EC2, EBS, ELB, NAT, ENIs, CloudWatch log groups | brief requirement |

**Node type, open:** t3.medium (x86, $0.0528/h) or t4g.medium (Arm, $0.0424/h).
- **t3 burst noise:** t3 runs at a 20% per-vCPU baseline and bursts on credits. In the default unlimited mode, bursting costs $0.05/vCPU-h (counted in the worst case). Either way, CPU behaviour depends on credit state, which adds noise to a CPU-threshold experiment, and this goes in the E7 results.
- **Architecture:** the local app image is linux/arm64 (built on Apple M1, see the build provenance in `spike/fingerprint.txt`). t4g runs it unchanged. t3 needs an amd64 or multi-arch build.

## D8 — Raw data: k6 summary JSON and Prometheus exports committed; JSON-lines kept local (2026-12-12)

**Committed per run (E1–E4):** the k6 summary JSON (about 9 KB) and the Prometheus range exports, under `experiments/results/<exp>/raw/`. **Kept local:** the k6 JSON-lines output (`--out json`, gzip). Its sha256 and byte size go in the run's results file.

| | Commit JSON-lines | Keep local + sha256 (chosen) |
|---|---|---|
| Size | 4.5 MB gzip per 6× run, about 90 MB for E1–E4 (`checks/k6-capacity*/k6-json-size.txt`) | about 9 KB summary per run, plus the exports |
| Every reported number regenerates from the repo | yes | yes: every metric source in PLAN.md is a k6 summary field (the secondary window too, after A6) or a PromQL export |
| Per-request re-analysis by a reader | yes | no. Only from the local copy, which the sha256 lets anyone check if it is shared later |
| Repo clone and CI | heavier on every clone | unchanged |

**Why:** after A6, no PLAN metric needs per-request data, so committing it would add about 90 MB for re-analysis nobody has asked for. Git LFS would add a dependency and a quota to a public repo. **Cost:** a reader can't re-cut the latency data into a new window from the repo alone. **Exception:** the two k6 capacity checks already committed their gzip (`checks/k6-capacity/`, `checks/k6-capacity-a6/`); they stay as they are, and nothing is rewritten.


## D9 — Experiment runner: guards before anything is recorded (2026-12-12)

**One Python runner (`scripts/run_experiment.py`, wrapper `scripts/run-experiment.sh`) that refuses a run before it exists, over a shell script that checks things as it goes,** because a run folder is never deleted (PLAN.md "Reporting rules"). So everything that can disqualify a run has to be checked before its folder is created.

| Choice | Over | Because |
|---|---|---|
| Reset output goes to `experiments/local/staging/`; it's moved into `results/` only after the live k6 Job **and** its pod pass A4 | writing into `results/` from the start | a refused attempt isn't a run and must leave nothing in `results/` |
| k6 Job created with `suspend: true`, read back, then unsuspended | create, then check | no k6 pod (no load) exists until the live spec has been checked against A4 |
| Git clean check excludes only the experiment's own `raw/` and `SUMMARY.md` (the fingerprint names the exclusion) | whole tree clean | otherwise run 2 is refused because run 1's raw data isn't committed yet. Code, chart, values, k6 script and schedule must still be committed unchanged |
| `--smoke` may run an uncommitted `k6/mix.js` (like the dirty tree); `run.json` records `mix_js_sha256` and `mix_js_committed` for every run | the same hard guard as experiment runs | a smoke checks the runner itself, often before the script it runs is committed; pre-registered runs still refuse any uncommitted `mix.js` |
| Run order from a committed `schedule.txt`, one condition per line; a re-run is a new line, committed before it runs | free order | interleaving (PLAN.md) can't drift, and re-runs are visible in history |
| Verdicts and validity in one pure module (`experiments/analysis.py`) used by both the runner (`validity.json`) and the summariser (recomputes, and stops if a stored `validity.json` differs) | separate logic | one definition of each PLAN rule, unit-tested with synthetic raw folders |
| Success rates as exact fractions (k6 `passes` / `passes + fails`) | k6's float `rate` | "≥ 99.0%" and "= 100%" are compared exactly |
| k6 start (t = 0) = the earliest request start in the JSON-lines output; cross-check = container `finishedAt` − `testRunDurationMs` (1 s resolution) | container `startedAt` | k6 spends seconds initialising VUs after the container starts; `vus` points are emitted during that time, so they aren't used |
| Pods-watch events are host-timestamped and converted to VM clock with the measured offset (best of 3 `docker exec date` round trips, start and end) | kubelet `lastTransitionTime` (1 s, kept as a field) | sub-second receipt times for E3; Prometheus `replicas_ready` (5 s) is reported next to it as a cross-check |


## D10 — CI: what each job proves, and how its pins are checked (2026-12-13)

**Six jobs on `pull_request` and push to `main`, each with `contents: read` only,** so a failure names one property instead of "CI is red".

| Choice | Over | Because |
|---|---|---|
| Tools installed by `scripts/ci-install-tool.sh` (version + sha256 of the linux-amd64 download, each sha256 checked against the publisher's checksum file when pinned) | marketplace setup actions, or the runner's preinstalled tools | the runner image changes under us; a setup action would be one more SHA to trust per tool |
| E6 is re-run at the `git_sha` in the committed `raw/fingerprint.json` (`run_e6.py --ref --out`) and diffed byte-for-byte (fingerprint: `git_sha` only) | re-running at HEAD | any later test changes the counts (this branch adds tests: 207 → 212 passed), so a HEAD re-run can't be compared with the recorded raw |
| gitleaks `--log-opts="--all -m"`, and the scanned count must equal the commits that have a diff | the default log | without `-m` merges aren't diffed (31 of 37 scanned here: 5 merges and the empty initial commit); with `-m` 36 of 36 commits with a diff are scanned. The empty initial commit has nothing to scan |
| `summarise.py --check` treats a results folder with no runs as "not started" (a stale `SUMMARY.md` there still fails) | failing it | schedules are committed before their runs (pre-registration), so CI would fail between the two commits |
| Smoke on kind: values-on, HPA off, no ServiceMonitor, `pullPolicy: Never` | the full monitoring stack | the job checks that the image starts and serves; kind has no Prometheus CRDs, and the experiments ran on k3d with the full stack |
| Banned-word list in the repository variable `BANNED_WORDS_RE`, only `file:count` printed | the list in the workflow | the list is itself made of the words it bans; a missing variable fails the job |

E1–E6 ran on the pre-bump image (fingerprinted image IDs); the bump came after the campaign.


## D11 — README numbers and charts are generated or checked, never typed (2026-12-13)

| Choice | Over | Because |
|---|---|---|
| `scripts/check_readme_numbers.py`: every number in README.md must appear verbatim in a committed `SUMMARY.md` or in `experiments/PLAN.md`; exact match, so a rounded value fails | reviewing numbers by eye | a typo or a rounded figure in a public README is a wrong result. PLAN.md is a source only for the pre-registered constants (band edges, thresholds); results come from the summaries |
| Charts written by `scripts/make_charts.py` with its own PNG encoder (RGB, no metadata, stdlib zlib) | `savefig` PNGs | rendered pixels were identical on macOS arm64 and Linux amd64, but Pillow's PNG bytes were not (its arm64 wheel bundles zlib-ng). Stock zlib 1.2.12, 1.3 and 1.3.1 gave identical bytes, so CI can require byte-identical charts |
| New summary tables (shed by priority for E1/E4; HPA vs shedder signal for E5-info) are labelled descriptive and carry no verdict | adding verdicts | they were added after the results, so they describe; they don't test |
| The GIF is a labelled demo (`scripts/demo.sh`, `docs/demo.tape`), not an experiment, and no README number comes from it | recording an experiment run | a 60 s run with no warm-up and probes through one port-forward does not follow the plan's run shape |


## D12 — Dashboard and SLO alert: /checkout success is latency-bounded (2026-12-14)

| Choice | Over | Because |
|---|---|---|
| SLI = `/checkout` requests answered within 5 s (histogram bucket `le="5.0"`) minus those shed or 5xx, ÷ all `/checkout` requests, over 5m (recording rule `shop:checkout_success:ratio_rate5m`) | server-side `outcome="ok"` ÷ total | in every E1 OFF run the server counted 1.000 of `/checkout` responses as ok while k6 saw a median of 0.41% success: requests the client gave up on are still served later and counted ok. The bucket bound catches that. 5 s is the k6 request timeout |
| Alert `CheckoutSuccessBelowSLO`: SLI < 0.99 for 2m | a burn-rate alert | one objective and one window are enough to show the path from metric to alert; multi-window burn rates need a longer history than a 6 h retention demo |
| Rule and dashboard live in the shop chart, each behind a toggle (`prometheusRule.enabled`, `grafanaDashboard.enabled`) | separate manifests | they are versioned with the metrics they read; kind (CI smoke) has no Prometheus CRDs, so the rule is switched off there |
| Prometheus selects every rule: `ruleSelector: {}`, `ruleNamespaceSelector: {}` written out in the monitoring values | relying on `ruleSelectorNilUsesHelmValues: false` alone | the selection no longer depends on a chart default |
| kubeconform for the rule against a schema generated from the 96.2.1 PrometheusRule CRD (`scripts/crd-to-jsonschema.py`; the ServiceMonitor schema regenerated byte-identical with the same method) | skipping custom resources | a misspelled field (`forr:`) is rejected |

Check against E1 raw data (approximate: weighted over the 1m bucket-rate export in the measure
window; descriptive, not pre-registered): SLI 0.062–0.105 in the OFF runs and 0.893–0.917 in
the ON runs, so the alert would fire in both conditions at 6×. That matches E1's FAIL (ON median
below 99.00%). The live check (rule loaded, alert firing in an OFF and an ON demo) is a demo,
not an experiment. Limits: the SLI counts shed and 5xx responses as within 5 s (a shed is fast;
a 5xx slower than 5 s would be subtracted twice, clamped at 0), and time spent queued before
the app reads a request is not in the histogram.


## D13 — Merge-commit author email: history kept (2026-12-14)

PR merge commits #1–#7 carry the account's primary email; history not rewritten because commit SHAs are recorded in fingerprints and E6 reproduction; email set private from PR #8 on.
