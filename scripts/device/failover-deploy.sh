#!/usr/bin/env bash
# failover-deploy.sh — task 5.4 of plan firmware/apk-mod-pipeline (A5, Path B).
# Guarded Path B deploy for Android 5.1.1 (RK3229):
#   1. Manifest gate: build-manifest.json exists, emu_only=false, sha256 matches APK.
#   2. Receipt gate: emulator regression receipt verdict=pass and sha256 matches APK.
#   3. Storage gate (DD-7): parse `df /data` (K/M/G/KiB) >= 300 MiB free.
#   4. Backup gate: stage stock APK, optional arm/*.odex, essential app data (~7.3 MB via busybox tar -cf
#      to orig/appdata-essential.tar excluding Log/bugly/infoc/lldt/ofld/wakeupload/*.lock and lib symlink),
#      and any existing /system/bin/install-recovery.sh into /data/local/baobao-failover/orig/ without
#      touching unrelated M7 files. Verify archive contents before remounting /system.
#   5. Atomic Path B swap under /system (su 0, NEVER adb root) + install DD-5 boot-failover-hook.sh
#      + clear dalvik-cache.
#   6. Post-reboot gate (--reboot): wait <=180s for boot_completed=1, restore appdata-essential.tar if
#      PMS wiped /data/data/<pkg>/shared_prefs/orion_command_data.xml, relaunch MainActivity, then run
#      health-check.sh --write-marker (auto-rollback + reboot on failure).
# Wraps every $ADB invocation with timeout -k 3 <sec> ... < /dev/null and UtilAcceptVsock retry.
# Usage: failover-deploy.sh --apk <path> --receipt <json> [--reboot] [--dry-run]
# Exit: 0 ok | 1 failed | 2 adb unreachable / storage not-run | 64 usage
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
PRISTINE_APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
HOOK_SRC="$REPO/scripts/device/boot-failover-hook.sh"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-device"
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

mkdir -p -m 700 "$SCR"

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

