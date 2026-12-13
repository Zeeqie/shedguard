#!/usr/bin/env bash
# Re-run E6 against the commit recorded in the committed raw/fingerprint.json, into a temp
# folder, and require the raw results to be byte-identical. fingerprint.json itself describes
# the machine, so only its git_sha is compared. Needs the full history (fetch-depth: 0).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
raw=experiments/results/e6/raw
ref="$("$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['git_sha'])" "$raw/fingerprint.json")"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
echo "re-running E6 at $ref"
"$PY" experiments/run_e6.py --ref "$ref" --out "$tmp/raw"
diff -r -x fingerprint.json "$raw" "$tmp/raw"
got="$("$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['git_sha'])" "$tmp/raw/fingerprint.json")"
[ "$got" = "$ref" ] || { echo "re-run tested $got, recorded $ref" >&2; exit 1; }
echo "E6 reproduced: raw results byte-identical at $ref"
