"""Verdicts, validity and SUMMARY.md regeneration from synthetic raw runs (no cluster)."""

from __future__ import annotations

import json
import math

import pytest

from experiments import analysis as A
from experiments import summarise as S
from tests.fixtures_runs import T0, make_run


def e1(tmp_path, on: list[dict], off: list[dict]):
    """E1 runs interleaved OFF, ON, OFF, ON ... with per-run overrides."""
    raw = tmp_path / "e1" / "raw"
    idx = 1
    for a, b in zip(off, on):
        make_run(raw, idx, "off", **a)
        make_run(raw, idx + 1, "on", **b)
        idx += 2
    for extra in off[len(on):]:
        make_run(raw, idx, "off", **extra)
        idx += 1
    for extra in on[len(off):]:
        make_run(raw, idx, "on", **extra)
        idx += 1
    return A.load_runs(raw)


OFF_BAD = {"passes": 500, "fails": 500, "p99": 5000.0, "ready_at": (25.0, 45.0)}
ON_GOOD = {"passes": 1000, "fails": 0, "p99": 40.0, "ready_at": (20.0, 40.0)}


# ---------- E1 ----------

def test_e1_pass(tmp_path):
    runs = e1(tmp_path, [ON_GOOD] * 5, [OFF_BAD] * 5)
    assert A.verdict_e1(runs)[0] == "PASS"


def test_e1_median_exactly_99_percent_passes(tmp_path):
    on = [{"passes": 990, "fails": 10}] * 3 + [{"passes": 1000, "fails": 0}] * 2
    runs = e1(tmp_path, on, [OFF_BAD] * 5)
    assert A.median([r.m["checkout_success"] for r in A.counted(runs, "on", 5)]) == A.E1_SUCCESS_MIN
    assert A.verdict_e1(runs)[0] == "PASS"


def test_e1_median_just_below_99_fails(tmp_path):
    on = [{"passes": 989, "fails": 11}] * 3 + [{"passes": 1000, "fails": 0}] * 2
    assert A.verdict_e1(e1(tmp_path, on, [OFF_BAD] * 5))[0] == "FAIL"


def test_e1_on_min_equal_off_max_fails(tmp_path):
    # ON median 100%, but ON min (99.5%) == OFF max (99.5%): "ON min > OFF max" is strict.
    on = [{"passes": 995, "fails": 5}] + [ON_GOOD] * 4
    off = [{"passes": 995, "fails": 5}] + [OFF_BAD] * 4
    verdict, why = A.verdict_e1(e1(tmp_path, on, off))
    assert verdict == "FAIL"
    assert "ON min 99.50% > OFF max 99.50%: no" in why


def test_test_the_tests_failing_e1_fixture_gives_fail_not_error(tmp_path):
    # ON no better than OFF: must render FAIL in SUMMARY.md, not raise.
    runs = e1(tmp_path, [{"passes": 900, "fails": 100}] * 5, [{"passes": 900, "fails": 100}] * 5)
    assert A.verdict_e1(runs)[0] == "FAIL"
    text = S.summarise("e1", tmp_path)
    assert "| E1 | **FAIL** |" in text


# ---------- validity, INVALID exclusion, INCOMPLETE, ⚠ ----------

def test_invalid_run_counted_but_excluded_from_medians(tmp_path):
    on = [ON_GOOD] * 5 + [{"passes": 0, "fails": 1000, "dropped": 3}]
    runs = e1(tmp_path, on, [OFF_BAD] * 5)
    bad = [r for r in runs if not r.valid]
    assert len(bad) == 1 and bad[0].reasons == ["dropped_iterations (measure phase) 3 > 0"]
    assert all(r.valid for r in A.counted(runs, "on", 5))
    assert A.verdict_e1(runs)[0] == "PASS"
    text = S.summarise("e1", tmp_path)
    assert "| on | 5 / 6 | 100.00% (100.00% – 100.00%) |" in text
    assert "| run-11-on | INVALID | dropped_iterations (measure phase) 3 > 0 |" in text


