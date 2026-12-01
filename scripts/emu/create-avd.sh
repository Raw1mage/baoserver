#!/usr/bin/env bash
# create-avd.sh — task 1.3 of plan firmware/apk-mod-pipeline (DD-1 option B, DD-2).
# Creates the working AVD (API 22 armeabi-v7a, emulator 28.0.23 classic engine), boots it
# headless, installs com.lanbao.rk3229.service + the stock APK, launches the stock app and
# records a crash / dlopen receipt. Emulator only: never talks to the real device.
# Usage: create-avd.sh [--keep-running] [--observe <s>] [--wipe] [--apk <built app.apk>]
#   --apk installs a scripts/apk/build.sh output instead of the stock APK (its build-manifest.json
#   must sit next to it; emu_only builds are allowed here because this is the emulator).
# Exit: 0 app survived observation | 1 boot/install failed | 4 app crash-loops (see receipt)
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SDK="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-emu"
SYS="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-system"
OUT="$REPO/work/emu"
EMU="$SDK/emulator-optB/emulator"
ADB="$SDK/platform-tools/adb"
AVD=baobao-api22-armv7
PORT="${EMU_PORT:-5584}"; SER="emulator-$PORT"
STOCK_APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
VENDOR_APK="$SYS/app/lanbaoRk3229Service/lanbaoRk3229Service.apk"
PKG=com.cmcm.xiaobao.speaker.taiwan
KEEP=0; OBSERVE=180; WIPE=0; CUSTOM_APK=0; EXTRA_ARGS="${EMU_EXTRA_ARGS:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --keep-running) KEEP=1; shift ;;
    --observe) OBSERVE="$2"; shift 2 ;;
    --wipe) WIPE=1; shift ;;
    --apk) STOCK_APK="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; CUSTOM_APK=1; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done

export ANDROID_SDK_ROOT="$SDK" ANDROID_HOME="$SDK" ANDROID_AVD_HOME="$SCR/avd" ANDROID_EMULATOR_HOME="$SCR"
export TMPDIR="$SCR/tmp"
mkdir -p -m 700 "$SCR" "$TMPDIR" "$ANDROID_AVD_HOME"; mkdir -p "$OUT" "$SDK/platforms"
[ -x "$EMU" ] || { echo "emulator option B missing; run setup-sdk.sh --option B" >&2; exit 1; }
if [ "$CUSTOM_APK" = 1 ]; then
  [ -f "$(dirname "$STOCK_APK")/build-manifest.json" ] || { echo "--apk needs build-manifest.json beside it" >&2; exit 1; }
else
(cd "$REPO/backups" && grep -E 'xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk$' sha256sums.txt | sha256sum -c --quiet) \
  || { echo "RECON_PRISTINE_MISMATCH stock apk" >&2; exit 1; }
fi
[ -s "$VENDOR_APK" ] || { echo "vendor apk missing; run extract-system.sh" >&2; exit 1; }

# ---- AVD (same layout as the setup-sdk probe AVD) ----
D="$ANDROID_AVD_HOME/$AVD.avd"
if [ ! -f "$D/config.ini" ] || [ "$WIPE" = 1 ]; then
  rm -rf "$D"; mkdir -p "$D"
  cp "$SDK/system-images/android-22/default/armeabi-v7a/userdata.img" "$D/userdata.img"
  printf 'avd.ini.encoding=UTF-8\npath=%s\ntarget=android-22\n' "$D" >"$ANDROID_AVD_HOME/$AVD.ini"
  cat >"$D/config.ini" <<CFG
AvdId=$AVD
avd.ini.displayname=$AVD
abi.type=armeabi-v7a
hw.cpu.arch=arm
image.sysdir.1=system-images/android-22/default/armeabi-v7a/
tag.id=default
hw.ramSize=1024
vm.heapSize=128
hw.lcd.width=768
hw.lcd.height=1280
hw.lcd.density=320
hw.gpu.enabled=yes
hw.gpu.mode=swiftshader_indirect
hw.audioInput=yes
hw.audioOutput=yes
hw.keyboard=yes
disk.dataPartition.size=2G
CFG
fi

