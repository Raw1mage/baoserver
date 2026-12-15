#!/usr/bin/env bash
# health-check.sh — task 5.1 of plan firmware/apk-mod-pipeline (DD-6).
# Checks device health: ADB answer, target processes (:asr, main, :media), wlan0 IPv4,
# no FATAL/ANR/crash-loop in logcat, audio service responsiveness, and binding-data presence
# (shared_prefs/orion_command_data.xml non-empty).
# NEVER uses adb root; wraps every $ADB call with timeout -k 3 ... < /dev/null and UtilAcceptVsock retry.
# Usage: health-check.sh [--dry-run] [--write-marker] [--timeout <s>]
# Exit: 0 healthy | 1 unhealthy | 2 adb unreachable | 64 usage
set -euo pipefail

ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
PKG="com.cmcm.xiaobao.speaker.taiwan"
DATA_DIR="/data/data/$PKG"
MARKER="/data/local/baobao-failover/healthy"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-device"
DRY_RUN=0
WRITE_MARKER=0
TIMEOUT=15

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --write-marker) WRITE_MARKER=1; shift ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 64 ;;
  esac
done

mkdir -p -m 700 "$SCR"

adb_run() {
  local attempt=0 out rc=0 err_file
  err_file=$(TMPDIR="$SCR" mktemp)
  while :; do
    out=$(timeout -k 3 "$TIMEOUT" "$ADB" -s "$SERIAL" "$@" </dev/null 2>"$err_file") && rc=0 || rc=$?
    if [ "$rc" -ne 0 ] && [ "$attempt" -lt 2 ] && { grep -q "UtilAcceptVsock" "$err_file" || printf '%s' "$out" | grep -q "UtilAcceptVsock"; }; then
      attempt=$((attempt + 1))
      sleep 2
      continue
    fi
    cat "$err_file" >&2
    rm -f "$err_file"
    printf '%s' "$out"
    return "$rc"
  done
}

if [ "$DRY_RUN" = 1 ]; then
  cat <<EOF
[DRY-RUN] health-check.sh (DD-6) target=$SERIAL pkg=$PKG timeout=${TIMEOUT}s
  1. timeout -k 3 $TIMEOUT $ADB -s $SERIAL get-state < /dev/null == device (UtilAcceptVsock retry <=2)
  2. ps contains $PKG, $PKG:asr, $PKG:media
  3. ip -4 addr show wlan0 has inet IPv4
  4. logcat -d -t 200 has no FATAL EXCEPTION / ANR in $PKG
  5. dumpsys audio responds
  6. $DATA_DIR/shared_prefs/orion_command_data.xml exists and is non-empty
  7. write_marker=$WRITE_MARKER ($MARKER via su 0 touch)
EOF
  exit 0
fi

st=$(adb_run get-state 2>/dev/null | tr -d '\r' || true)
[ "$st" = "device" ] || { echo "HEALTH_UNREACHABLE: adb state='$st'" >&2; exit 2; }

ps_out=$(adb_run shell ps 2>/dev/null | tr -d '\r' || true)
for proc in "$PKG" "$PKG:asr" "$PKG:media"; do
  echo "$ps_out" | grep -qE "[[:space:]]${proc}$" || {
    echo "HEALTH_FAIL: missing process $proc" >&2
    exit 1
  }
done

wlan_out=$(adb_run shell "ip -4 addr show wlan0" 2>/dev/null | tr -d '\r' || true)
echo "$wlan_out" | grep -q "inet " || {
  echo "HEALTH_FAIL: wlan0 has no IPv4 address" >&2
  exit 1
}

lc_out=$(adb_run shell "logcat -d -t 200" 2>/dev/null | tr -d '\r' || true)
if echo "$lc_out" | grep -qE "FATAL EXCEPTION.*${PKG}|ANR in ${PKG}"; then
  echo "HEALTH_FAIL: fatal/ANR detected in recent logcat for $PKG" >&2
  exit 1
fi

audio_out=$(adb_run shell "dumpsys audio" 2>/dev/null | tr -d '\r' | head -n 5 || true)
[ -n "$audio_out" ] || {
  echo "HEALTH_FAIL: dumpsys audio returned empty" >&2
  exit 1
}

bind_ok=$(adb_run shell "su 0 sh -c '[ -s $DATA_DIR/shared_prefs/orion_command_data.xml ] && echo OK'" 2>/dev/null | tr -d '\r' || true)
[ "$bind_ok" = "OK" ] || {
  echo "HEALTH_FAIL: $DATA_DIR/shared_prefs/orion_command_data.xml missing or empty" >&2
  exit 1
}

if [ "$WRITE_MARKER" = 1 ]; then
  adb_run shell "su 0 touch $MARKER" >/dev/null
fi

echo "HEALTH_OK: pkg=$PKG processes=(main,:asr,:media) wlan0=up audio=ok binding_data=ok marker_written=$WRITE_MARKER"
exit 0
