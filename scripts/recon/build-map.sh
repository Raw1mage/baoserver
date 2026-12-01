#!/usr/bin/env bash
# build-map.sh — task 4.1 of plan cloud/dependency-recon.
# Merges static-endpoints.json, passive netwatch/logcat, liveness.json, final emu captures A/B,
# region-selection.md and the warroom router conntrack data into work/recon/dependency-map.json
# (DependencyEntry, DD-1 confidence, DD-7 replicability). Offline; touches no device or router.
# Usage: build-map.sh [--check <tracked file>]...   (extra files to leak-guard, e.g. the 5.1 report)
# Exit: 0 ok | 1 failed | 5 RECON_SECRET_LEAK_GUARD (map not written)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-recon"
mkdir -p -m 700 "$SCR"; export TMPDIR="$SCR"
CHECK=()
while [ $# -gt 0 ]; do
  case "$1" in
    --check) CHECK+=("$2"); shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done
exec python3 "$REPO/scripts/recon/build_map.py" "$REPO" "${CHECK[@]+"${CHECK[@]}"}"