STAMP=$(date -u +%Y%m%dT%H%M%SZ); R="$OUT/avd-$STAMP"; mkdir -p "$R"
# raw logcat can carry device ids / tokens -> untracked secret dir only
RAW="$REPO/work/recon/secret/emu-raw/avd-$STAMP"; mkdir -p -m 700 "$REPO/work/recon/secret/emu-raw" "$RAW"
# audio: default -no-audio; EMU_AUDIO=<backend> (e.g. pa, M2 mic input) enables host audio via that backend
AUDIO_ARGS="-no-audio"; [ -n "${EMU_AUDIO:-}" ] && AUDIO_ARGS="-audio $EMU_AUDIO"
EPID=""
cleanup() { if [ "$KEEP" = 0 ]; then "$ADB" -s "$SER" emu kill >/dev/null 2>&1 || true; sleep 3; [ -n "$EPID" ] && kill "$EPID" 2>/dev/null || true; fi; }
trap cleanup EXIT
# retry-on-boot-crash: emulator 28.0.23 occasionally segfaults before boot_completed (M1-fix run 081240Z);
# an exit before boot is retried up to BOOT_RETRIES times on a fresh copy of the same wiped userdata.
BOOT_RETRIES="${BOOT_RETRIES:-2}"; attempt=0; boot_s=-1
while :; do
  t0=$(date +%s)
  # shellcheck disable=SC2086
  "$EMU" -avd "$AVD" -no-window $AUDIO_ARGS -no-boot-anim -no-snapshot -gpu swiftshader_indirect \
    -port "$PORT" $EXTRA_ARGS >"$R/emulator.log" 2>&1 &
  EPID=$!
  echo "$EPID" >"$SCR/emulator-$PORT.pid"
  died=0
  while [ $(( $(date +%s) - t0 )) -lt 1200 ]; do
    kill -0 "$EPID" 2>/dev/null || { died=1; break; }
    if [ "$("$ADB" -s "$SER" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; then boot_s=$(( $(date +%s) - t0 )); break; fi
    sleep 5
  done
  [ "$boot_s" -ge 0 ] && break
  if [ "$died" = 1 ] && [ "$attempt" -lt "$BOOT_RETRIES" ]; then
    attempt=$((attempt + 1)); cp "$R/emulator.log" "$R/emulator-crash-$attempt.log"
    echo "emulator exited before boot (attempt $attempt, see $R/emulator-crash-$attempt.log); retrying" >&2
    [ "$WIPE" = 1 ] && cp "$SDK/system-images/android-22/default/armeabi-v7a/userdata.img" "$D/userdata.img"
    rm -f "$D"/*.lock 2>/dev/null || true; sleep 3; continue
  fi
  [ "$died" = 1 ] && { echo "emulator exited (see $R/emulator.log)" >&2; exit 1; }
  echo "boot timeout" >&2; exit 1
done
echo "$attempt" >"$R/boot-retries.txt"
sleep 20   # let package manager settle

# optional hook (emulator only), e.g. emu-mitm.sh installs its CA here: called with serial + adb path
if [ -n "${PRE_INSTALL_HOOK:-}" ]; then "$PRE_INSTALL_HOOK" "$SER" "$ADB" >"$R/pre-install-hook.log" 2>&1 || { echo "pre-install hook failed (see $R/pre-install-hook.log)" >&2; exit 1; }; fi
# ---- install (emulator only) ----
inst() { "$ADB" -s "$SER" install -r "$1" >"$R/install-$2.log" 2>&1; grep -q Success "$R/install-$2.log"; }
inst "$VENDOR_APK" rk3229service || { echo "vendor install failed" >&2; exit 1; }
inst "$STOCK_APK" stock || { echo "stock install failed (see $R/install-stock.log)" >&2; exit 1; }

# ---- launch + observe ----
"$ADB" -s "$SER" logcat -c
"$ADB" -s "$SER" logcat -v threadtime >"$RAW/logcat.txt" 2>&1 &
LPID=$!
"$ADB" -s "$SER" shell am start -n "$PKG/com.cmcm.xiaobao.speaker.activity.MainActivity" >"$R/am-start.log" 2>&1 || true
sleep "$OBSERVE"
"$ADB" -s "$SER" shell dumpsys activity activities 2>/dev/null | grep -E 'mResumedActivity|mFocusedActivity' >"$R/top-activity-1.txt" || true
if [ "${RELAUNCH_AFTER:-0}" -gt 0 ]; then
  # second launch after the app finished its async init (emulator only): separates a startup race from a hard crash
  "$ADB" -s "$SER" shell am start -n "$PKG/com.cmcm.xiaobao.speaker.activity.MainActivity" >"$R/am-start-2.log" 2>&1 || true
  sleep "$RELAUNCH_AFTER"
  "$ADB" -s "$SER" shell dumpsys activity activities 2>/dev/null | grep -E 'mResumedActivity|mFocusedActivity' >"$R/top-activity-2.txt" || true
fi
"$ADB" -s "$SER" shell ps >"$R/ps.txt" 2>&1 || true
"$ADB" -s "$SER" shell dumpsys activity processes >"$R/processes.txt" 2>&1 || true
kill "$LPID" 2>/dev/null || true; wait "$LPID" 2>/dev/null || true

chmod 600 "$RAW/logcat.txt"
INSTALLED_APK="$STOCK_APK" python3 - "$R" "$PKG" "$boot_s" "$OBSERVE" "$STAMP" "$RAW" <<'PY'
import json, re, sys, os
r, pkg, boot_s, obs, stamp, raw = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.argv[6]
lc = open(os.path.join(raw, "logcat.txt"), encoding="utf-8", errors="replace").read().splitlines()
ps = open(os.path.join(r, "ps.txt"), encoding="utf-8", errors="replace").read()
fatal = [l for l in lc if "FATAL EXCEPTION" in l or "AndroidRuntime: Process:" in l]
causes = [l.split("AndroidRuntime:", 1)[1].strip() for l in lc
          if "AndroidRuntime:" in l and re.search(r"(Exception|Error)(:|$)", l) and "\tat " not in l][:20]
died = [l for l in lc if re.search(r"Process " + re.escape(pkg) + r"[^ ]* \(pid \d+\) has died", l)]
anr = [l for l in lc if "ANR in " + pkg in l]
dl = [l for l in lc if re.search(r"dlopen|UnsatisfiedLinkError|couldn't find \"lib|loadLibrary|Library .* not found", l)]
dl_fail = [l for l in dl if re.search(r"UnsatisfiedLinkError|failed|couldn't find|not found", l, re.I)]
svc_missing = sorted({m.group(1) for l in lc for m in [re.search(r"Unable to start service Intent \{[^}]*cmp=([^ }]+)", l)] if m})
procs = sorted({p.split()[-1] for p in ps.splitlines() if pkg in p})
import hashlib
apk = os.environ.get("INSTALLED_APK", "")
rec = {"plan": "firmware/apk-mod-pipeline", "task": "1.3", "stamp": stamp,
       "installed_apk_sha256": hashlib.sha256(open(apk, "rb").read()).hexdigest() if apk else None, "emulator": "28.0.23 (option B)",
       "time_to_boot_s": boot_s, "observe_s": obs, "processes_alive_at_end": procs,
       "fatal_exceptions": len(fatal), "fatal_causes": sorted(set(causes))[:12],
       "process_deaths": len(died), "anr": len(anr), "dlopen_lines": len(dl), "dlopen_failures": dl_fail[:20],
       "unstartable_services": svc_missing, "logcat_lines": len(lc)}
# a FATAL in Application/Activity start counts even if the app's own uncaught handler keeps the pid alive
start_fatal = any("Unable to create application" in c or "Unable to start activity" in c for c in causes)
force_fin = [l for l in lc if "Force finishing activity" in l and pkg + "/" in l]
rec["main_activity_force_finished"] = len(force_fin)
def top(n):
    p = os.path.join(r, "top-activity-%d.txt" % n)
    return open(p).read().strip() if os.path.exists(p) else None
rec["top_activity_after_observe"] = top(1); rec["top_activity_after_relaunch"] = top(2)
rec["main_activity_resumed_after_observe"] = "MainActivity" in (top(1) or "")
disp = [m.group(1) for l in lc for m in [re.search(r"Displayed " + re.escape(pkg) + r"/\S*MainActivity: \+(\S+)", l)] if m]
rec["main_activity_displayed"] = disp[:3]   # ActivityManager launch-to-first-draw time(s), e.g. "2s345ms"
rec["main_activity_resumed_after_relaunch"] = ("MainActivity" in (top(2) or "")) if top(2) is not None else None
start_fatal = start_fatal or bool(force_fin)
rec["verdict"] = ("crash-loop" if len(died) >= 3 and not procs else
                  "fatal-at-start" if start_fatal else ("running" if procs else "not-running"))
json.dump(rec, open(os.path.join(r, "receipt.json"), "w"), indent=1, ensure_ascii=False)
print(json.dumps({k: rec[k] for k in ("verdict", "time_to_boot_s", "processes_alive_at_end", "fatal_exceptions",
                                       "process_deaths", "anr", "dlopen_lines", "unstartable_services")}, ensure_ascii=False))
sys.exit(0 if rec["verdict"] == "running" else 4)
PY
