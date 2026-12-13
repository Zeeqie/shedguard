#!/usr/bin/env bash
# gitleaks over the FULL history (every ref, merges diffed against each parent with -m).
# Fails on any finding, on a shallow clone, or if gitleaks scanned fewer commits than have a
# diff. A commit with no diff (e.g. an empty initial commit) has nothing to scan and is listed.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "$(git rev-parse --is-shallow-repository)" != false ]; then
  echo "shallow clone: checkout needs fetch-depth: 0" >&2
  exit 1
fi
log="$(mktemp)"
trap 'rm -rf "$log"' EXIT
set +e
gitleaks git --log-opts="--all -m" --redact --no-banner --no-color . 2>&1 | tee "$log"
status=${PIPESTATUS[0]}
set -e
scanned="$(sed -nE 's/.*INF ([0-9]+) commits scanned\..*/\1/p' "$log")"
expected=0
empty=""
for c in $(git rev-list --all); do
  if [ -n "$(git show -m --format= --name-only "$c")" ]; then
    expected=$((expected + 1))
  else
    empty="$empty ${c:0:12}"
  fi
done
echo "history: $(git rev-list --all --count) commits, $expected with a diff, no diff:${empty:- none}"
echo "gitleaks scanned: ${scanned:-unknown}"
if [ "$status" -ne 0 ]; then
  echo "gitleaks failed or found leaks (exit $status)" >&2
  exit 1
fi
if [ "${scanned:-}" != "$expected" ]; then
  echo "not every commit was scanned (${scanned:-unknown} of $expected)" >&2
  exit 1
fi
echo "gitleaks OK: all $expected commits with a diff scanned, no leaks"
