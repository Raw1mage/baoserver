#!/usr/bin/env bash
# regression.sh — tasks 3.1 + 3.2 + 3.3 of plan firmware/apk-mod-pipeline (A3, DD-13).
# Installs stock/baseline or candidate APK into the API 22 armeabi-v7a AVD, launches MainActivity,
# collects processes, logcat (crash/ANR/dlopen), and emits a sha256-bound receipt JSON.
# Usage:
#   regression.sh --baseline [--apk <path>] [--observe <s>] [--static-only]
#   regression.sh --apk <path> [--baseline-receipt <json>] [--observe <s>] [--static-only]
# Exit: 0 pass | 1 failed / crash-loop | 2 emulator not-run / blocked | 64 usage
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SDK="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-emu"
SYS="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-system"
OUT="$REPO/work/emu"
EMU="$SDK/emulator-optB/emulator"
ADB="$SDK/platform-tools/adb"
BT="$SDK/build-tools/34.0.0"
AVD="baobao-api22-armv7"
PORT="${EMU_PORT:-5584}"
SER="emulator-$PORT"
PKG="com.cmcm.xiaobao.speaker.taiwan"
VENDOR_APK="$SYS/app/lanbaoRk3229Service/lanbaoRk3229Service.apk"
PRISTINE_APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"

BASELINE=0
APK=""
BASE_RECEIPT=""
OBSERVE=120
STATIC_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --baseline) BASELINE=1; shift ;;
    --apk) APK="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; shift 2 ;;
    --baseline-receipt) BASE_RECEIPT="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"; shift 2 ;;
    --observe) OBSERVE="$2"; shift 2 ;;
    --static-only) STATIC_ONLY=1; shift ;;
    *) echo "unknown arg: $1" >&2; exit 64 ;;
  esac
done

if [ "$BASELINE" = 1 ] && [ -z "$APK" ]; then
  APK="$PRISTINE_APK"
fi
[ -n "$APK" ] || { echo "usage: give --baseline or --apk <path>" >&2; exit 64; }
[ -s "$APK" ] || { echo "APK not found: $APK" >&2; exit 1; }

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
KIND=$([ "$BASELINE" = 1 ] && echo "baseline" || echo "candidate")
R="$SCR/regression-$KIND-$STAMP"
ROUT="$OUT/regression-$KIND-$STAMP"
RAW="$REPO/work/recon/secret/emu-raw/regression-$KIND-$STAMP"
mkdir -p -m 700 "$SCR" "$SCR/tmp" "$R" "$RAW"
mkdir -p "$ROUT"
export TMPDIR="$SCR/tmp"

APK_SHA256=$(sha256sum "$APK" | awk '{print $1}')
MANIFEST="$(dirname "$APK")/build-manifest.json"
SIGNER_INFO=""
APKSIGNER_OK=0
if [ -x "$BT/apksigner" ]; then
  if "$BT/apksigner" verify --print-certs "$APK" >"$R/apksigner.log" 2>&1; then
    APKSIGNER_OK=1
    SIGNER_INFO=$(grep -m1 "certificate SHA-256 digest:" "$R/apksigner.log" | awk '{print $NF}' || true)
  fi
fi

if [ "$STATIC_ONLY" = 1 ]; then
  python3 - "$R/receipt.json" "$ROUT/receipt.json" "$KIND" "$APK" "$APK_SHA256" "$APKSIGNER_OK" "$SIGNER_INFO" "$MANIFEST" "$STAMP" <<'PY'
import json, os, sys
r_scr, r_out, kind, apk, sha, sig_ok, sig, man_path, stamp = sys.argv[1:10]
man = json.load(open(man_path)) if os.path.isfile(man_path) else None
rec = {
    "kind": kind,
    "mode": "static-only",
    "apk": apk,
    "apk_sha256": sha,
    "apksigner_ok": sig_ok == "1",
    "signer_sha256": sig or None,
    "manifest": man,
    "verdict": "pass" if sig_ok == "1" else "fail",
    "timestamp_utc": stamp,
}
for p in (r_scr, r_out):
    json.dump(rec, open(p, "w"), indent=2)
print(json.dumps({"verdict": rec["verdict"], "apk_sha256": sha, "receipt": r_out}))
PY
  exit 0
fi

# ---- Emulator runtime regression ----
if [ ! -x "$EMU" ] || [ ! -s "$VENDOR_APK" ]; then
  python3 - "$R/receipt.json" "$ROUT/receipt.json" "$KIND" "$APK" "$APK_SHA256" "$APKSIGNER_OK" "$SIGNER_INFO" "$STAMP" <<'PY'
import json, sys
r_scr, r_out, kind, apk, sha, sig_ok, sig, stamp = sys.argv[1:9]
rec = {
    "kind": kind,
    "mode": "emulator",
    "apk": apk,
    "apk_sha256": sha,
    "apksigner_ok": sig_ok == "1",
    "signer_sha256": sig or None,
    "verdict": "not-run",
    "reason": "emulator-optB or vendor apk missing",
    "timestamp_utc": stamp,
}
for p in (r_scr, r_out):
    json.dump(rec, open(p, "w"), indent=2)
print(json.dumps(rec))
PY
  exit 2
fi

export ANDROID_SDK_ROOT="$SDK" ANDROID_HOME="$SDK" ANDROID_AVD_HOME="$SCR/avd" ANDROID_EMULATOR_HOME="$SCR"
D="$ANDROID_AVD_HOME/$AVD.avd"
if [ ! -f "$D/config.ini" ]; then
  echo "AVD $AVD missing; run scripts/emu/create-avd.sh first" >&2
  exit 2
