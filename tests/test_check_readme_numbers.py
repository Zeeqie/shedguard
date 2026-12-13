"""scripts/check_readme_numbers.py: what counts as a number, and a planted number must fail."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("check_readme_numbers",
                                               REPO / "scripts" / "check_readme_numbers.py")
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)


def nums(text: str) -> list[str]:
    return [n for _, n in C.numbers_in(text)]


def test_plain_numbers_and_units_are_checked():
    assert nums("ON 89.95% (89.41% – 91.59%), p99 729.5 ms, 250m CPU, 15s, 6×") == \
        ["89.95", "89.41", "91.59", "729.5", "250", "15", "6"]


def test_versions_dates_ids_and_digests_are_skipped():
    text = ("helm v4.3.3, k3s v1.35.5+k3s1, fastapi 0.133.0, on 2026-12-13, "
            "E1 INC-6 A9 D10 run-02-on k3d x86 sha256:1c18f806 m1")
    assert nums(text) == []


def test_code_links_and_urls_are_skipped():
    text = ("```sh\nscripts/deploy-shop.sh 123\n```\n"
            "a `503` reply, [summary](experiments/results/e1/SUMMARY.md), "
            "https://example.com/7/8 and 42")
    assert nums(text) == ["42"]


def test_line_numbers_survive_stripping():
    text = "```\n1\n2\n```\nvalue 7.5\n"
    assert C.numbers_in(text) == [(5, "7.5")]


def test_ranges_are_split():
    assert nums("pairs 3-4 and 12.0–18.0%") == ["3", "4", "12.0", "18.0"]


def test_matching_is_exact():
    sources = ["| on | 89.95% | 99.00% |"]
    assert C.unmatched("ON 89.95%, rule 99.00%", sources) == []
    assert C.unmatched("ON 90%", sources) == [(1, "90")]          # rounded: not in any source
    assert C.unmatched("rule 99.0%", sources) == [(1, "99.0")]    # 99.0 is not 99.00


def test_planted_number_fails_against_committed_sources(tmp_path, capsys):
    readme = (REPO / "README.md").read_text()
    real = "ON 89.95% (89.41% – 91.59%)"
    assert real in readme
    planted = tmp_path / "README.md"
    planted.write_text(readme.replace(real, "ON 93.17% (89.41% – 91.59%)", 1))
    assert C.main([str(planted)]) == 1
    err = capsys.readouterr().err
    assert ": 93.17" in err
    assert "1 of" in err


def test_committed_readme_passes():
    assert C.main([str(REPO / "README.md")]) == 0


def test_sources_are_summaries_and_the_plan():
    names = {p.relative_to(REPO).as_posix() for p in C.source_paths()}
    assert "experiments/results/e1/SUMMARY.md" in names
    assert "experiments/PLAN.md" in names
    assert all(n == "experiments/PLAN.md" or n.endswith("/SUMMARY.md") for n in names)