def test_invalid_run_breaks_order_but_first_five_valid_count(tmp_path):
    # Invalid run first, then 5 valid ON: counted = the 5 valid ones, in run order.
    on = [{"dropped": 1}] + [ON_GOOD] * 5
    runs = e1(tmp_path, on, [OFF_BAD] * 5)
    assert [r.index for r in A.counted(runs, "on", 5)] == [4, 6, 8, 10, 11]


def test_too_few_valid_runs_is_incomplete_no_verdict(tmp_path):
    on = [ON_GOOD] * 4 + [{"reqs": 100}]  # last one INVALID: achieved rate far below 98%
    runs = e1(tmp_path, on, [OFF_BAD] * 5)
    for fn in (A.verdict_e1, A.verdict_e2, A.verdict_e3):
        verdict, why = fn(runs)
        assert verdict == "INCOMPLETE (valid runs: on 4/5)" and why == ""
    assert A.verdict_e5a(runs)[0] == "PASS"  # E5a uses OFF only, which is complete
    text = S.summarise("e1", tmp_path)
    assert "| E1 | **INCOMPLETE (valid runs: on 4/5)** | — |" in text
    assert "PASS |" not in text.split("## Verdicts")[1].split("| E5a")[0]


def test_swap_warning_shown_and_run_stays_valid(tmp_path):
    on = [dict(ON_GOOD, swap=(3700.0, 3850.5))] + [ON_GOOD] * 4
    runs = e1(tmp_path, on, [OFF_BAD] * 5)
    r = next(r for r in runs if r.warnings)
    assert r.valid and r.warnings == ["swap grew 150.5 MB"]
    text = S.summarise("e1", tmp_path)
    assert "⚠ swap grew 150.5 MB" in text
    assert "| on | 5 / 5 |" in text and "| 1 |\n" in text  # 1 ⚠ run in the ON row


def test_swap_growth_exactly_100_mb_not_flagged(tmp_path):
    d = make_run(tmp_path / "raw", 1, "on", swap=(3700.0, 3800.0))
    assert A.read_run(d).warnings == []


@pytest.mark.parametrize("reqs,valid", [(26460, True), (26459, False)])  # 98% of 90 req/s x 300 s = 26460
def test_achieved_rate_98_percent_edge(tmp_path, reqs, valid):
    d = make_run(tmp_path / "raw", 1, "on", reqs=reqs)
    assert A.read_run(d).valid is valid


def test_replicas_above_one_at_t60_invalid(tmp_path):
    d = make_run(tmp_path / "raw", 1, "on", ready_at=(-5.0, 40.0))
    r = A.read_run(d)
    assert not r.valid
    assert "Ready replicas 2 > 1 at t = 60 s (pods watch)" in r.reasons
    assert "Ready replicas 2 > 1 at t = 60 s (Prometheus)" in r.reasons


def test_shed_before_measure_invalid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", shed_at_60=1.0))
    assert not r.valid and r.reasons == ["shed_total 1 > 0 at t = 60 s"]


def test_k6_error_exit_invalid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", k6_exit=107))
    assert not r.valid and r.reasons == ["k6 exit code 107"]


def test_k6_exit_code_not_recorded_is_invalid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", k6_exit=None))
    assert not r.valid and r.reasons == ["k6 exit code not recorded"]


def test_dropped_in_warmup_only_stays_valid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", dropped_warmup=4))
    assert r.valid
    assert r.m["dropped_iterations"] == 0 and r.m["dropped_iterations_total"] == 4


def test_dropped_in_steady_scenario_counts_as_measure(tmp_path):
    d = make_run(tmp_path / "raw", 1, "on", write_validity=False)
    p = d / "k6-summary.json"
    doc = json.loads(p.read_text())
    doc["metrics"]["dropped_iterations{scenario:steady_search}"]["values"]["count"] = 2
    p.write_text(json.dumps(doc))
    r = A.read_run(d)
    assert not r.valid and r.reasons == ["dropped_iterations (measure phase) 2 > 0"]


