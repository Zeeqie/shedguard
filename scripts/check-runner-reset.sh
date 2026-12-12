#!/usr/bin/env bash
# Check 7: the runner reset (helm uninstall + install) for each PLAN condition, no load.
# Usage: scripts/check-runner-reset.sh <out_dir>
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:?out_dir}"; mkdir -p "$OUT"
scripts/fingerprint.sh > "$OUT/fingerprint.txt"
scripts/hostmem.sh before > "$OUT/host-memory.txt"
for c in off on on-low; do
  scripts/reset-condition.sh "$c" > "$OUT/reset-$c.txt" 2>&1 || { echo "reset $c FAILED" >&2; cat "$OUT/reset-$c.txt" >&2; exit 1; }
  echo "reset $c: $(grep '^reset:' "$OUT/reset-$c.txt")"
done
scripts/hostmem.sh after >> "$OUT/host-memory.txt"