parse_df_free_kib() {
  python3 - "$1" <<'PY'
import re, sys
lines = [l.strip() for l in sys.argv[1].splitlines() if l.strip()]
if len(lines) < 2:
    raise SystemExit(1)
parts = lines[1].split()
if len(parts) < 4:
    raise SystemExit(1)
m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([KMGT]?)", parts[3].upper())
if not m:
    raise SystemExit(1)
mult = {"": 1, "K": 1, "M": 1024, "G": 1024 * 1024, "T": 1024 * 1024 * 1024}[m.group(2)]
print(int(float(m.group(1)) * mult))
PY
}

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
[DRY-RUN] failover-deploy.sh target=$SERIAL reboot=$DO_REBOOT
  apk=$APK (md5=$APK_MD5 sha256=$APK_SHA256)
  receipt=$RECEIPT (verdict=pass)
  pristine_md5=$PRISTINE_MD5
  device_steps (all adb calls: timeout -k 3 <sec> ... < /dev/null + UtilAcceptVsock retry <=2):
    1. Verify adb get-state == device, su 0 id contains uid=0, and busybox is available
    2. Run 'df /data' (no -k), parse K/M/G/KiB on host, verify >= ${MIN_DATA_KIB} KiB (DD-7)
    3. Stage stock APK -> $ORIG_APK (verify md5 == $PRISTINE_MD5), optional arm/*.odex -> $ORIG_DIR/arm/,
       existing /system/bin/install-recovery.sh -> $ORIG_DIR/install-recovery.sh
    4. Archive essential app data (shared_prefs, databases, files/* excluding Log/bugly/infoc/lldt/ofld/wakeupload/*.lock,
       without touching lib symlink) via 'busybox tar -cf' -> $ORIG_TAR (0600), verify tar -tf contains
       shared_prefs/orion_command_data.xml and files/cmasr/wakeup_resource
    5. Push candidate APK (timeout 300s) + boot-failover-hook.sh to /data/local/tmp/baobao-deploy/
    6. su 0 mount -o remount,rw /system -> atomic swap $TARGET_APK + install boot hook -> remount ro
    7. Clear /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex
    8. Verify md5 $TARGET_APK == $APK_MD5; arm failover ($FAILOVER_DIR/armed, boot_count=0, rm healthy)
    9. Post-reboot gate (if --reboot): reboot + wait <=${T_HEALTH}s for boot_completed=1;
       if shared_prefs/orion_command_data.xml missing, parse userId from dumpsys package $PKG,
       am force-stop $PKG, busybox tar -xf $ORIG_TAR into $DATA_DIR, chown -R uid:uid shared_prefs/databases/files,
       restorecon -R, am start MainActivity, wait 15s, then health-check.sh --write-marker (rollback + reboot on fail)
EOF
  exit 0
fi

# ---- Gate 3 & 4: Device reachability, root, busybox, storage, stock backup ----
st=$(adb_run 15 get-state 2>/dev/null | tr -d '\r' || true)
[ "$st" = "device" ] || { echo "DEPLOY_UNREACHABLE: adb state='$st'" >&2; exit 2; }

su_id=$(adb_run 10 shell "su 0 id" 2>/dev/null | tr -d '\r' || true)
echo "$su_id" | grep -q "uid=0" || { echo "DEPLOY_FAIL: su 0 id did not return uid=0 ($su_id)" >&2; exit 1; }

bb_path=$(adb_run 10 shell "sh -c 'command -v busybox'" 2>/dev/null | tr -d '\r' || true)
[ -n "$bb_path" ] || { echo "DEPLOY_FAIL: busybox missing on device" >&2; exit 1; }

df_out=$(adb_run 15 shell "df /data" 2>/dev/null | tr -d '\r' || true)
free_kib=$(parse_df_free_kib "$df_out" || true)
if [ -z "$free_kib" ] || [ "$free_kib" -lt "$MIN_DATA_KIB" ]; then
  echo "DEPLOY_NOT_RUN: /data free KiB='$free_kib' < $MIN_DATA_KIB (DD-7, raw='$df_out')" >&2
  exit 2
fi

run_su mkdir -p "$ORIG_DIR"
run_su chmod 0700 "$FAILOVER_DIR" "$ORIG_DIR"

orig_exists=$(adb_run 15 shell "su 0 sh -c '[ -s $ORIG_APK ] && echo YES || echo NO'" 2>/dev/null | tr -d '\r' || true)
if [ "$orig_exists" != "YES" ]; then
  run_su cp "$TARGET_APK" "$ORIG_APK"
fi
orig_md5=$(adb_run 30 shell "su 0 md5 $ORIG_APK" 2>/dev/null | tr -d '\r' | awk '{print $1}' || true)
[ "$orig_md5" = "$PRISTINE_MD5" ] || {
  echo "DEPLOY_FAIL: orig backup md5 mismatch ($orig_md5 != $PRISTINE_MD5)" >&2
  exit 1
}

# Back up optional arm/*.odex if present
has_odex=$(adb_run 15 shell "ls $TARGET_DIR/arm/*.odex" 2>/dev/null | tr -d '\r' || true)
if [ -n "$has_odex" ] && ! echo "$has_odex" | grep -q "No such file"; then
  run_su mkdir -p "$ORIG_DIR/arm"
  for odex_path in $has_odex; do
    run_su cp "$odex_path" "$ORIG_DIR/arm/${odex_path##*/}"
  done
fi

# Archive essential app data via busybox tar (explicitly excluding Log/bugly/infoc/lldt/ofld/wakeupload/*.lock & lib)
adb_run 60 shell "su 0 sh -c 'cd $DATA_DIR && items=\"\"; [ -d shared_prefs ] && items=\"\$items shared_prefs\"; [ -d databases ] && items=\"\$items databases\"; if [ -d files ]; then for e in files/*; do [ -e \"\$e\" ] || continue; b=\"\${e##*/}\"; case \"\$b\" in Log|bugly|infoc|lldt|ofld|wakeupload|*.lock) continue ;; esac; items=\"\$items \$e\"; done; fi; [ -n \"\$items\" ] && busybox tar -cf $ORIG_TAR \$items && chmod 0600 $ORIG_TAR'" >/dev/null