def test_missing_per_scenario_dropped_submetric_is_invalid(tmp_path):
    # e.g. a summary from a k6 script without the per-scenario thresholds: no silent 0
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", drop_submetrics=False))
    assert not r.valid
    assert r.reasons[0].startswith("dropped_iterations{scenario:...} missing from k6 summary: measure_checkout")


def test_missing_file_is_invalid_not_error(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", omit=("k6-summary.json",), write_validity=False))
    assert not r.valid and r.reasons == ["incomplete: missing k6-summary.json"]


def test_stored_validity_mismatch_same_analysis_stops_the_summariser(tmp_path):
    d = make_run(tmp_path / "e1" / "raw", 1, "on")
    (d / "validity.json").write_text(json.dumps({"verdict": "INVALID", "analysis_sha": A.ANALYSIS_SHA}))
    with pytest.raises(SystemExit, match="validity.json differs .* same analysis"):
        S.summarise("e1", tmp_path)


@pytest.mark.parametrize("sha", [None, "0" * 64])
def test_stored_validity_from_other_analysis_is_shown_not_halted(tmp_path, sha):
    # A8: e.g. written before analysis_sha existed (None) or by an older analysis.
    d = make_run(tmp_path / "e1" / "raw", 1, "on")
    stored = {"run": d.name, "verdict": "INVALID", "reasons": ["shed_total 5 > 0 at t = 60 s"]}
    if sha:
        stored["analysis_sha"] = sha
    before = json.dumps(stored)
    (d / "validity.json").write_text(before)
    text = S.summarise("e1", tmp_path)
    section = text.split("## Stored validity differs from the recomputed one (A8)")[1].split("## Environment")[0]
    want_sha = "`000000000000`" if sha else "not recorded"
    assert f"| run-01-on | INVALID (shed_total 5 > 0 at t = 60 s) | VALID | {want_sha} |" in section
    assert "| run-01-on | valid, counted |" in text  # tables follow the recomputed verdict
    assert (d / "validity.json").read_text() == before  # raw files are never edited


def test_summary_unchanged_by_unrelated_analysis_edit(tmp_path, monkeypatch):
    # The A8 section must not depend on the current analysis hash: an edit to analysis.py
    # that changes no result (here a comment) must leave SUMMARY.md byte-identical.
    d = make_run(tmp_path / "e1" / "raw", 1, "on")
    (d / "validity.json").write_text(json.dumps({"run": d.name, "verdict": "INVALID", "reasons": ["x"],
                                                 "analysis_sha": "0" * 64}))
    before = S.summarise("e1", tmp_path)
    assert "Stored validity differs" in before
    edited = A.Path(A.__file__).read_bytes() + b"\n# unrelated comment\n"
    monkeypatch.setattr(A, "ANALYSIS_SHA", A.hashlib.sha256(edited).hexdigest())
    assert S.summarise("e1", tmp_path) == before


def test_matching_stored_validity_shows_no_a8_section(tmp_path):
    make_run(tmp_path / "e1" / "raw", 1, "on")
    assert "Stored validity differs" not in S.summarise("e1", tmp_path)


def test_validity_record_carries_analysis_sha(tmp_path):
    d = make_run(tmp_path / "e1" / "raw", 1, "on")
    assert json.loads((d / "validity.json").read_text())["analysis_sha"] == A.ANALYSIS_SHA


# ---------- A8: stale series from the previous run's pod (INC-6) ----------

def test_stale_series_from_previous_pod_not_counted(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 2, "on", level="0.8", ready_at=(), stale={"shop-prev": 5.0}))
    assert r.valid, r.reasons
    assert r.m["shed_at_60"] == 0 and r.m["shed_whole_run"] == 0 and r.m["shed_counter_delta"] == 0
    assert r.m["excluded_pods"] == ["shop-prev"] and r.warnings == []


def test_own_pod_shedding_still_counts_with_stale_series_present(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 2, "on", shed_at_60=2.0, shed=7.0, stale={"shop-prev": 5.0}))
    assert r.m["shed_at_60"] == 2 and r.m["shed_whole_run"] == 9 and r.m["shed_counter_delta"] == 7
    assert not r.valid and r.reasons == ["shed_total 2 > 0 at t = 60 s"]


