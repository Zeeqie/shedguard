"""E6 runner classification and SUMMARY.md regeneration from synthetic raw docs (no mutants run)."""

from __future__ import annotations

import hashlib
import json

import pytest

from experiments import run_e6 as E6
from experiments import summarise as S


def counts(passed=0, failed=0, errors=0, skipped=0):
    return {"passed": passed, "failed": failed, "errors": errors, "skipped": skipped}


# Fixtures: the three shapes of a mutant result, as run_one() writes them.
KILLED = {"applied": True, "exit_code": 1, "counts": counts(150, 3),
          "failed": ["tests/test_policy.py::test_a", "tests/test_policy.py::test_b",
                     "tests/test_policy.py::test_c"], "errors": []}
SURVIVED = {"applied": True, "exit_code": 0, "counts": counts(153), "failed": [], "errors": []}
BROKEN = {"applied": True, "exit_code": 2, "counts": counts(0, 0, 1),
          "failed": [], "errors": ["tests/test_policy.py"]}
BASELINE = {"name": "baseline", "exit_code": 0, "counts": counts(153), "failed": [],
            "errors": [], "status": "CLEAN"}
PATCH = "E6 mX: something broken\n\ndiff --git a/x b/x\n"


# ---------- classify ----------

def test_killed():
    assert E6.classify(KILLED["applied"], KILLED["exit_code"], KILLED["counts"]) == "KILLED"


def test_survived():
    assert E6.classify(SURVIVED["applied"], SURVIVED["exit_code"], SURVIVED["counts"]) == "SURVIVED"


def test_broken_collection_error():
    assert E6.classify(BROKEN["applied"], BROKEN["exit_code"], BROKEN["counts"]) == "BROKEN"


@pytest.mark.parametrize(
    ("applied", "exit_code", "c"),
    [
        (False, None, counts()),           # patch doesn't apply
        (True, 1, counts(100, 2, 1)),       # failures, but also an error: not a clean kill
        (True, 1, counts(100, 0, 0)),       # exit 1 without a failed test
        (True, 4, counts()),               # usage error
        (True, 5, counts()),               # no tests collected
        (True, 3, counts(10, 1)),           # internal error
    ],
)
def test_everything_else_is_broken(applied, exit_code, c):
    assert E6.classify(applied, exit_code, c) == "BROKEN"


def test_exit_0_survives_even_with_skips():
    assert E6.classify(True, 0, counts(150, 0, 0, 3)) == "SURVIVED"


@pytest.mark.parametrize(
    ("exit_code", "c", "want"),
    [(0, counts(153), "CLEAN"), (1, counts(152, 1), "NOT CLEAN"), (2, counts(0, 0, 1), "NOT CLEAN"),
     (0, counts(152, 0, 1), "NOT CLEAN")],
)
def test_baseline_status(exit_code, c, want):
    assert E6.baseline_status(exit_code, c) == want


def test_patch_description_is_first_line_or_empty():
    assert E6.patch_description(PATCH) == "E6 mX: something broken"
    assert E6.patch_description("diff --git a/x b/x\n") == ""
    assert E6.patch_description("") == ""


# ---------- plugin outcome bookkeeping ----------

class Rep:
    def __init__(self, nodeid, when, outcome):
        self.nodeid, self.when, self.outcome = nodeid, when, outcome
        self.failed = outcome == "failed"
        self.skipped = outcome == "skipped"


def test_plugin_records_call_outcomes_and_setup_errors():
    # A local store, never the live plugin's: during the E6 run this suite runs under the plugin.
    outcomes: dict[str, str] = {}
    for nodeid, when, outcome in [
        ("t::ok", "setup", "passed"), ("t::ok", "call", "passed"), ("t::ok", "teardown", "passed"),
        ("t::bad", "setup", "passed"), ("t::bad", "call", "failed"), ("t::bad", "teardown", "passed"),
        ("t::fix", "setup", "failed"),
        ("t::td", "setup", "passed"), ("t::td", "call", "passed"), ("t::td", "teardown", "failed"),
        ("t::skip", "setup", "skipped"),
    ]:
        E6.record_test(outcomes, Rep(nodeid, when, outcome))
    E6.record_collect(outcomes, Rep("tests/test_broken.py", "collect", "failed"))
    assert outcomes == {"t::ok": "passed", "t::bad": "failed", "t::fix": "error", "t::td": "error",
                        "t::skip": "skipped", "tests/test_broken.py": "error"}
    c, failed, errors = E6.summarise_outcomes(outcomes)
    assert c == counts(passed=1, failed=1, errors=3, skipped=1)
    assert failed == ["t::bad"]
    assert errors == ["t::fix", "t::td", "tests/test_broken.py"]


def test_failing_ids_are_sorted():
    _, failed, _ = E6.summarise_outcomes({"b::2": "failed", "a::9": "failed", "a::1": "failed"})
    assert failed == ["a::1", "a::9", "b::2"]


