#!/usr/bin/env bash
# setup-sdk.sh — task 1.1 of plan firmware/apk-mod-pipeline (DD-1).
# User-space install of pinned Android SDK pieces under $HOME/Android/Sdk (no sudo),
# then a headless ARM32 guest boot probe following the DD-1 fallback order:
#   option A: current emulator (pinned build below)
#   option B: archived emulator build that still ships ARM32 (qemu-system-armel) support
#   option C: Genymotion 5.1 + ARM translation  -> reported only, never installed here
# Usage: setup-sdk.sh [--option A|B] [--boot-timeout <s>]
# Exit: 0 an option booted | 1 EMU_ARM32_UNAVAILABLE / install error | 3 disk gate (<15 GiB free)
set -euo pipefail

SDK="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-emu"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
OUTDIR="$REPO/work/emu"
OPTION="${OPTION:-A}"; BOOT_TIMEOUT="${BOOT_TIMEOUT:-900}"
while [ $# -gt 0 ]; do
  case "$1" in
    --option) OPTION="$2"; shift 2 ;;
    --boot-timeout) BOOT_TIMEOUT="$2"; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done

# ---- pins (from dl.google.com/android/repository/repository2-3.xml, sys-img2-3.xml) ----
CMDLINE_ZIP=commandlinetools-linux-16111833_latest.zip
SYSIMG_PKG='system-images;android-22;default;armeabi-v7a'   # armeabi-v7a-22_r02.zip, sha1 2114ec01...
EMU_A_ZIP=emulator_linux_x64-16969890.zip                      # 36.6.11 (current, channel-2 entry)
EMU_A_SHA1=23c3629d518b82d6504a5833d0aefe903370ec3c
EMU_B_ZIP="${EMU_B_ZIP:-emulator-linux-5264690.zip}"         # archived 28.x build (classic engine, ARM32 TCG); not in current repo XML, so no published sha1
EMU_B_SHA1="${EMU_B_SHA1:-}"
BASE=https://dl.google.com/android/repository

mkdir -p -m 700 "$SCR" "$SCR/tmp"; mkdir -p "$SDK" "$OUTDIR"
export TMPDIR="$SCR/tmp"   # emulator crash db defaults to /tmp/android-$USER; keep it in scratch
# classic (<=29) emulators validate SDK root by the presence of platforms/ (empty is enough)
mkdir -p "$SDK/platforms"

# ---- disk gate ----
avail_kib=$(df -Pk "$HOME" | awk 'NR==2{print $4}')
if [ "$avail_kib" -lt $((15*1024*1024)) ]; then
  echo "disk gate: $((avail_kib/1024/1024)) GiB free < 15 GiB" >&2; exit 3
fi

fetch() { # url dest [sha1]
  [ -s "$2" ] || { curl -sSf -o "$2.part" "$1" && mv "$2.part" "$2"; }
  if [ -n "${3:-}" ]; then echo "$3  $2" | sha1sum -c --quiet || { rm -f "$2"; echo "sha1 mismatch $2" >&2; exit 1; }; fi
}

# ---- cmdline-tools ----
if [ ! -x "$SDK/cmdline-tools/latest/bin/sdkmanager" ]; then
  fetch "$BASE/$CMDLINE_ZIP" "$SCR/$CMDLINE_ZIP"
  rm -rf "$SCR/clt"; unzip -q "$SCR/$CMDLINE_ZIP" -d "$SCR/clt"
  mkdir -p "$SDK/cmdline-tools"; rm -rf "$SDK/cmdline-tools/latest"
  mv "$SCR/clt/cmdline-tools" "$SDK/cmdline-tools/latest"
fi
SM="$SDK/cmdline-tools/latest/bin/sdkmanager"
yes | "$SM" --sdk_root="$SDK" --licenses >/dev/null 2>&1 || true
"$SM" --sdk_root="$SDK" --install platform-tools "$SYSIMG_PKG" >"$SCR/sdkmanager.log" 2>&1 \
  || { echo "sdkmanager install failed (see $SCR/sdkmanager.log)" >&2; exit 1; }

# ---- emulator per option (unpacked side by side, never overwriting each other) ----
case "$OPTION" in
  A) EZIP=$EMU_A_ZIP; ESHA=$EMU_A_SHA1 ;;
  B) EZIP=$EMU_B_ZIP; ESHA=$EMU_B_SHA1 ;;
  *) echo "option $OPTION is report-only (Genymotion); not installed" >&2; exit 1 ;;