def test_foreign_pod_in_measure_window_is_flagged(tmp_path):
    d = make_run(tmp_path / "raw", 1, "on", write_validity=False)
    p = d / "prom" / "shed_total.json"
    doc = json.loads(p.read_text())
    doc["data"]["result"].append({"metric": {"pod": "ghost", "priority": "bulk"},
                                  "values": [[T0 + A.WARMUP_S + 5, "0"]]})
    p.write_text(json.dumps(doc))
    r = A.read_run(d)
    assert r.warnings == ["pods not in this run have Prometheus samples in the measure window: ghost"]


def test_exporter_and_k6_pods_are_not_stale(tmp_path):
    # replicas_ready's pod label is the kube-state-metrics pod: it must stay; the k6 pod in the
    # restarts export is dropped but isn't a stale app pod (no warning, not in excluded_pods).
    r = A.read_run(make_run(tmp_path / "raw", 1, "on"))
    assert r.valid and r.m["ready_at_60_prom"] == 1 and r.warnings == [] and r.m["excluded_pods"] == []


def test_every_recorded_export_is_classified():
    # A8: each export the runner writes has an explicit pod-label rule (committed smoke run).
    q = json.loads((A.Path(__file__).resolve().parents[1] / "experiments/checks/runner-smoke/run-02-on/prom/queries.json")
                   .read_text())
    classified = set(A.APP_POD_EXPORTS) | set(A.SUBJECT_POD_EXPORTS) | set(A.UNFILTERED_EXPORTS)
    assert set(q) == classified


def test_series_without_pod_label_are_kept():
    doc = {"status": "success", "data": {"result": [{"metric": {"deployment": "shop"}, "values": []},
                                                    {"metric": {"pod": "x"}, "values": []}]}}
    kept, dropped = A.restrict_to_pods(doc, {"y"})
    assert [s["metric"] for s in kept["data"]["result"]] == [{"deployment": "shop"}]
    assert [s["metric"] for s in dropped] == [{"pod": "x"}]


def test_e5a_passes_when_only_the_previous_on_pod_shed(tmp_path):
    # E1 interleaving OFF, ON, OFF, ...: every OFF run after an ON run sees that ON pod's shed
    # count in its first export samples. OFF itself never shed -> E5a PASS, every run valid.
    raw = tmp_path / "e1" / "raw"
    for k in range(5):
        make_run(raw, 2 * k + 1, "off", stale={"shop-on-prev": 40.0} if k else None, **OFF_BAD)
        make_run(raw, 2 * k + 2, "on", shed=40.0, **ON_GOOD)
    runs = A.load_runs(raw)
    assert all(r.valid for r in runs), [r.reasons for r in runs if not r.valid]
    verdict, why = A.verdict_e5a(runs)
    assert verdict == "PASS" and "(0, 0, 0, 0, 0)" in why


# ---------- E2, E3 ----------

def test_e2_p99_exactly_250_passes(tmp_path):
    runs = e1(tmp_path, [dict(ON_GOOD, p99=250.0)] * 5, [OFF_BAD] * 5)
    assert A.verdict_e2(runs)[0] == "PASS"


def test_e2_tie_with_off_median_fails(tmp_path):
    runs = e1(tmp_path, [dict(ON_GOOD, p99=200.0)] * 5, [dict(OFF_BAD, p99=200.0)] * 5)
    verdict, why = A.verdict_e2(runs)
    assert verdict == "FAIL" and "< OFF median p99 200.0 ms: no" in why


def test_e3_on_exactly_15_s_slower_passes(tmp_path):
    runs = e1(tmp_path, [dict(ON_GOOD, ready_at=(40.0, 60.0))] * 5, [dict(OFF_BAD, ready_at=(25.0, 45.0))] * 5)
    assert A.verdict_e3(runs)[0] == "PASS"


