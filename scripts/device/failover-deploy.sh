#!/usr/bin/env bash
# failover-deploy.sh — task 5.4 of plan firmware/apk-mod-pipeline (A5, Path B).
# Guarded Path B deploy:
#   1. Manifest gate: build-manifest.json exists, emu_only=false, sha256 matches APK.
#   2. Receipt gate: emulator regression receipt verdict=pass and sha256 matches APK.
#   3. Storage gate (DD-7): /data has >= 300 MiB free.
#   4. Backup gate: stage stock APK, optional arm/*.odex, /data/data/<pkg>, and any existing
#      /system/bin/install-recovery.sh to /data/local/baobao-failover/orig/ (verify stock APK md5).
#   5. Atomic Path B swap under /system (su 0, NEVER adb root) + install DD-5 boot-failover-hook.sh
#      (invoked by install-recovery.sh without touching M7 oem-iptables-init.sh) + clear dalvik-cache.
#   6. Post-reboot health gate: NEVER stamps healthy on old pre-reboot process. With --reboot,
#      reboots device, waits for boot_completed (<=180s), runs health-check.sh --write-marker,
#      and triggers rollback.sh + reboot on failure.
# Wraps every $ADB invocation with timeout -k 3 <sec> ... < /dev/null.
# Usage: failover-deploy.sh --apk <path> --receipt <json> [--reboot] [--dry-run]
# Exit: 0 ok | 1 failed | 2 adb unreachable / storage not-run | 64 usage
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
PRISTINE_APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
HOOK_SRC="$REPO/scripts/device/boot-failover-hook.sh"
MIN_DATA_KIB=307200 # 300 MiB (DD-7)
T_HEALTH=180

APK=""
RECEIPT=""
DRY_RUN=0
DO_REBOOT=0

while [ $# -gt 0 ]; do
  case "$1" in
    --apk) APK="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; shift 2 ;;
    --receipt) RECEIPT="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; shift 2 ;;
    --reboot) DO_REBOOT=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 64 ;;
  esac
done

[ -n "$APK" ] && [ -n "$RECEIPT" ] || { echo "usage: failover-deploy.sh --apk <path> --receipt <json> [--reboot] [--dry-run]" >&2; exit 64; }
[ -s "$APK" ] || { echo "DEPLOY_FAIL: apk missing: $APK" >&2; exit 1; }
[ -s "$RECEIPT" ] || { echo "DEPLOY_FAIL: receipt missing: $RECEIPT" >&2; exit 1; }
[ -s "$HOOK_SRC" ] || { echo "DEPLOY_FAIL: boot hook missing: $HOOK_SRC" >&2; exit 1; }
MANIFEST="$(dirname "$APK")/build-manifest.json"
[ -s "$MANIFEST" ] || { echo "DEPLOY_FAIL: build-manifest.json missing next to $APK" >&2; exit 1; }

APK_SHA256=$(sha256sum "$APK" | awk '{print $1}')
APK_MD5=$(md5sum "$APK" | awk '{print $1}')
PRISTINE_MD5=$(md5sum "$PRISTINE_APK" | awk '{print $1}')

# ---- Gate 1 & 2: Manifest + Receipt (offline) ----
python3 - "$MANIFEST" "$RECEIPT" "$APK_SHA256" <<'PY'
import json, sys
man = json.load(open(sys.argv[1]))
rec = json.load(open(sys.argv[2]))
sha = sys.argv[3]
if man.get("emu_only") is True:
    raise SystemExit("DEPLOY_BLOCKED: build-manifest emu_only=true (DD-11)")
if man.get("apk_sha256") != sha:
    raise SystemExit(f"DEPLOY_BLOCKED: manifest sha256 mismatch ({man.get('apk_sha256')} != {sha})")
if rec.get("verdict") != "pass":
    raise SystemExit(f"DEPLOY_BLOCKED: receipt verdict={rec.get('verdict')} (must be pass)")
if rec.get("apk_sha256") != sha:
    raise SystemExit(f"DEPLOY_BLOCKED: receipt sha256 mismatch ({rec.get('apk_sha256')} != {sha})")
print(f"GATES_OK: sha256={sha} patches={man.get('patches')}")
PY

adb_run() {
  local sec="$1"; shift
  timeout -k 3 "$sec" "$ADB" -s "$SERIAL" "$@" </dev/null
}

run_su() {
  adb_run 30 shell "su 0 $*" >/dev/null
}