esac
EDIR="$SDK/emulator-opt$OPTION"
if [ ! -x "$EDIR/emulator" ]; then
  fetch "$BASE/$EZIP" "$SCR/$EZIP" "$ESHA"
  sha256sum "$SCR/$EZIP" >"$OUTDIR/emulator-opt$OPTION.zip.sha256"
  rm -rf "$SCR/emu-$OPTION"; unzip -q "$SCR/$EZIP" -d "$SCR/emu-$OPTION"
  rm -rf "$EDIR"; mv "$SCR/emu-$OPTION/emulator" "$EDIR"
fi
# AVD home in scratch (never ~/.android); must exist before any emulator call, incl. -version
export ANDROID_SDK_ROOT="$SDK" ANDROID_HOME="$SDK" ANDROID_AVD_HOME="$SCR/avd" ANDROID_EMULATOR_HOME="$SCR"
mkdir -p "$ANDROID_AVD_HOME"
EMU_VER=$("$EDIR/emulator" -version 2>&1 | sed -n '1p' | tr -d '\r') || EMU_VER="version-query-failed"

# ---- AVD (probe-only; task 1.3 owns the real AVD) ----
AVD=baobao-probe-api22-armv7
# Written directly: avdmanager insists on a registered $SDK/emulator package, but the DD-1
# options live side by side (emulator-optA / emulator-optB) so neither shadows the other.
if [ ! -f "$ANDROID_AVD_HOME/$AVD.avd/config.ini" ]; then
  mkdir -p "$ANDROID_AVD_HOME/$AVD.avd"
  cp "$SDK/system-images/android-22/default/armeabi-v7a/userdata.img" "$ANDROID_AVD_HOME/$AVD.avd/userdata.img"
  printf 'avd.ini.encoding=UTF-8\npath=%s\ntarget=android-22\n' "$ANDROID_AVD_HOME/$AVD.avd" >"$ANDROID_AVD_HOME/$AVD.ini"
  cat >"$ANDROID_AVD_HOME/$AVD.avd/config.ini" <<CFG
AvdId=$AVD
avd.ini.displayname=$AVD
abi.type=armeabi-v7a
hw.cpu.arch=arm
image.sysdir.1=system-images/android-22/default/armeabi-v7a/
tag.id=default
tag.display=Default
hw.ramSize=1024
vm.heapSize=64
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

# ---- headless boot probe (TCG; ARM guests never use KVM) ----
PORT="${EMU_PORT:-5584}"   # console port; adb port = PORT+1 (emulator range, local only)
LOG="$OUTDIR/boot-probe-opt$OPTION.log"
STAMP=$(date -u +%FT%TZ); t0=$(date +%s)
"$EDIR/emulator" -avd "$AVD" -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect \
  -port "$PORT" -read-only -verbose >"$LOG" 2>&1 &
EPID=$!
ADB="$SDK/platform-tools/adb"; SER="emulator-$PORT"
result=fail; boot_s=-1
while [ $(( $(date +%s) - t0 )) -lt "$BOOT_TIMEOUT" ]; do
  if ! kill -0 "$EPID" 2>/dev/null; then result=exited; break; fi
  if [ "$("$ADB" -s "$SER" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; then
    result=booted; boot_s=$(( $(date +%s) - t0 )); break
  fi
  sleep 5
done
ABI=$("$ADB" -s "$SER" shell getprop ro.product.cpu.abi 2>/dev/null | tr -d '\r' || true)
"$ADB" -s "$SER" emu kill >/dev/null 2>&1 || true
sleep 3; kill "$EPID" 2>/dev/null || true; wait "$EPID" 2>/dev/null || true
"$ADB" kill-server >/dev/null 2>&1 || true

python3 - "$OUTDIR/boot-probe-opt$OPTION.json" <<PY
import json, sys
json.dump({"option": "$OPTION", "emulator_zip": "$EZIP", "emulator_version": "$EMU_VER",
           "system_image": "$SYSIMG_PKG", "started": "$STAMP", "result": "$result",
           "time_to_boot_s": $boot_s, "guest_abi": "$ABI", "boot_timeout_s": $BOOT_TIMEOUT,
           "log": "work/emu/boot-probe-opt$OPTION.log"}, open(sys.argv[1], "w"), indent=1)
PY
echo "option=$OPTION version=$EMU_VER result=$result time_to_boot_s=$boot_s abi=$ABI"
[ "$result" = booted ] || exit 1