def test_e3_on_more_than_15_s_slower_fails(tmp_path):
    runs = e1(tmp_path, [dict(ON_GOOD, ready_at=(40.5, 60.0))] * 5, [dict(OFF_BAD, ready_at=(25.0, 45.0))] * 5)
    assert A.verdict_e3(runs)[0] == "FAIL"


def test_e3_one_on_run_not_reaching_max_replicas_fails(tmp_path):
    on = [dict(ON_GOOD, ready_at=(20.0,))] + [ON_GOOD] * 4
    verdict, why = A.verdict_e3(e1(tmp_path, on, [OFF_BAD] * 5))
    assert verdict == "FAIL" and "every run: no" in why


def test_scale_out_never_is_infinite(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", ready_at=()))
    assert r.m["scale_out_s"] == math.inf and r.m["max_ready"] == 1
    assert r.m["scale_out_prom_s"] == math.inf


# ---------- E5a ----------

def test_e5a_pass_when_no_shedding(tmp_path):
    assert A.verdict_e5a(e1(tmp_path, [ON_GOOD] * 5, [OFF_BAD] * 5))[0] == "PASS"


def test_e5a_counts_invalid_off_runs(tmp_path):
    # A7: an INVALID OFF run (here: dropped iterations) that shed still fails E5a.
    off = [OFF_BAD] * 5 + [dict(OFF_BAD, dropped=1, shed=2.0)]
    runs = e1(tmp_path, [ON_GOOD] * 5, off)
    verdict, why = A.verdict_e5a(runs)
    assert verdict == "FAIL" and "(6 with data)" in why and "(0, 0, 0, 0, 0, 2)" in why


def test_e5a_run_without_shed_data_is_listed_not_judged(tmp_path):
    off = [OFF_BAD] * 5 + [dict(OFF_BAD, omit=("prom/shed_increase.json",), write_validity=False)]
    verdict, why = A.verdict_e5a(e1(tmp_path, [ON_GOOD] * 5, off))
    assert verdict == "PASS" and "(5 with data)" in why and "no data: run-11-off" in why


def test_e5a_off_shedding_only_in_warmup_fails(tmp_path):
    # A7.3: E5a reads the whole run. 3 sheds before t = 60 s, none in the measure window:
    # the PLAN measure-window count is 0, but OFF must never shed.
    off = [OFF_BAD] * 5 + [dict(OFF_BAD, shed_at_60=3.0, shed=0.0)]
    runs = e1(tmp_path, [ON_GOOD] * 5, off)
    assert runs[-1].m["shed_count"] == 0 and runs[-1].m["shed_whole_run"] == 3.0
    assert not runs[-1].valid  # also invalid (shed_total > 0 at t = 60 s), still judged
    verdict, why = A.verdict_e5a(runs)
    assert verdict == "FAIL" and "(0, 0, 0, 0, 0, 3)" in why


def test_whole_run_shed_counts_through_a_counter_reset():
    doc = {"status": "success", "data": {"result": [
        {"metric": {"pod": "a"}, "values": [[1, "0"], [2, "4"], [3, "1"], [4, "2"]]},
        {"metric": {"pod": "b"}, "values": [[3, "5"]]}]}}
    assert A.prom_counter_whole_run(doc) == 4 + 1 + 1 + 5


def test_test_the_tests_e5a_shed_one_fails(tmp_path):
    off = [dict(OFF_BAD, shed=1.0)] + [OFF_BAD] * 4
    runs = e1(tmp_path, [ON_GOOD] * 5, off)
    verdict, why = A.verdict_e5a(runs)
    assert verdict == "FAIL" and "(5 with data)" in why and "(1, 0, 0, 0, 0)" in why
    assert "| E5a | **FAIL** |" in S.summarise("e1", tmp_path)


# ---------- E4 (per-pair rule) ----------

def e4(tmp_path, low_ready: list[tuple], on_ready=(20.0, 40.0), invalid: set[int] = frozenset()):
    raw = tmp_path / "e4" / "raw"
    for k, lr in enumerate(low_ready):
        make_run(raw, 2 * k + 1, "on", ready_at=on_ready, dropped=1 if 2 * k + 1 in invalid else 0)
        make_run(raw, 2 * k + 2, "on-low", ready_at=lr, dropped=1 if 2 * k + 2 in invalid else 0)
    return A.load_runs(raw)


STARVED = (25.0,)          # max Ready 2 < 3
NOT_STARVED = (20.0, 40.0)  # same as ON


@pytest.mark.parametrize("n_starved,verdict", [(5, "CONFIRMED"), (4, "CONFIRMED"), (3, "INCONCLUSIVE"),
                                               (2, "INCONCLUSIVE"), (1, "REFUTED"), (0, "REFUTED")])
def test_e4_verdict_by_starved_pair_count(tmp_path, n_starved, verdict):
    runs = e4(tmp_path, [STARVED] * n_starved + [NOT_STARVED] * (5 - n_starved))
    v, why = A.verdict_e4(runs)
    assert v == verdict and f"starved pairs: {n_starved}/5" in why


def test_e4_scale_out_exactly_30_s_later_is_starved(tmp_path):
    runs = e4(tmp_path, [(50.0, 60.0)] * 5)  # ON reaches 2 at 20 s, ON-LOW at 50 s: 20 + 30
    assert A.verdict_e4(runs)[0] == "CONFIRMED"


def test_e4_scale_out_29_9_s_later_not_starved(tmp_path):
    runs = e4(tmp_path, [(49.9, 60.0)] * 5)
    assert A.verdict_e4(runs)[0] == "REFUTED"


def test_e4_never_reaching_two_counts_as_infinite_and_starved(tmp_path):
    runs = e4(tmp_path, [()] * 5)
    assert A.verdict_e4(runs)[0] == "CONFIRMED"


def _run(cond, max_ready, scale_out_s):
    return A.Run(1, cond, f"run-01-{cond}", True, [], [], {"max_ready": max_ready, "scale_out_s": scale_out_s})


def test_e4_both_never_scale_not_starved_by_time(tmp_path):
    # A7.5: ON ∞ and ON-LOW ∞ with equal max Ready: ∞ >= ∞ + 30 must not count as starved.
    assert not A.starved(_run("on", 1, math.inf), _run("on-low", 1, math.inf))
    runs = e4(tmp_path, [()] * 5, on_ready=())
    assert A.verdict_e4(runs)[0] == "REFUTED"


def test_e4_on_finite_low_infinite_is_starved():
    assert A.starved(_run("on", 2, 20.0), _run("on-low", 2, math.inf))


def test_e4_on_infinite_low_lower_max_ready_is_starved():
    # ON never reached 2 Ready, ON-LOW dropped to 0 Ready: the max-Ready rule still applies.
    assert A.starved(_run("on", 1, math.inf), _run("on-low", 0, math.inf))


def test_e4_pair_with_invalid_run_not_counted(tmp_path):
    runs = e4(tmp_path, [STARVED] * 5, invalid={4})
    assert A.verdict_e4(runs)[0] == "INCOMPLETE (complete valid pairs: 4/5)"
    runs = e4(tmp_path / "b", [STARVED] * 6, invalid={4})  # re-run pair 6 completes it
    assert A.verdict_e4(runs)[0] == "CONFIRMED"
    text = S.summarise("e4", tmp_path / "b")
    assert "| 2 | run-03-on | run-04-on-low | — | — | — | no |" in text


# A9: E4's start state is "1 Ready at t = 60 s"; the warm-up shed is reported, not a validity rule.

def test_e4_warmup_shed_with_one_ready_is_valid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 2, "on-low", exp="e4", shed_at_60=1.0))
    assert r.valid and r.reasons == []
    assert r.m["shed_at_60"] == 1 and A.validity_doc(r)["checks"]["shed_at_60"] == 1


