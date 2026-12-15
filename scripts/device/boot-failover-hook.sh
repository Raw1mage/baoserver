#!/system/bin/sh
# boot-failover-hook.sh — DD-5 Path B boot-time auto-rollback hook.
# Installed at /system/bin/baobao-failover-hook.sh and invoked by /system/bin/install-recovery.sh
# (init.rc: service flash_recovery /system/bin/install-recovery.sh).
# Independent of target APK and M7 /system/bin/oem-iptables-init.sh.
# Android 5.1.1 compatible: uses /system/bin + /system/xbin + busybox tar (no cp -a, head, sort, tar --exclude).
# Supports host-side `--dry-run` for offline syntax/behavior inspection.

if [ "${1:-}" = "--dry-run" ]; then
  cat <<'EOF'
[DRY-RUN] boot-failover-hook.sh (DD-5 Path B)
  state_dir=/data/local/baobao-failover
  1. If $state_dir/armed absent -> exit 0 (no-op)
  2. If $state_dir/healthy present -> boot_count=0, rm armed, exit 0
  3. Else increment boot_count; if boot_count >= 2:
     - remount /system rw
     - atomic restore orig/xiaobaoTWSpeaker.apk -> /system/app/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk
     - restore orig/arm/*.odex (if present)
     - clear /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex
     - restore orig/appdata-essential.tar -> /data/data/com.cmcm.xiaobao.speaker.taiwan via busybox tar -xf (without touching lib symlink)
     - remount /system ro, rm armed/boot_count, sync, reboot
EOF
  exit 0
fi

PATH=/system/bin:/system/xbin
export PATH

STATE_DIR=/data/local/baobao-failover
ORIG_DIR="$STATE_DIR/orig"
ORIG_TAR="$ORIG_DIR/appdata-essential.tar"
ARMED="$STATE_DIR/armed"
HEALTHY="$STATE_DIR/healthy"
COUNT_FILE="$STATE_DIR/boot_count"
LOG="$STATE_DIR/boot-failover.log"
TARGET_DIR=/system/app/xiaobaoTWSpeaker
TARGET_APK="$TARGET_DIR/xiaobaoTWSpeaker.apk"
DATA_DIR=/data/data/com.cmcm.xiaobao.speaker.taiwan

# Fail-open if state dir or armed flag is absent.
[ -d "$STATE_DIR" ] || exit 0
[ -f "$ARMED" ] || exit 0

if [ -f "$HEALTHY" ]; then
  echo 0 > "$COUNT_FILE"
  /system/bin/rm -f "$ARMED"
  /system/bin/sync
  echo "healthy_disarmed" >> "$LOG"
  exit 0
fi

COUNT=0
if [ -f "$COUNT_FILE" ]; then
  COUNT=$(/system/bin/cat "$COUNT_FILE" 2>/dev/null)
  case "$COUNT" in
    ''|*[!0-9]*) COUNT=0 ;;
  esac
fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "$COUNT_FILE"
/system/bin/sync
echo "unhealthy_boot count=$COUNT" >> "$LOG"

if [ "$COUNT" -lt 2 ]; then
  exit 0
fi

# Two consecutive boots without healthy marker -> restore original APK, odex, and essential app data.
if [ ! -f "$ORIG_DIR/xiaobaoTWSpeaker.apk" ]; then
  echo "restore_aborted_missing_orig" >> "$LOG"
  exit 0
fi

/system/bin/mount -o remount,rw /system
/system/bin/cp "$ORIG_DIR/xiaobaoTWSpeaker.apk" "${TARGET_APK}.tmp"
/system/bin/chown 0:0 "${TARGET_APK}.tmp"
/system/bin/chmod 0644 "${TARGET_APK}.tmp"
/system/bin/chcon u:object_r:system_file:s0 "${TARGET_APK}.tmp" 2>/dev/null
/system/bin/sync
/system/bin/mv "${TARGET_APK}.tmp" "$TARGET_APK"

if [ -d "$ORIG_DIR/arm" ]; then
  /system/bin/mkdir -p "$TARGET_DIR/arm"
  for f in "$ORIG_DIR/arm"/*.odex; do
    [ -f "$f" ] || continue
    bn="${f##*/}"
    /system/bin/cp "$f" "$TARGET_DIR/arm/$bn.tmp"
    /system/bin/chown 0:0 "$TARGET_DIR/arm/$bn.tmp"
    /system/bin/chmod 0644 "$TARGET_DIR/arm/$bn.tmp"
    /system/bin/chcon u:object_r:system_file:s0 "$TARGET_DIR/arm/$bn.tmp" 2>/dev/null
    /system/bin/mv "$TARGET_DIR/arm/$bn.tmp" "$TARGET_DIR/arm/$bn"
  done
fi

/system/bin/mount -o remount,ro /system

/system/bin/rm -f /data/dalvik-cache/arm/system@app@xiaobaoTWSpeaker@xiaobaoTWSpeaker.apk@classes*.dex 2>/dev/null

if [ -s "$ORIG_TAR" ] && [ -d "$DATA_DIR" ] && command -v busybox >/dev/null 2>&1; then
  cd "$DATA_DIR" && busybox tar -xf "$ORIG_TAR"
  uid=$(busybox stat -c '%u' "$DATA_DIR" 2>/dev/null)
  case "$uid" in
    ''|*[!0-9]*) uid="" ;;
  esac
  if [ -n "$uid" ]; then
    for d in shared_prefs databases files; do
      [ -e "$DATA_DIR/$d" ] && busybox chown -R "${uid}:${uid}" "$DATA_DIR/$d" 2>/dev/null
    done
  fi
  /system/bin/restorecon -R "$DATA_DIR" 2>/dev/null
fi

/system/bin/rm -f "$ARMED" "$COUNT_FILE"
/system/bin/sync
echo "auto_rollback_triggered count=$COUNT" >> "$LOG"
/system/bin/reboot
exit 0
