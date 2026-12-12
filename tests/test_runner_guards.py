"""Runner guards that need no cluster: A4 resources, run order, schedule file, t0 parsing."""

from __future__ import annotations

import gzip
import json

import pytest

from experiments import analysis as A
from scripts import run_experiment as R


def test_rendered_job_matches_a4():
    m = R.job_manifest("e1-01-off", ["run"])
    c = m["spec"]["template"]["spec"]["containers"][0]
    assert R.a4_mismatches(c["resources"]) == []
    assert m["spec"]["suspend"] is True  # read back before any pod exists
    assert c["image"].startswith("grafana/k6:2.3.0@sha256:")


@pytest.mark.parametrize("res,expect", [
    ({"requests": {"cpu": "0.5", "memory": "512Mi"}, "limits": {"cpu": "500m", "memory": "896Mi"}}, []),
    ({"requests": {"cpu": "500m", "memory": "256Mi"}, "limits": {"cpu": "500m", "memory": "1536Mi"}},
     ["requests.memory = '256Mi', want 512Mi", "limits.memory = '1536Mi', want 896Mi"]),
    ({"requests": {"cpu": "500m", "memory": "512Mi"}, "limits": {"memory": "896Mi"}},
     ["limits.cpu = None, want 500m"]),
    (None, ["requests.cpu = None, want 500m", "requests.memory = None, want 512Mi",
            "limits.cpu = None, want 500m", "limits.memory = None, want 896Mi"]),
    ({"requests": {"cpu": "500m", "memory": "512Mi", "ephemeral-storage": "1Gi"},
      "limits": {"cpu": "500m", "memory": "896Mi"}}, ["requests has extra resources ['ephemeral-storage']"]),
])
def test_a4_mismatches(res, expect):
    assert R.a4_mismatches(res) == expect


def test_quantities():
    assert R.parse_cpu("500m") == R.parse_cpu("0.5") == 500
    assert R.parse_mem("896Mi") == 896 * 2**20 == R.parse_mem(str(896 * 2**20))


SCHED = ["off", "on", "off", "on"]


def test_order_next_run_ok():
    R.check_order(SCHED, [1, 2], "off", 3)


@pytest.mark.parametrize("existing,cond,idx,msg", [
    ([1, 2], "off", 4, "out of order: the next run is 3"),
    ([1, 2], "on", 3, "schedule line 3 is 'off', not 'on'"),
    ([1, 3], "on", 3, "are not 1..2"),
    ([1, 2, 3, 4], "off", 5, "schedule has 4 runs"),
    ([], "on", 1, "schedule line 1 is 'off'"),
])
def test_order_refused(existing, cond, idx, msg):
    with pytest.raises(R.Refused, match=msg):
        R.check_order(SCHED, existing, cond, idx)


def test_schedule_file_comments(tmp_path):
    p = tmp_path / "schedule.txt"
    p.write_text("# E1 interleaved\noff\non  # pair 1\n\noff\n")
    assert A.read_schedule(p) == ["off", "on", "off"]


def test_t0_is_first_request_start_not_vu_init(tmp_path):
    lines = [
        {"type": "Point", "metric": "vus", "data": {"time": "2026-12-12T07:45:37.589967305Z", "value": 0}},
        {"type": "Point", "metric": "http_req_duration",
         "data": {"time": "2026-12-12T07:45:39.542609792Z", "value": 4.869958}},
        {"type": "Point", "metric": "http_req_duration",
         "data": {"time": "2026-12-12T07:45:39.540000000Z", "value": 1.0}},
    ]
    p = tmp_path / "k6.json.gz"
    with gzip.open(p, "wt") as f:
        f.write("".join(json.dumps(x) + "\n" for x in lines))
    # earliest start: 39.542609792 - 0.004869958 = 39.537739834 (before 39.540 - 0.001)
    want = R.rfc3339_to_epoch("2026-12-12T07:45:39.537739834Z")
    assert abs(R.t0_from_jsonl(p) - want) < 1e-5