def test_e4_two_ready_at_t60_is_invalid(tmp_path):
    r = A.read_run(make_run(tmp_path / "raw", 2, "on-low", exp="e4", ready_at=(-5.0, 40.0), shed_at_60=1.0))
    assert not r.valid
    assert r.reasons == ["Ready replicas 2 > 1 at t = 60 s (pods watch)",
                         "Ready replicas 2 > 1 at t = 60 s (Prometheus)"]


@pytest.mark.parametrize("exp", ["e1", "e5b", "e5info", None])
def test_warmup_shed_still_invalid_outside_e4(tmp_path, exp):
    r = A.read_run(make_run(tmp_path / "raw", 1, "on", exp=exp, shed_at_60=1.0))
    assert not r.valid and r.reasons == ["shed_total 1 > 0 at t = 60 s"]


def test_e4_summary_shows_warmup_shed_per_run(tmp_path):
    raw = tmp_path / "e4" / "raw"
    make_run(raw, 1, "on", exp="e4")
    make_run(raw, 2, "on-low", exp="e4", ready_at=STARVED, shed_at_60=3.0)
    text = S.summarise("e4", tmp_path)
    assert "| warm-up shed (t = 60 s) |" in text
    runs_table = text.split("## Runs (every attempted run)", 1)[1].split("\n## ", 1)[0]
    rows = [ln for ln in runs_table.splitlines() if ln.startswith("| run-0")]
    assert len(rows) == 2 and all(ln.count("|") == 14 for ln in rows)
    assert " | 0 / 0 / 0 | 0 | " in rows[0] and " | 0 / 0 / 3 | 3 | " in rows[1]
    assert "warm-up shed" not in S.summarise("e1", _one_e1(tmp_path / "x"))