tar_list=$(adb_run 30 shell "su 0 busybox tar -tf $ORIG_TAR" 2>/dev/null | tr -d '\r' || true)
echo "$tar_list" | grep -q "shared_prefs/orion_command_data.xml" || {
  echo "DEPLOY_FAIL: $ORIG_TAR missing shared_prefs/orion_command_data.xml" >&2
  exit 1
}
echo "$tar_list" | grep -q "files/cmasr/wakeup_resource" || {
  echo "DEPLOY_FAIL: $ORIG_TAR missing files/cmasr/wakeup_resource" >&2
  exit 1
}

# Back up existing /system/bin/install-recovery.sh if present
ir_exists=$(adb_run 15 shell "su 0 sh -c '[ -f /system/bin/install-recovery.sh ] && echo YES || echo NO'" 2>/dev/null | tr -d '\r' || true)
if [ "$ir_exists" = "YES" ]; then
  orig_ir_exists=$(adb_run 15 shell "su 0 sh -c '[ -f $ORIG_DIR/install-recovery.sh ] && echo YES || echo NO'" 2>/dev/null | tr -d '\r' || true)
  if [ "$orig_ir_exists" != "YES" ]; then
    run_su cp /system/bin/install-recovery.sh "$ORIG_DIR/install-recovery.sh"
  fi
fi

# ---- Push & atomic Path B swap + DD-5 boot hook ----
STAGE="/data/local/tmp/baobao-deploy"
adb_run 15 shell "mkdir -p $STAGE" >/dev/null
adb_run 300 push "$APK" "$STAGE/xiaobaoTWSpeaker.apk.new" >/dev/null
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

adb_run 15 shell "su 0 sh -c '(echo \"#!/system/bin/sh\"; echo \"/system/bin/baobao-failover-hook.sh\") > /system/bin/install-recovery.sh.tmp'" >/dev/null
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

# ---- Post-reboot binding-data restore + health gate ----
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

if [ "$booted" = 0 ]; then
  echo "DEPLOY_FAIL: device did not finish booting within ${T_HEALTH}s; invoking rollback + reboot" >&2
  ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/rollback.sh"
  adb_run 15 reboot >/dev/null 2>&1 || true
  exit 1
fi

# Check if Android 5.1.1 PMS wiped app data due to signer change; restore from appdata-essential.tar if missing
bind_state=$(adb_run 15 shell "su 0 sh -c '[ -s $DATA_DIR/shared_prefs/orion_command_data.xml ] && echo OK || echo MISSING'" 2>/dev/null | tr -d '\r' || true)
if [ "$bind_state" = "MISSING" ]; then
  pkg_dump=$(adb_run 20 shell "dumpsys package $PKG" 2>/dev/null | tr -d '\r' || true)
  uid=$(printf '%s\n' "$pkg_dump" | sed -n 's/.*userId=\([0-9][0-9]*\).*/\1/p' | head -n 1)
  if [ -z "$uid" ]; then
    echo "DEPLOY_FAIL: could not parse numeric userId for $PKG during post-reboot data restore; invoking rollback + reboot" >&2
    ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/rollback.sh"
    adb_run 15 reboot >/dev/null 2>&1 || true
    exit 1
  fi
  run_su am force-stop "$PKG"
  adb_run 30 shell "su 0 sh -c 'cd $DATA_DIR && busybox tar -xf $ORIG_TAR'" >/dev/null
  adb_run 30 shell "su 0 sh -c 'cd $DATA_DIR && for d in shared_prefs databases files; do [ -e \"\$d\" ] && busybox chown -R ${uid}:${uid} \"\$d\"; done'" >/dev/null
  adb_run 20 shell "su 0 restorecon -R $DATA_DIR" >/dev/null 2>&1 || true
  run_su am start -n "$PKG/com.cmcm.xiaobao.speaker.activity.MainActivity"
  sleep 15
fi

if ! ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/health-check.sh" --write-marker; then
  echo "DEPLOY_FAIL: post-reboot health-check failed; invoking rollback + reboot" >&2
  ADB="$ADB" SERIAL="$SERIAL" "$REPO/scripts/device/rollback.sh"
  adb_run 15 reboot >/dev/null 2>&1 || true
  exit 1
fi

echo "DEPLOY_OK: path=B sha256=$APK_SHA256 md5=$live_md5 post_reboot_healthy=1"
exit 0
