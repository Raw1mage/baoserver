#!/usr/bin/env bash
# liveness-probe.sh — task 4.2 of plan cloud/dependency-recon (DD-6).
# Host-side only. Per endpoint exactly: one DNS resolve (hosts), one TCP connect (5 s timeout)
# on the listed port only, and for :443 one TLS handshake (cert subject/SAN/issuer recorded).
# No port scanning, no retries, no HTTP requests. Never touches the device or the router.
# Inputs : work/recon/static-endpoints.json, work/recon/passive/netwatch-*.json,
#          work/recon/router/dst_summary.csv (read-only)
# Output : work/recon/liveness.json
# Exit   : 0 written | 1 failed (input missing / probe harness error)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
export REPO
export PROBE_TIMEOUT="${PROBE_TIMEOUT:-5}"
export PROBE_GAP="${PROBE_GAP:-0.2}"   # pause between endpoints (low rate, DD-6)
exec python3 "$REPO/scripts/recon/liveness_probe.py"
