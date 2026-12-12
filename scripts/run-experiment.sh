#!/usr/bin/env bash
# Run one pre-registered experiment run. See scripts/run_experiment.py for the steps.
# Usage: scripts/run-experiment.sh EXP CONDITION RUN_INDEX
#        scripts/run-experiment.sh --smoke CONDITION RUN_INDEX
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/python scripts/run_experiment.py "$@"