if [ "$DRY_RUN" = 1 ]; then
  cat <<EOF
[DRY-RUN] failover-deploy.sh target=$SERIAL reboot=$DO_REBOOT
  apk=$APK (md5=$APK_MD5 sha256=$APK_SHA256)
  receipt=$RECEIPT (verdict=pass)
  pristine_md5=$PRISTINE_MD5
  device_steps (all adb calls wrapped in timeout -k 3 <sec> ... < /dev/null):
    1. Verify adb get-state == device and su 0 id contains uid=0
    2. Check /data free >= ${MIN_DATA_KIB} KiB (DD-7)
    3. Stage stock APK -> $ORIG_APK (verify md5 == $PRISTINE_MD5), optional arm/*.odex -> $ORIG_DIR/arm/,
       $DATA_DIR -> $ORIG_DIR/data/, and existing /system/bin/install-recovery.sh -> $ORIG_DIR/install-recovery.sh
    4. Push candidate APK + boot-failover-hook.sh to /data/local/tmp/baobao-deploy/
    5. su 0 mount -o remount,rw /system
    6. Atomic copy + chown root:root + chmod 0644 + chcon system_file + sync + mv -> $TARGET_APK
    7. Install /system/bin/baobao-failover-hook.sh (0755) + /system/bin/install-recovery.sh wrapper (preserving M7 oem-iptables-init.sh)
    8. su 0 mount -o remount,ro /system
    9. Clear /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex
   10. Verify md5 $TARGET_APK == $APK_MD5
   11. Arm failover ($FAILOVER_DIR/armed, boot_count=0, rm healthy)
   12. Post-reboot gate: if --reboot, reboot + wait <=${T_HEALTH}s + health-check.sh --write-marker (rollback + reboot on failure);
       otherwise leave armed for manual reboot (NEVER stamps healthy on pre-reboot process)
EOF
  exit 0
fi

# ---- Gate 3 & 4: Device reachability, root, storage, stock backup ----
st=$(adb_run 15 get-state 2>/dev/null | tr -d '\r' || true)
[ "$st" = "device" ] || { echo "DEPLOY_UNREACHABLE: adb state='$st'" >&2; exit 2; }

su_id=$(adb_run 10 shell "su 0 id" 2>/dev/null | tr -d '\r' || true)
echo "$su_id" | grep -q "uid=0" || { echo "DEPLOY_FAIL: su 0 id did not return uid=0 ($su_id)" >&2; exit 1; }

free_kib=$(adb_run 15 shell "df /data" 2>/dev/null | tr -d '\r' | awk 'NR==2 {print $4}' | tr -dc '0-9' || true)
if [ -z "$free_kib" ] || [ "$free_kib" -lt "$MIN_DATA_KIB" ]; then
  echo "DEPLOY_NOT_RUN: /data free KiB='$free_kib' < $MIN_DATA_KIB (DD-7)" >&2
  exit 2
fi

run_su mkdir -p "$ORIG_DIR"
run_su chmod 0700 "$FAILOVER_DIR" "$ORIG_DIR"

orig_md5=$(adb_run 30 shell "su 0 md5 $ORIG_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
if [ -z "$orig_md5" ]; then
  run_su cp "$TARGET_APK" "$ORIG_APK"
  orig_md5=$(adb_run 30 shell "su 0 md5 $ORIG_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
fi
[ "$orig_md5" = "$PRISTINE_MD5" ] || {
  echo "DEPLOY_FAIL: orig backup md5 mismatch ($orig_md5 != $PRISTINE_MD5)" >&2
  exit 1
}

# Back up optional arm/*.odex if present
has_odex=$(adb_run 15 shell "ls $TARGET_DIR/arm/*.odex" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_odex" ] && ! echo "$has_odex" | grep -q "No such file"; then
  run_su mkdir -p "$ORIG_DIR/arm"
  run_su cp -a "$TARGET_DIR/arm/"* "$ORIG_DIR/arm/"
fi

# Back up /data/data/<pkg> (PMS wipes app data on /system signer change)
has_data=$(adb_run 15 shell "su 0 ls -d $DATA_DIR" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_data" ] && ! echo "$has_data" | grep -q "No such file"; then
  run_su rm -rf "$ORIG_DIR/data"
  run_su cp -a "$DATA_DIR" "$ORIG_DIR/data"
fi

# Back up existing /system/bin/install-recovery.sh if present
has_ir=$(adb_run 15 shell "ls /system/bin/install-recovery.sh" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_ir" ] && ! echo "$has_ir" | grep -q "No such file"; then
  if [ -z "$(adb_run 15 shell "su 0 ls $ORIG_DIR/install-recovery.sh" 2>/dev/null | tr -d '\r' || true)" ]; then
    run_su cp /system/bin/install-recovery.sh "$ORIG_DIR/install-recovery.sh"
  fi
fi

# ---- Push & atomic Path B swap + DD-5 boot hook ----
STAGE="/data/local/tmp/baobao-deploy"
adb_run 15 shell "mkdir -p $STAGE" >/dev/null
adb_run 120 push "$APK" "$STAGE/xiaobaoTWSpeaker.apk.new" >/dev/null
adb_run 30 push "$HOOK_SRC" "$STAGE/baobao-failover-hook.sh" >/dev/null

run_su mount -o remount,rw /system
trap 'adb_run 15 shell "su 0 mount -o remount,ro /system" >/dev/null 2>&1 || true' EXIT

run_su cp "$STAGE/xiaobaoTWSpeaker.apk.new" "${TARGET_APK}.tmp"
run_su chown root:root "${TARGET_APK}.tmp"
run_su chmod 0644 "${TARGET_APK}.tmp"
run_su chcon u:object_r:system_file:s0 "${TARGET_APK}.tmp"
run_su sync
run_su mv "${TARGET_APK}.tmp" "$TARGET_APK"

run_su cp "$STAGE/baobao-failover-hook.sh" /system/bin/baobao-failover-hook.sh.tmp
run_su chown root:shell /system/bin/baobao-failover-hook.sh.tmp
run_su chmod 0755 /system/bin/baobao-failover-hook.sh.tmp
run_su chcon u:object_r:system_file:s0 /system/bin/baobao-failover-hook.sh.tmp
run_su mv /system/bin/baobao-failover-hook.sh.tmp /system/bin/baobao-failover-hook.sh

adb_run 15 shell "su 0 sh -c 'printf \"#!/system/bin/sh\n/system/bin/baobao-failover-hook.sh\n\" > /system/bin/install-recovery.sh.tmp'" >/dev/null
run_su chown root:shell /system/bin/install-recovery.sh.tmp
run_su chmod 0755 /system/bin/install-recovery.sh.tmp
run_su chcon u:object_r:system_file:s0 /system/bin/install-recovery.sh.tmp
run_su mv /system/bin/install-recovery.sh.tmp /system/bin/install-recovery.sh

run_su mount -o remount,ro /system
adb_run 15 shell "rm -rf $STAGE" >/dev/null || true

run_su rm -f /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex || true

live_md5=$(adb_run 30 shell "md5 $TARGET_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
[ "$live_md5" = "$APK_MD5" ] || {
  echo "DEPLOY_FAIL: live md5 mismatch ($live_md5 != $APK_MD5); invoking rollback" >&2
  ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/rollback.sh"
  exit 1
}

# ---- Arm failover (never stamp healthy before reboot) ----
run_su touch "$FAILOVER_DIR/armed"
run_su rm -f "$FAILOVER_DIR/healthy"
adb_run 15 shell "su 0 sh -c 'echo 0 > $FAILOVER_DIR/boot_count'" >/dev/null

if [ "$DO_REBOOT" = 0 ]; then
  echo "DEPLOY_STAGED_REBOOT_REQUIRED: path=B sha256=$APK_SHA256 md5=$live_md5 armed=1 (reboot and run health-check.sh --write-marker after boot)"
  exit 0
fi

# ---- Post-reboot health gate ----
adb_run 15 reboot >/dev/null || true
sleep 10
t0=$(date +%s)
booted=0
while [ $(( $(date +%s) - t0 )) -lt "$T_HEALTH" ]; do
  adb_run 10 connect "$SERIAL" >/dev/null 2>&1 || true
  if [ "$(adb_run 10 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)" = "1" ]; then
    booted=1
    break
  fi
  sleep 5
done

if [ "$booted" = 0 ] || ! ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/health-check.sh" --write-marker; then
  echo "DEPLOY_FAIL: post-reboot health-check failed (booted=$booted); invoking rollback + reboot" >&2
  ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/rollback.sh"
  adb_run 15 reboot >/dev/null 2>&1 || true
  exit 1
fi

echo "DEPLOY_OK: path=B sha256=$APK_SHA256 md5=$live_md5 post_reboot_healthy=1"
exit 0