fi
cp "$SDK/system-images/android-22/default/armeabi-v7a/userdata.img" "$D/userdata.img"
rm -f "$D"/*.lock 2>/dev/null || true

EPID=""
cleanup() {
  "$ADB" -s "$SER" emu kill >/dev/null 2>&1 || true
  sleep 2
  [ -n "$EPID" ] && kill "$EPID" 2>/dev/null || true
}
trap cleanup EXIT

t0=$(date +%s)
"$EMU" -avd "$AVD" -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect \
  -port "$PORT" >"$R/emulator.log" 2>&1 &
EPID=$!

boot_s=-1
while [ $(( $(date +%s) - t0 )) -lt 300 ]; do
  kill -0 "$EPID" 2>/dev/null || break
  if [ "$("$ADB" -s "$SER" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ]; then
    boot_s=$(( $(date +%s) - t0 ))
    break
  fi
  sleep 5
done

if [ "$boot_s" -lt 0 ]; then
  echo "REGRESSION_EMU_BLOCKED: emulator failed to boot within 300s (see $R/emulator.log)" >&2
  python3 - "$R/receipt.json" "$ROUT/receipt.json" "$KIND" "$APK" "$APK_SHA256" "$APKSIGNER_OK" "$SIGNER_INFO" "$STAMP" "$R/emulator.log" <<'PY'
import json, os, sys
r_scr, r_out, kind, apk, sha, sig_ok, sig, stamp, elog = sys.argv[1:10]
tail = open(elog, errors="replace").read().splitlines()[-20:] if os.path.isfile(elog) else []
rec = {
    "kind": kind,
    "mode": "emulator",
    "apk": apk,
    "apk_sha256": sha,
    "apksigner_ok": sig_ok == "1",
    "signer_sha256": sig or None,
    "verdict": "not-run",
    "reason": "emulator boot failed",
    "emulator_log_tail": tail,
    "timestamp_utc": stamp,
}
for p in (r_scr, r_out):
    json.dump(rec, open(p, "w"), indent=2)
print(json.dumps(rec))
PY
  exit 2
fi

sleep 10
"$ADB" -s "$SER" install -r "$VENDOR_APK" >"$R/install-vendor.log" 2>&1 || true
"$ADB" -s "$SER" install -r "$APK" >"$R/install-target.log" 2>&1 || true

"$ADB" -s "$SER" logcat -c
"$ADB" -s "$SER" logcat -v threadtime >"$RAW/logcat.txt" 2>&1 &
LPID=$!
"$ADB" -s "$SER" shell am start -n "$PKG/com.cmcm.xiaobao.speaker.activity.MainActivity" >"$R/am-start.log" 2>&1 || true
sleep "$OBSERVE"
"$ADB" -s "$SER" shell ps >"$R/ps.txt" 2>&1 || true
"$ADB" -s "$SER" shell dumpsys activity activities 2>/dev/null | grep -E 'mResumedActivity|mFocusedActivity' >"$R/top-activity.txt" || true
kill "$LPID" 2>/dev/null || true
wait "$LPID" 2>/dev/null || true
chmod 600 "$RAW/logcat.txt"

python3 - "$R" "$ROUT" "$KIND" "$APK" "$APK_SHA256" "$APKSIGNER_OK" "$SIGNER_INFO" "$MANIFEST" "$BASE_RECEIPT" "$PKG" "$boot_s" "$OBSERVE" "$STAMP" "$RAW" <<'PY'
import json, os, re, sys
r, rout, kind, apk, sha, sig_ok, sig, man_path, base_rec_path, pkg, boot_s, obs, stamp, raw = sys.argv[1:15]
lc = open(os.path.join(raw, "logcat.txt"), encoding="utf-8", errors="replace").read().splitlines()
ps = open(os.path.join(r, "ps.txt"), encoding="utf-8", errors="replace").read()
install_ok = "Success" in open(os.path.join(r, "install-target.log"), errors="replace").read()
fatal = [l for l in lc if "FATAL EXCEPTION" in l or ("AndroidRuntime:" in l and pkg in l)]
died = [l for l in lc if re.search(r"Process " + re.escape(pkg) + r"[^ ]* \(pid \d+\) has died", l)]
anr = [l for l in lc if "ANR in " + pkg in l]
dl_fail = [l for l in lc if re.search(r"UnsatisfiedLinkError|couldn't find \"lib|dlopen.*failed", l, re.I)]
procs = sorted({p.split()[-1] for p in ps.splitlines() if pkg in p})
man = json.load(open(man_path)) if os.path.isfile(man_path) else None
base = json.load(open(base_rec_path)) if base_rec_path and os.path.isfile(base_rec_path) else None

verdict = "pass" if (sig_ok == "1" and install_ok and len(fatal) == 0 and len(dl_fail) == 0) else "fail"
if base and verdict == "pass":
    if len(died) > len(base.get("died_lines", [])):
        verdict = "fail"

rec = {
    "kind": kind,
    "mode": "emulator",
    "apk": apk,
    "apk_sha256": sha,
    "apksigner_ok": sig_ok == "1",
    "signer_sha256": sig or None,
    "install_ok": install_ok,
    "boot_seconds": int(boot_s),
    "observe_seconds": int(obs),
    "processes": procs,
    "fatal_count": len(fatal),
    "died_count": len(died),
    "anr_count": len(anr),
    "dlopen_fail_count": len(dl_fail),
    "manifest": man,
    "baseline_receipt": base_rec_path or None,
    "verdict": verdict,
    "timestamp_utc": stamp,
}
for d in (r, rout):
    json.dump(rec, open(os.path.join(d, "receipt.json"), "w"), indent=2)
print(json.dumps({"verdict": verdict, "apk_sha256": sha, "processes": procs, "fatal_count": len(fatal), "receipt": os.path.join(rout, "receipt.json")}))
sys.exit(0 if verdict == "pass" else 1)
PY
