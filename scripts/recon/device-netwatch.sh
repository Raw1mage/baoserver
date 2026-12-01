#!/usr/bin/env bash
# device-netwatch.sh — A2 passive observation (tasks 2.1, 2.2; reusable for 2.3 via --session).
# READ-ONLY toward the device: only `cat /proc/net/*`, `ps`, `getprop`, `date`, `logcat -d`
# and a bounded streaming `logcat` read. Never clears logcat, never changes device state.
# Usage: device-netwatch.sh [--session <label>] [--duration <s>] [--interval <s>]
# Exit: 0 ok/empty (see outcome in JSON) | 1 failed (ADB lost mid-run) | 2 not-run (RECON_DEVICE_UNREACHABLE)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SESSION=idle; DURATION=600; INTERVAL=10
while [ $# -gt 0 ]; do
  case "$1" in
    --session) SESSION="$2"; shift 2 ;;
    --duration) DURATION="$2"; shift 2 ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done
[[ "$SESSION" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad session label" >&2; exit 64; }

export ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
export SERIAL="${SERIAL:-192.168.50.64:9876}"
export REPO SESSION DURATION INTERVAL
export SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-recon"
umask 077
mkdir -p -m 700 "$SCR" "$REPO/work/recon/secret/passive-raw"
umask 022
mkdir -p "$REPO/work/recon/passive"
exec python3 "$REPO/scripts/recon/device_netwatch.py"
