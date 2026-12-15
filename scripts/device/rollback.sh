#!/usr/bin/env bash
# rollback.sh — task 5.2 of plan firmware/apk-mod-pipeline (DD-4/DD-5 Path B).
# Restores the original APK, optional arm/*.odex, /data/data/<pkg>, and install-recovery.sh
# from /data/local/baobao-failover/orig/ atomically using su 0 (NEVER adb root).
# Wraps every $ADB invocation with timeout -k 3 <sec> ... < /dev/null.
# Usage: rollback.sh [--dry-run] [--expected-md5 <hex>]
# Exit: 0 restored | 1 failed | 2 adb unreachable | 64 usage
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
FAILOVER_DIR="/data/local/baobao-failover"
ORIG_DIR="$FAILOVER_DIR/orig"
ORIG_APK="$ORIG_DIR/xiaobaoTWSpeaker.apk"
TARGET_DIR="/system/app/xiaobaoTWSpeaker"
TARGET_APK="$TARGET_DIR/xiaobaoTWSpeaker.apk"
DATA_DIR="/data/data/com.cmcm.xiaobao.speaker.taiwan"
HOST_PRISTINE="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
DRY_RUN=0
EXPECTED_MD5=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --expected-md5) EXPECTED_MD5="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 64 ;;
  esac
done

if [ -z "$EXPECTED_MD5" ] && [ -f "$HOST_PRISTINE" ]; then
  EXPECTED_MD5=$(md5sum "$HOST_PRISTINE" | awk '{print $1}')
fi

adb_run() {
  local sec="$1"; shift
  timeout -k 3 "$sec" "$ADB" -s "$SERIAL" "$@" </dev/null
}

run_su() {
  adb_run 30 shell "su 0 $*" >/dev/null
}

if [ "$DRY_RUN" = 1 ]; then
  cat <<EOF
[DRY-RUN] rollback.sh target=$SERIAL
  1. Verify $ORIG_APK exists and md5 == ${EXPECTED_MD5:-<from orig>} (timeout -k 3 30 $ADB ... < /dev/null)
  2. su 0 mount -o remount,rw /system
  3. Atomic restore $ORIG_APK -> $TARGET_APK (chown root:root, chmod 0644, chcon system_file, sync, mv)
  4. Restore $ORIG_DIR/arm/*.odex -> $TARGET_DIR/arm/ (if backed up)
  5. Restore $ORIG_DIR/install-recovery.sh -> /system/bin/install-recovery.sh (or rm hook if none existed)
  6. su 0 mount -o remount,ro /system
  7. Clear /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex
  8. Restore $ORIG_DIR/data -> $DATA_DIR (if backed up)
  9. Verify md5 $TARGET_APK == $ORIG_APK
  10. su 0 rm -f $FAILOVER_DIR/armed $FAILOVER_DIR/boot_count $FAILOVER_DIR/healthy
EOF
  exit 0
fi

st=$(adb_run 15 get-state 2>/dev/null | tr -d '\r' || true)
[ "$st" = "device" ] || { echo "ROLLBACK_UNREACHABLE: adb state='$st'" >&2; exit 2; }

orig_md5=$(adb_run 30 shell "su 0 md5 $ORIG_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
[ -n "$orig_md5" ] || { echo "ROLLBACK_FAIL: missing $ORIG_APK" >&2; exit 1; }
if [ -n "$EXPECTED_MD5" ] && [ "$orig_md5" != "$EXPECTED_MD5" ]; then
  echo "ROLLBACK_FAIL: orig md5 mismatch (got $orig_md5 expected $EXPECTED_MD5)" >&2
  exit 1
fi

run_su mount -o remount,rw /system
trap 'adb_run 15 shell "su 0 mount -o remount,ro /system" >/dev/null 2>&1 || true' EXIT

run_su cp "$ORIG_APK" "${TARGET_APK}.tmp"
run_su chown root:root "${TARGET_APK}.tmp"
run_su chmod 0644 "${TARGET_APK}.tmp"
run_su chcon u:object_r:system_file:s0 "${TARGET_APK}.tmp"
run_su sync
run_su mv "${TARGET_APK}.tmp" "$TARGET_APK"

# Restore arm/*.odex if backed up
has_odex=$(adb_run 15 shell "su 0 ls $ORIG_DIR/arm" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_odex" ] && ! echo "$has_odex" | grep -q "No such file"; then
  run_su mkdir -p "$TARGET_DIR/arm"
  for odex in $has_odex; do
    run_su cp "$ORIG_DIR/arm/$odex" "$TARGET_DIR/arm/$odex.tmp"
    run_su chown root:root "$TARGET_DIR/arm/$odex.tmp"
    run_su chmod 0644 "$TARGET_DIR/arm/$odex.tmp"
    run_su chcon u:object_r:system_file:s0 "$TARGET_DIR/arm/$odex.tmp"
    run_su mv "$TARGET_DIR/arm/$odex.tmp" "$TARGET_DIR/arm/$odex"
  done
fi

# Restore or clean up DD-5 boot hook (never touches M7 oem-iptables-init.sh)
has_orig_ir=$(adb_run 15 shell "su 0 ls $ORIG_DIR/install-recovery.sh" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_orig_ir" ] && ! echo "$has_orig_ir" | grep -q "No such file"; then
  run_su cp "$ORIG_DIR/install-recovery.sh" /system/bin/install-recovery.sh.tmp
  run_su chown root:shell /system/bin/install-recovery.sh.tmp
  run_su chmod 0755 /system/bin/install-recovery.sh.tmp
  run_su chcon u:object_r:system_file:s0 /system/bin/install-recovery.sh.tmp
  run_su mv /system/bin/install-recovery.sh.tmp /system/bin/install-recovery.sh
else
  run_su rm -f /system/bin/install-recovery.sh || true
fi
run_su rm -f /system/bin/baobao-failover-hook.sh || true

run_su mount -o remount,ro /system

run_su rm -f /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex || true

# Restore app data if backed up
has_data=$(adb_run 15 shell "su 0 ls -d $ORIG_DIR/data" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_data" ] && ! echo "$has_data" | grep -q "No such file"; then
  run_su rm -rf "$DATA_DIR"
  run_su cp -a "$ORIG_DIR/data" "$DATA_DIR"
fi

new_md5=$(adb_run 30 shell "md5 $TARGET_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
[ "$new_md5" = "$orig_md5" ] || {
  echo "ROLLBACK_FAIL: restored md5 mismatch ($new_md5 != $orig_md5)" >&2
  exit 1
}

run_su rm -f "$FAILOVER_DIR/armed" "$FAILOVER_DIR/boot_count" "$FAILOVER_DIR/healthy" || true
echo "ROLLBACK_OK: restored $TARGET_APK (md5=$new_md5)"
exit 0
