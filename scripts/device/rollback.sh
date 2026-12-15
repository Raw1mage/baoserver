#!/usr/bin/env bash
# rollback.sh — task 5.2 of plan firmware/apk-mod-pipeline (DD-4/DD-5 Path B).
# Restores the original APK, optional arm/*.odex, essential app data (via busybox tar -xf),
# and install-recovery.sh from /data/local/baobao-failover/orig/ atomically using su 0 (NEVER adb root).
# Wraps every $ADB invocation with timeout -k 3 <sec> ... < /dev/null and UtilAcceptVsock retry.
# Android 5.1.1 compatible: uses busybox tar, toolbox chown/chmod/chcon/restorecon (no cp -a/head/sort).
# Usage: rollback.sh [--dry-run] [--expected-md5 <hex>]
# Exit: 0 restored | 1 failed | 2 adb unreachable | 64 usage
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
PKG="com.cmcm.xiaobao.speaker.taiwan"
FAILOVER_DIR="/data/local/baobao-failover"
ORIG_DIR="$FAILOVER_DIR/orig"
ORIG_APK="$ORIG_DIR/xiaobaoTWSpeaker.apk"
ORIG_TAR="$ORIG_DIR/appdata-essential.tar"
TARGET_DIR="/system/app/xiaobaoTWSpeaker"
TARGET_APK="$TARGET_DIR/xiaobaoTWSpeaker.apk"
DATA_DIR="/data/data/$PKG"
HOST_PRISTINE="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-device"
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

mkdir -p -m 700 "$SCR"

adb_run() {
  local sec="$1"; shift
  local attempt=0 out rc=0 err_file
  err_file=$(TMPDIR="$SCR" mktemp)
  while :; do
    out=$(timeout -k 3 "$sec" "$ADB" -s "$SERIAL" "$@" </dev/null 2>"$err_file") && rc=0 || rc=$?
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
  8. If $ORIG_TAR present: verify busybox, extract uid from dumpsys package $PKG,
     am force-stop $PKG, busybox tar -xf $ORIG_TAR into $DATA_DIR, chown -R uid:uid shared_prefs/databases/files (not lib),
     restorecon -R $DATA_DIR, am start MainActivity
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

# Restore essential app data via busybox tar if backed up
has_tar=$(adb_run 15 shell "su 0 ls $ORIG_TAR" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_tar" ] && ! echo "$has_tar" | grep -q "No such file"; then
  bb_ok=$(adb_run 10 shell "sh -c 'command -v busybox'" 2>/dev/null | tr -d '\r' || true)
  [ -n "$bb_ok" ] || { echo "ROLLBACK_FAIL: busybox missing on device" >&2; exit 1; }
  pkg_dump=$(adb_run 20 shell "dumpsys package $PKG" 2>/dev/null | tr -d '\r' || true)
  uid=$(printf '%s\n' "$pkg_dump" | sed -n 's/.*userId=\([0-9][0-9]*\).*/\1/p' | head -n 1)
  [ -n "$uid" ] || { echo "ROLLBACK_FAIL: could not parse numeric userId for $PKG" >&2; exit 1; }
  run_su am force-stop "$PKG"
  adb_run 30 shell "su 0 sh -c 'cd $DATA_DIR && busybox tar -xf $ORIG_TAR'" >/dev/null
  adb_run 30 shell "su 0 sh -c 'cd $DATA_DIR && for d in shared_prefs databases files; do [ -e \"\$d\" ] && busybox chown -R ${uid}:${uid} \"\$d\"; done'" >/dev/null
  adb_run 20 shell "su 0 restorecon -R $DATA_DIR" >/dev/null 2>&1 || true
  run_su am start -n "$PKG/com.cmcm.xiaobao.speaker.activity.MainActivity"
fi

new_md5=$(adb_run 30 shell "md5 $TARGET_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
[ "$new_md5" = "$orig_md5" ] || {
  echo "ROLLBACK_FAIL: restored md5 mismatch ($new_md5 != $orig_md5)" >&2
  exit 1
}

run_su rm -f "$FAILOVER_DIR/armed" "$FAILOVER_DIR/boot_count" "$FAILOVER_DIR/healthy" || true
echo "ROLLBACK_OK: restored $TARGET_APK (md5=$new_md5)"
exit 0
