# ShedGuard

[![ci](https://github.com/Zeeqie/shedguard/actions/workflows/ci.yml/badge.svg)](https://github.com/Zeeqie/shedguard/actions/workflows/ci.yml)

Prioritised load shedding for a small Kubernetes service, tested under overload with
pre-registered experiments. The design follows the outline of Netflix's
[service-level prioritized load shedding](https://netflixtechblog.com/enhancing-netflix-reliability-with-service-level-prioritized-load-shedding-e735e6ce8f7d):
service teams own their prioritisation logic and map requests to priority buckets, and
CPU-based shedding starts only above the autoscaler's CPU target, so the autoscaler still sees
the load.

## Problem

When a service gets more traffic than its pods can serve, every request queues behind every
other one. Latency grows until clients time out, and the requests that matter (a checkout)
fail along with the ones that don't (a recommendation). Autoscaling helps, but new pods take
tens of seconds to become Ready, and a cap on replicas means some overload is never absorbed.

ShedGuard rejects low-priority requests early, with a fast `503` and `Retry-After`, once the
pod's CPU is above the autoscaler's target, so the CPU that is left goes to high-priority
traffic. The questions tested here: does `/checkout` stay available at 6× the load one pod
serves at the target, does the autoscaler still scale out, and what happens if shedding starts
too early?

## Diagram

```mermaid
flowchart LR
  k6["k6 Job (in-cluster)<br/>fixed traffic mix"] --> svc["Service shop"]
  svc --> p1 & p2 & p3
  subgraph pods["Deployment shop (1–3 pods, HPA on CPU)"]
    p1["pod"]
    p2["pod"]
    p3["pod"]
  end
  subgraph pod["inside each pod"]
    mw["ShedGuard middleware"] -->|"should_shed(priority, u)"| pol["policy (pure function)"]
    cpu["CPU sampler<br/>cgroup cpu.stat, 1 s window"] -->|"u = CPU / request"| mw
    mw -->|"served"| h["handler (simulated CPU work)"]
    mw -->|"shed"| r503["503 + Retry-After"]
  end
  p1 -. "/metrics" .-> prom["Prometheus<br/>(range exports per run)"]
  prom --> rule["PrometheusRule<br/>CheckoutSuccessBelowSLO"]
  prom --> graf["Grafana<br/>ShedGuard dashboard"]
  hpa["HPA, target 70% of CPU request"] -. scales .-> pods
```

## Architecture

| Part | Where | What it does |
|---|---|---|
| Shop API | `shedguard/app.py` | FastAPI app. `/checkout`, `/search`, `/recommendations`, `/analytics` each burn the same simulated CPU per request. `/readyz`, `/livez`, `/metrics` do no work |
| Priorities | `shedguard/middleware.py` | By route: `/checkout` CRITICAL, `/search` DEGRADED, `/recommendations` BEST_EFFORT, `/analytics` BULK. A test-only header override exists and is off by default |
| CPU signal | `shedguard/cpu.py` | Reads the pod's cgroup `cpu.stat` every 100 ms and reports u = CPU over the last 1 s ÷ the pod's CPU request. The request comes from the pod spec (downward API), so u uses the same denominator as the HPA |
| Policy | `shedguard/policy.py` | Pure function `should_shed(priority, u, bands)`. Nothing is shed at or below u 0.70 (the HPA target); above it BULK, then BEST_EFFORT from 0.80, DEGRADED from 0.90, CRITICAL last from 0.97 |
| Middleware | `shedguard/middleware.py` | Pure ASGI. Decides before any handler work, so a shed costs little CPU; probes and `/metrics` are never shed |
| Metrics | `shedguard/metrics.py` | `shedguard_requests_total{route,priority,outcome}`, `shedguard_shed_total{priority}`, a latency histogram, the CPU gauge |
| Helm chart | `charts/shop/` | Deployment (request = limit = 250m CPU), probes, Service, HPA (target 70%, 1–3 replicas), ServiceMonitor, the dashboard ConfigMap and the SLO rule (each behind a toggle). One values file per condition: OFF, ON, ON-LOW |
| Dashboard | `charts/shop/dashboards/shedguard.json` | Grafana, loaded by the sidecar from a labelled ConfigMap: requests/s by priority and outcome, shed/s by priority, `/checkout` success over 5m, `/checkout` p99, per-pod u with lines at the HPA target and the CRITICAL band, Ready replicas vs HPA desired |
| SLO alert | `charts/shop/templates/prometheusrule.yaml` | `CheckoutSuccessBelowSLO`: `/checkout` success over 5m below 99% for 2m. Success = answered within 5 s and not shed or 5xx (D12) |
| Monitoring | `monitoring/` | Trimmed kube-prometheus-stack: Prometheus (scrapes `/metrics` via the ServiceMonitor, selects every PrometheusRule), kube-state-metrics, Grafana |
| Load | `k6/mix.js` | Open-model k6 (constant arrival rate), one scenario per route, run as an in-cluster Job |
| Runner | `scripts/run_experiment.py` | Resets the condition, refuses a run that breaks a pre-registered guard, runs k6, exports Prometheus ranges and the pods watch into `raw/` |
| Analysis | `experiments/analysis.py`, `experiments/summarise.py` | Validity and verdicts from `raw/` only; `SUMMARY.md` regenerates byte-identical |

### Dashboard and SLO alert (demo)

Both screenshots come from a **demo** (`scripts/demo.sh off`, then `scripts/demo.sh on`, 60 s
each, no warm-up), not from an experiment run. The 5m success window spans the end of the OFF
demo and the ON demo, so its values are not a measurement of either condition.

![Grafana dashboard during the OFF and ON demos (demo)](docs/img/grafana-dashboard.png)

![CheckoutSuccessBelowSLO firing in Grafana (demo)](docs/img/grafana-alert.png)

Success counts only requests answered within 5 s (the k6 timeout), because in the E1 OFF runs
the server counted every `/checkout` it answered as ok while clients had already timed out
(D12). The alert fired after the OFF demo and again during the ON demo; the second firing's
window still held the OFF demo's tail, so it does not show ON alone. On the E1 raw data the same
measure stays below 99% in the ON runs too (D12), consistent with E1's FAIL.

## Quickstart

Needs Docker (6 GB RAM for Docker Desktop), k3d, Helm and kubectl.

```sh
scripts/cluster-up.sh          # k3d cluster, app image built and imported
scripts/monitoring-up.sh       # Prometheus + Grafana (kube-prometheus-stack)
scripts/deploy-shop.sh on      # the shop with shedding ON (or: off, on-low)
```

Re-derive every number below from the committed raw data, without a cluster:
`python experiments/summarise.py --check`.

![Demo: 6× load with shedding ON, then OFF](docs/demo.gif)

The GIF is a short **demo**, not an experiment: one run of each condition on the local
cluster, recorded with [VHS](https://github.com/charmbracelet/vhs) from `docs/demo.tape`. No
number in this README comes from it.

## Results

### Method

| | |
|---|---|
| Plan | Every hypothesis, metric, threshold and run count was committed in [`experiments/PLAN.md`](experiments/PLAN.md) before the runs. Later changes are dated amendments (A1–A9) with their reasons |
| Load | 1× = the req/s one pod serves at the HPA target. 6× = 90 req/s. Fixed mix: `/checkout` 18, `/search` 31.5, `/recommendations` 27, `/analytics` 13.5 req/s in the 6× case. 60 s warm-up at 0.5×, 300 s measure, 60 s cool-down. k6 does not retry |
| Windows | Primary: the whole measure phase, t = 60–360 s (pass/fail). Steady: t = 240–360 s, after scale-out has finished (reported, never pass/fail) |
| Runs | 5 per condition, conditions interleaved (OFF, ON, OFF, ON, …). Every attempted run is listed in its `SUMMARY.md`. Each counted run is valid under the plan's rules (no dropped k6 iterations, achieved rate ≥ 98% of target, start state checked) |
| Sources | [`e1`](experiments/results/e1/SUMMARY.md), [`e4`](experiments/results/e4/SUMMARY.md), [`e5b`](experiments/results/e5b/SUMMARY.md), [`e5info`](experiments/results/e5info/SUMMARY.md), [`e6`](experiments/results/e6/SUMMARY.md), [`checks`](experiments/checks/SUMMARY.md) |

### Verdicts

Median (min – max) over 5 runs unless stated.

| Exp | Question | Verdict | Result |
|---|---|---|---|
| E1 | Does `/checkout` stay available at 6×? | **FAIL** | ON 89.95% (89.41% – 91.59%) vs OFF 0.41% (0.37% – 0.46%). The rule needed ON median ≥ 99.00% **and** ON min > OFF max: the second part holds, the first does not |
| E2 | Does `/checkout` latency stay low? | **FAIL** | ON p99 729.5 ms (637.9 ms – 1784.8 ms) vs the 250 ms threshold; OFF p99 5011.1 ms (at the 5 s k6 timeout). ON p50 49.5 ms vs OFF 3944.8 ms |
| E3 | Does the autoscaler still scale out with shedding ON? | **PASS** | ON reached 3 Ready replicas in every run, first scale-out after 41.2 s (38.6 s – 45.2 s). OFF: 230.2 s (222.1 s – 275.5 s), never more than 2 Ready |
| E4 | Does shedding below the HPA target starve the autoscaler? | **CONFIRMED** | 5 of 5 pairs starved. ON-LOW (bands moved down 0.20): max Ready 1 in 4 runs, 2 in one (after 283.4 s); ON: 3 in every run |
| E5a | OFF never sheds | **PASS** | Whole-run shed count 0 in all 5 OFF runs |
| E5b | No false shedding at 0.8× | **PASS** | Shed fraction ≤ 0.50% in every run (max 0.48%); `/checkout` 100.00% in every run |
| E5-info | What happens at exactly 1×? | informational | 6.18% – 8.08% of requests shed while the HPA never scaled out (see the dead zone below) |
| E6 | Do the unit tests catch broken policies? | **PASS** | 5 / 5 seeded mutants killed; baseline 207 passed, 0 failed |

E7, the optional EKS run of one E1 configuration, was not run. The pre-flight and cost estimate
are in [DECISIONS.md](DECISIONS.md) D7; every result here is from the local k3d cluster.

### E1–E3: 6× overload, shedding OFF vs ON

![E1 /checkout success per run](docs/img/e1-checkout-success.png)

| 6×, measure window | OFF | ON |
|---|---|---|
| `/checkout` success | 0.41% (0.37% – 0.46%) | 89.95% (89.41% – 91.59%) |
| `/checkout` success, steady window | 0.19% (0.09% – 0.37%) | 96.21% (88.70% – 96.48%) |
| `/checkout` p50 / p99 | 3944.8 ms / 5011.1 ms | 49.5 ms / 729.5 ms |
| `/checkout` p99, steady window | 5019.8 ms | 510.2 ms |
| goodput (all routes) | 0.35 req/s | 45.91 req/s |
| first scale-out to 2 Ready | 230.2 s | 41.2 s |
| max Ready replicas | 2 | 3 |
| container restarts (sum of 5 runs) | 12 | 0 |

Without shedding the service collapsed: almost nothing succeeded, latency sat at the client
timeout, and pods restarted. With shedding the service kept serving about half of all
requests, and most of `/checkout`.

**Shed by priority (E1 ON).** The order held in every run: BULK was shed most, CRITICAL least.

![Share of each priority shed, E1 ON](docs/img/e1-shed-by-priority.png)

| E1 ON, measure window | BULK `/analytics` | BEST_EFFORT `/recommendations` | DEGRADED `/search` | CRITICAL `/checkout` |
|---|---|---|---|---|
| share shed, 5 runs | 95.42% – 96.49% | 72.28% – 75.12% | 30.24% – 35.76% | 8.30% – 10.73% |

**Why E1 and E2 failed.** CRITICAL itself was shed (8.30% – 10.73% of `/checkout`), and that
alone accounts for most of the gap to 99%. The plan recorded this risk before E1 (A2): a
static estimate put one pod at 6× above the CRITICAL edge, serving 81.5% of `/checkout`.
Two things are consistent with the data, neither isolated by an experiment:

- The one-pod phase. The first scale-out took 41.2 s (median) of the 300 s window, and the estimate allowed
  at most 16.2 s for 99.0%.
- Overload after scale-out. 3 replicas at their CPU limit serve less than 6× by design, so
  shedding continues all through the window. Even in the steady window, `/checkout` reached
  96.21%, not 99%; 1 s CPU bursts above u 0.97 would shed CRITICAL in that state too.

The thresholds were not changed after the results.

### E4: shedding below the HPA target starves the autoscaler

![Ready replicas over time, ON vs ON-LOW](docs/img/e4-ready-replicas.png)

| 6×, measure window | ON (from u 0.70) | ON-LOW (from u 0.50) |
|---|---|---|
| max Ready replicas | 3 (3 – 3) | 1 (1 – 2) |
| first scale-out to 2 Ready | 41.7 s | never in 4 runs; 283.4 s in one |
| `/checkout` success | 91.19% (90.49% – 91.78%) | 49.83% (49.09% – 50.71%) |
| goodput | 45.62 req/s | 11.51 req/s |
| shed count | 13236.290 | 23558.285 |

The HPA only adds a replica when utilisation is more than 10% above its 70% target, so above
77%. ON-LOW sheds from u 0.50, holding one pod's CPU below that point. The single pod
then sheds most of the load, and goodput falls to a quarter of ON's. Shedding must start
**above** the autoscaler's target, or it hides the overload from the autoscaler.

### E5: negative controls, and the dead zone at 1×

- **E5a (OFF never sheds):** the whole-run shed count was 0 in all 5 OFF runs of E1.
- **E5b (0.8×, ON):** total shed fraction 0.08% – 0.48% against the 0.50% limit, all of it BULK,
  BEST_EFFORT or DEGRADED. `/checkout` succeeded 100.00% in every run. The margin is thin
  (see Limitations).

**E5-info, the dead zone at exactly 1×.** At 1× the pod sits at the HPA target by definition.
Across the 5 runs, the shedder shed 6.18% – 8.08% of all requests, but the HPA never
scaled out (max Ready 1, desired replicas 1 throughout). In run-05, `/checkout` lost 0.68%.

![Shedder signal vs HPA signal at 1×](docs/img/e5info-signals.png)

| E5-info, measure window (descriptive, not pre-registered) | 5 runs |
|---|---|
| HPA reported utilisation, median per run | 69% – 70% |
| HPA reported utilisation, max per run | 70% – 72% |
| shedder's 1 s gauge, max per run | 82.1% – 98.7% |
| gauge samples above 70% | 40% – 65% |

Between 70% (where shedding starts) and 77% (where the HPA acts) there is a band where load is
shed but no replica is added. This is consistent with the two signals measuring different
things: the shedder reacts to 1 s CPU spikes above 0.70, while the HPA's utilisation is an
average over a longer window that stayed at 70% – 72%. Next steps include a test of this.

### E6: test the tests

Each of 5 seeded mutants was applied to a temporary copy of the code, and the full test suite
was run against it. Every mutant made at least one test fail (KILLED), and the unmodified
baseline passed. The mutants were inverted priority order, threshold off-by-one, CRITICAL shed
first, `Retry-After` missing, and shedding below the HPA target. CI re-runs E6 at the recorded
commit and requires byte-identical results.

### Environment

| | |
|---|---|
| Host | MacBook Air (MacBookAir10,1), Apple M1, 8 cores (perf 4 + eff 4), 8589934592 bytes RAM, macOS 26.5 |
| Docker Desktop | cpus=8 mem_bytes=6210043904; docker 29.7.2 |
| Cluster | k3d v5.9.0, one node, k3s v1.35.5+k3s1, containerd 2.2.3-k3s1; metrics-server v0.8.1 at 15s resolution; HPA controller defaults |
| Tools | kubectl v1.36.1, Helm v4.3.3, kube-prometheus-stack 96.2.1, k6 image `grafana/k6@sha256:2dd4756e…` |
| App image | `sha256:1c18f806…` for every E1–E5 run (fastapi 0.118.0, starlette 0.48.0) |

Every run folder has its own `fingerprint.txt`; each `SUMMARY.md` lists the distinct values.

## Decisions

Each choice, the alternative it beat and why are in [DECISIONS.md](DECISIONS.md). The main ones:

| | Decision |
|---|---|
| D2, D3 | CPU request = limit, so u has a hard ceiling of 1.0; HPA target 70% of the request |
| D4 | 1× measured, not assumed: the req/s one pod serves at the HPA target |
| D5 | k6 runs in-cluster: a port-forward reaches one pod only, which would hide scale-out |
| D6 | Trimmed monitoring stack, so the 6 GB Docker VM has room for the experiments |
| D8 | Raw k6 summaries and Prometheus exports are committed; per-request k6 output is not |
| D9 | The runner refuses a run before it exists rather than discarding it afterwards |
| D10 | CI checks each property separately, with SHA/version/digest pins |
| D11 | README numbers are checked against the committed summaries; charts regenerate byte-identical |
| D12 | The SLO alert's `/checkout` success is bounded by the client timeout, not the server's own count |

## Security

- **Pinning.** GitHub Actions by full commit SHA; CI tools (helm, kubeconform, kind, kubectl,
  gitleaks, trivy) by version and the sha256 of the download; base and node images by digest;
  Python dependencies by `==`, including transitive ones.
- **Least privilege.** Workflow token `contents: read`; checkout without persisted credentials.
  Pods run as non-root with a read-only root filesystem, all capabilities dropped, no
  service-account token.
- **Scans in CI.** pip-audit on both requirements files; gitleaks over the full history, failing
  unless every commit with a diff was scanned; trivy on the built image, failing on any
  CRITICAL with a fixed version. pip-audit found 6 advisories in starlette 0.48.0, fixed by
  moving to fastapi 0.133.0 and starlette 1.3.1 (after the experiments; see Limitations).
- **CI jobs.** Unit tests; summaries, charts and README numbers regenerated and diffed;
  E6 re-run; helm lint and kubeconform for every values file; a kind smoke test; the scans.

## Incidents

Full notes in [docs/incidents.md](docs/incidents.md).

| | What happened |
|---|---|
| INC-1 | Readiness probe failed under overload: probes shared the request queue. Fix: the shedder never sheds probes and decides before handler work |
| INC-2 | Measuring CPU through the overloaded app timed out. Fix: read the cgroup directly |
| INC-3 | k6 Jobs stuck on an image that was not present. Fix: pinned tag, `IfNotPresent`; cause not fully confirmed |
| INC-4 | A new pod shed right after start-up, because its first CPU window included start-up. Fix: a full clean window before Ready |
| INC-5 | Grafana OOMKilled on first install, from an unmeasured memory limit. Fix: limit raised, usage measured |
| INC-6 | A previous run's pod leaked into the next run's Prometheus export. Fix: every per-pod series is restricted to the run's own pods (A8), and all runs were recomputed |

## Limitations

- **Laptop scale, single node.** One k3d node on a MacBook Air, pods of 250m CPU, at most 3
  replicas. The numbers show how the mechanism behaves, not how a production fleet would.
- **k6 on the same machine.** k6 runs in the cluster it loads (D5). In the capacity check at 6×
  against a no-work endpoint (`experiments/checks/k6-capacity-a6/`, checks `SUMMARY.md` §6b) it
  used 175.2m of its 500m CPU limit, throttled 4.0%, with 0 dropped iterations and 90.02 req/s
  achieved. Every counted run achieved at least 98% of its target rate with no
  dropped iterations. k6 still shares the host's CPU and memory with the app pods; host swap
  grew more than 100 MB in some runs (flagged ⚠ in each `SUMMARY.md`), and its effect is not
  measured.
- **CFS noise.** Pods are capped by CFS quota. At about 1× the pod was throttled 12.0% – 18.0%
  of periods while its average CPU stayed under its limit. This is consistent with short
  bursts, which a 1 s CPU window sees as spikes. Per-run spread (for example E1 ON p99
  637.9 ms – 1784.8 ms) is partly this noise.
- **Thin E5b margin, and a recompute.** E5b passed at 0.48% against a 0.50% limit. One E5b run
  (run-02-on) was first recorded INVALID because of INC-6 and is VALID after the A8 fix; all
  runs were recomputed under the same rules, and both verdicts are shown in its `SUMMARY.md`.
- **A9 was amended after a run was seen.** E4's start-state rule was changed after
  run-02-on-low was recorded INVALID under the old rule. The amendment and this disclosure are
  in PLAN.md; all runs were recomputed under the current rule.
- **Pre-bump dependencies.** E1–E5 ran on the app image with fastapi 0.118.0 and starlette
  0.48.0, and E6's test runs used the same pins (its `fingerprint.json`). The security bump came
  after the campaign; E1–E5 were not re-run on the new image. CI re-runs E6 on the new pins,
  byte-identical.
- **Client retries are not tested.** k6 does not retry, so the runs show no retry storm, and
  nothing here shows what clients do with a `503`. The unit tests check that `Retry-After` is
  present on a shed response (E6 kills the mutant that drops it), not that any client honours
  it.
- **The E5-info explanation is not tested.** The dead zone is described from the data; its
  cause is a hypothesis.

## Next steps

| | Idea | How it would be tested |
|---|---|---|
| E8 | Close the dead zone: start BULK at u 0.77 (the HPA's scale-out point), or smooth the CPU signal over a window closer to the HPA's | Pre-register as E8: E5-info's 1× runs plus E1's 6× runs, against the current bands |
| | A CRITICAL reserve, so CRITICAL is never shed while lower priorities still get any CPU | Re-run E1; the pass rule stays ON median ≥ 99.00% |
| | `httpx2` for the test client (starlette 1.x deprecates `httpx` there) | Unit tests and E6 unchanged |
| E7 | One E1 configuration on EKS, in-cluster k6, auto-destroyed after the run (D7) | Same run shape, reported next to the local numbers, not pass/fail |

## License

[MIT](LICENSE).