def _one_e1(base):
    make_run(base / "e1" / "raw", 1, "off", exp="e1")
    return base


# ---------- E5b ----------

def e5b(tmp_path, overrides: list[dict]):
    raw = tmp_path / "e5b" / "raw"
    for i, o in enumerate(overrides, 1):
        make_run(raw, i, "on", level="0.8", ready_at=(), **o)
    return A.load_runs(raw)


def test_e5b_shed_fraction_exactly_half_percent_passes(tmp_path):
    # 0.8x x 300 s = 3600 requests; 18 / 3600 = 0.5% exactly.
    runs = e5b(tmp_path, [{"shed": 18.0}] + [{}] * 4)
    assert A.shed_fraction(runs[0]) == A.E5B_SHED_MAX
    assert A.verdict_e5b(runs)[0] == "PASS"


def test_e5b_shed_fraction_above_half_percent_fails(tmp_path):
    runs = e5b(tmp_path, [{"shed": 18.5}] + [{}] * 4)
    assert A.verdict_e5b(runs)[0] == "FAIL"


def test_e5b_checkout_below_100_percent_fails(tmp_path):
    runs = e5b(tmp_path, [{"passes": 999, "fails": 1}] + [{}] * 4)
    v, why = A.verdict_e5b(runs)
    assert v == "FAIL" and "checkout success = 100% in every run: no" in why


# ---------- regeneration ----------

def test_summary_byte_identical_on_regenerate(tmp_path):
    e1(tmp_path, [ON_GOOD, dict(ON_GOOD, swap=(1.0, 500.0))] + [ON_GOOD] * 3, [OFF_BAD] * 5 + [{"dropped": 2}])
    (tmp_path / "e1" / "schedule.txt").write_text("off\non\n" * 5 + "off\n")
    a = S.summarise("e1", tmp_path)
    b = S.summarise("e1", tmp_path)
    assert a == b
    assert "Schedule (`schedule.txt`): off, on, off, on" in a


def test_every_experiment_summary_renders(tmp_path):
    e1(tmp_path, [ON_GOOD] * 5, [OFF_BAD] * 5)
    e4(tmp_path, [STARVED] * 5)
    e5b(tmp_path, [{}] * 5)
    raw = tmp_path / "e5info" / "raw"
    for i in range(1, 6):
        make_run(raw, i, "on", level="1", ready_at=(), shed=27.0,
                 shed_by_pri={"bulk": 27.0, "best_effort": 0.0, "degraded": 0.0, "critical": 0.0})
    for exp in ("e1", "e4", "e5b", "e5info"):
        assert S.summarise(exp, tmp_path).startswith(f"# {exp.upper()} results")
    info = S.summarise("e5info", tmp_path)
    assert "E5-info is informational: no verdict" in info
    assert "| run-01-on | 0.60% | 0.00% | 0.00% | 0.00% | 4.00% |" in info  # 27/4500, 27/675
    # Descriptive HPA vs gauge table: 61 samples in t = 60-360 s (every 5 s, both ends).
    assert "| run-01-on | 61 | 50% | 50% | 1 | 61 | 50.0% | 50.0% | 0% |" in info
    assert "## HPA signal vs shedder signal" not in S.summarise("e5b", tmp_path)


