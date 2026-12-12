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

**kube-prometheus-stack with trimmed values over plain Prometheus + Grafana manifests, or the full stack**, because the Operator gives a real `ServiceMonitor` workflow (the brief's chart ships one) and keeps upgrades to `helm upgrade`. The full stack, with Alertmanager, node-exporter, about 100 default rules and about 30 dashboards, doesn't fit a 6 GB VM next to the experiments. We keep Operator, Prometheus, Grafana and kube-state-metrics (needed for E3 replica-ready timestamps). We disable Alertmanager, node-exporter, default rules and default dashboards, and set memory requests/limits on every component (`spike/monitoring/values-trimmed.yaml`). `serviceMonitorSelectorNilUsesHelmValues: false` lets our own ServiceMonitor be picked up without the release label. The SLO alert will be a Prometheus rule viewed in the Prometheus/Grafana UI (no Alertmanager routing). **Real RAM use: NOT YET MEASURED.** It didn't fit the Day-0 time box, so it moves to Day 1 before the chart is written, and it gets recorded here.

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