# ---------- summary ----------

def write_raw(tmp_path, mutants: dict[str, dict], baseline=BASELINE):
    raw = tmp_path / "e6" / "raw"
    raw.mkdir(parents=True)
    mdir = tmp_path / "mutants"
    mdir.mkdir()
    (raw / "fingerprint.json").write_text(json.dumps(
        {"git_sha": "abc123", "python": "3.12.0", "packages": {"pytest": "9.2.0"}}))
    if baseline is not None:
        (raw / "baseline.json").write_text(json.dumps(baseline))
    for m, shape in mutants.items():
        text = PATCH.replace("mX", m)
        (mdir / f"{m}.patch").write_text(text)
        doc = {"name": m, "description": E6.patch_description(text),
               "patch_sha256": hashlib.sha256(text.encode()).hexdigest(), **shape}
        doc["classification"] = E6.classify(doc["applied"], doc["exit_code"], doc["counts"])
        (raw / f"{m}.json").write_text(json.dumps(doc))
    return mdir


def summary(tmp_path, mdir):
    return S.summarise_e6(tmp_path, mdir)


def verdict(tmp_path):
    return S.verdict_e6(*S.load_e6(tmp_path / "e6" / "raw"))


def test_pass_when_every_mutant_killed(tmp_path):
    mdir = write_raw(tmp_path, {m: KILLED for m in E6.MUTANTS})
    assert verdict(tmp_path) == ("PASS", "5 / 5 KILLED")
    assert "| E6 | **PASS** |" in summary(tmp_path, mdir)


def test_survived_or_broken_mutant_fails(tmp_path):
    mdir = write_raw(tmp_path, {"m1": KILLED, "m2": SURVIVED, "m3": BROKEN, "m4": KILLED,
                                "m5": KILLED})
    assert verdict(tmp_path) == ("FAIL", "not killed: m2 SURVIVED, m3 BROKEN")
    text = summary(tmp_path, mdir)
    assert "| m2 | something broken | yes | 0 | 153 | 0 | 0 | 0 | **SURVIVED** | yes |" in text
    assert "- error: `tests/test_policy.py`" in text


def test_missing_mutant_is_incomplete(tmp_path):
    write_raw(tmp_path, {m: KILLED for m in E6.MUTANTS[:4]})
    assert verdict(tmp_path) == ("INCOMPLETE", "not run: m5")


def test_unclean_baseline_is_invalid(tmp_path):
    bad = BASELINE | {"exit_code": 1, "counts": counts(152, 1), "status": "NOT CLEAN"}
    write_raw(tmp_path, {}, baseline=bad)
    assert verdict(tmp_path)[0] == "INVALID"


def test_edited_classification_stops(tmp_path):
    write_raw(tmp_path, {m: KILLED for m in E6.MUTANTS})
    p = tmp_path / "e6" / "raw" / "m3.json"
    doc = json.loads(p.read_text()) | {"classification": "SURVIVED"}
    p.write_text(json.dumps(doc))
    with pytest.raises(SystemExit):
        S.load_e6(tmp_path / "e6" / "raw")


def test_patch_changed_after_run_is_shown(tmp_path):
    mdir = write_raw(tmp_path, {m: KILLED for m in E6.MUTANTS})
    (mdir / "m4.patch").write_text(PATCH + "changed\n")
    assert "| m4 | something broken | yes | 1 | 150 | 3 | 0 | 0 | **KILLED** | NO |" in \
        summary(tmp_path, mdir)


def test_summary_is_byte_identical_and_check_covers_e6(tmp_path, monkeypatch, capsys):
    mdir = write_raw(tmp_path, {m: KILLED for m in E6.MUTANTS})
    assert summary(tmp_path, mdir) == summary(tmp_path, mdir)
    monkeypatch.setattr(S, "RESULTS", tmp_path)
    real = S.summarise_e6
    monkeypatch.setattr(S, "summarise_e6", lambda base=tmp_path: real(base, mdir))
    assert S.main(["--check"]) == 1          # no SUMMARY.md yet
    assert "e6/SUMMARY.md" in capsys.readouterr().err
    assert S.main([]) == 0
    first = (tmp_path / "e6" / "SUMMARY.md").read_bytes()
    assert S.main(["--check"]) == 0
    assert S.main([]) == 0
    assert (tmp_path / "e6" / "SUMMARY.md").read_bytes() == first


# ---------- CLI guards (nothing is run) ----------

def test_ref_without_out_is_refused():
    # The committed raw/ only ever holds a run of HEAD.
    with pytest.raises(SystemExit, match="--ref needs --out"):
        E6.main(["--ref", "HEAD~1"])


def test_existing_out_is_never_overwritten(tmp_path):
    with pytest.raises(SystemExit, match="already exists"):
        E6.main(["--ref", "HEAD", "--out", str(tmp_path)])