# ---------- the summariser reads raw/ only (t0 from run.json, never experiments/local/) ----------

def test_summariser_never_opens_experiments_local(tmp_path, monkeypatch):
    import builtins
    import io
    import os
    from pathlib import Path

    base = tmp_path / "experiments" / "results"
    local = tmp_path / "experiments" / "local"
    raw = base / "e1" / "raw"
    for i in range(1, 11):
        make_run(raw, i, "off" if i % 2 else "on", local_root=local / "e1", **(OFF_BAD if i % 2 else ON_GOOD))
    assert any(local.rglob("*.k6.json.gz"))  # the bait exists and k6-jsonl.json points at it
    repo_local = (Path(S.__file__).resolve().parent / "local").resolve()
    opened: list[str] = []
    real_open, real_io_open, real_os_open = builtins.open, io.open, os.open

    def rec(fn):
        def wrapper(file, *a, **k):
            if isinstance(file, (str, bytes, os.PathLike)):
                opened.append(str(Path(os.fsdecode(file)).resolve()))
            return fn(file, *a, **k)
        return wrapper

    monkeypatch.setattr(builtins, "open", rec(real_open))
    monkeypatch.setattr(io, "open", rec(real_io_open))
    monkeypatch.setattr(os, "open", rec(real_os_open))
    S.summarise("e1", base)
    monkeypatch.undo()
    assert opened, "the recorder saw no file opens"
    bad = [p for p in opened if p.startswith(str(local.resolve())) or p.startswith(str(repo_local))]
    assert bad == []
    assert all(p.startswith(str(base.resolve())) for p in opened)


# ---------- --check: a folder with a schedule but no runs is "not started" ----------

def test_check_treats_schedule_only_folder_as_not_started(tmp_path, monkeypatch, capsys):
    (tmp_path / "e1").mkdir()
    (tmp_path / "e1" / "schedule.txt").write_text("off\non\n")   # pre-registered, nothing run yet
    (tmp_path / "e6" / "raw").mkdir(parents=True)                # e6 folder, no baseline yet
    monkeypatch.setattr(S, "RESULTS", tmp_path)
    assert not S.started("e1", tmp_path) and not S.started("e6", tmp_path)
    assert S.main(["--check"]) == 0
    assert "not started: e1" in capsys.readouterr().out
    assert S.main([]) == 0                                       # write mode skips it too
    assert not (tmp_path / "e1" / "SUMMARY.md").exists()


def test_check_fails_on_summary_without_runs(tmp_path, monkeypatch, capsys):
    (tmp_path / "e1").mkdir()
    (tmp_path / "e1" / "schedule.txt").write_text("off\n")
    (tmp_path / "e1" / "SUMMARY.md").write_text("stale\n")
    monkeypatch.setattr(S, "RESULTS", tmp_path)
    assert S.main(["--check"]) == 1
    assert "SUMMARY.md exists but raw/ has no runs" in capsys.readouterr().err


def test_check_still_fails_once_a_run_exists(tmp_path, monkeypatch):
    make_run(tmp_path / "e1" / "raw", 1, "off")
    (tmp_path / "e1" / "schedule.txt").write_text("off\non\n")
    monkeypatch.setattr(S, "RESULTS", tmp_path)
    assert S.started("e1", tmp_path)
    assert S.main(["--check"]) == 1       # started, SUMMARY.md missing -> would change
    assert S.main([]) == 0
    assert S.main(["--check"]) == 0
