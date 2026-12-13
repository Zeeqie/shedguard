"""Every number in README.md must appear, character for character, in a committed source file.

Usage: python scripts/check_readme_numbers.py [README]
  exit 0: every number found; exit 1: lists each unmatched number with its README line.

Sources (tracked files only, so CI checks what is committed): every SUMMARY.md under
experiments/ and spike/ (results and checks, all generated from raw data), and
experiments/PLAN.md (the pre-registered constants: band edges, thresholds, run shape).

A "number" is a run of digits with an optional decimal part, standing on its own or with a short
unit suffix (250m, 15s). Matching is exact on the digits: 99.0 and 99.00 are different numbers,
so a rounded value fails. Not checked, in README and sources alike:
  - fenced code blocks, inline `code`, link targets and URLs (commands, paths, identifiers)
  - versions: two or more dots (1.35.5), or a v prefix (v4.3.3)
  - dates: YYYY-MM-DD
  - IDs and digests: digits joined to letters (E1, INC-6, run-02-on, k3d, x86, 1c18f806)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def is_source(name: str) -> bool:
    """Tracked path (repo-relative, '/'-separated) that numbers may be quoted from."""
    if name == "experiments/PLAN.md":
        return True
    return name.startswith(("experiments/", "spike/")) and name.split("/")[-1] == "SUMMARY.md"

FENCE = re.compile(r"^```.*?^```[ \t]*$", re.S | re.M)
INLINE_CODE = re.compile(r"`[^`\n]*`")
LINK_TARGET = re.compile(r"\]\([^)]*\)")
URL = re.compile(r"https?://\S+")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# A word-ish token: letters, digits, dots, hyphens, underscores, colons (so IDs and versions
# stay whole). Numbers are then taken from tokens that are numeric or number + short unit.
TOKEN = re.compile(r"[A-Za-z0-9_.:+-]+")
NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
NUMBER_UNIT = re.compile(r"^(\d+(?:\.\d+)?)(?:[a-zA-Z]{1,3})$")
VERSION = re.compile(r"^v?\d+(?:\.\d+){2,}")


def strip(text: str) -> str:
    """Blank out what isn't checked, keeping line breaks so line numbers stay right."""
    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))
    for pattern in (FENCE, INLINE_CODE, LINK_TARGET, URL, DATE):
        text = pattern.sub(blank, text)
    return text


def numbers_in(text: str) -> list[tuple[int, str]]:
    """(line, number) for every checked number, in order."""
    out = []
    for lineno, line in enumerate(strip(text).splitlines(), 1):
        for tok in TOKEN.findall(line):
            for part in re.split(r"(?<=\d)-(?=\d)|:|\+", tok):  # ranges like 3-4, ratios
                part = part.strip(".-_")
                if not part or VERSION.match(part):
                    continue
                if NUMBER.match(part):
                    out.append((lineno, part))
                    continue
                m = NUMBER_UNIT.match(part)
                if m:
                    out.append((lineno, m.group(1)))
                # anything else mixing letters and digits is an ID or digest: skipped
    return out


def source_paths() -> list[Path]:
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, check=True,
                             capture_output=True, text=True).stdout.split("\0")
    return [REPO / name for name in sorted(t for t in tracked if t) if is_source(name)]


def known_numbers(texts: list[str]) -> set[str]:
    return {n for t in texts for _, n in numbers_in(t)}


def unmatched(readme: str, sources: list[str]) -> list[tuple[int, str]]:
    known = known_numbers(sources)
    return [(line, n) for line, n in numbers_in(readme) if n not in known]


def main(argv: list[str]) -> int:
    readme_path = Path(argv[0]) if argv else REPO / "README.md"
    paths = source_paths()
    if not paths:
        print("no source files found", file=sys.stderr)
        return 2
    bad = unmatched(readme_path.read_text(), [p.read_text() for p in paths])
    checked = len(numbers_in(readme_path.read_text()))
    if bad:
        print(f"{len(bad)} of {checked} numbers in {readme_path.name} are in no source file "
              f"({len(paths)} sources):", file=sys.stderr)
        for line, n in bad:
            print(f"  line {line}: {n}", file=sys.stderr)
        return 1
    print(f"{checked} numbers in {readme_path.name}, all found in {len(paths)} source files")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
