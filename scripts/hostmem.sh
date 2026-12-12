#!/bin/sh
# Host memory/swap snapshot. Usage: scripts/hostmem.sh <label>
echo "## $1 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
sysctl vm.swapusage
memory_pressure -Q | tail -1
