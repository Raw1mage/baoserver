#!/usr/bin/env bash
# build.sh — tasks 2.3 + 2.4 of plan firmware/apk-mod-pipeline (DD-3).
# pristine apktool tree (work/apk/src, from decompile.sh) -> copy -> patch -p1 (ordered) -> apktool b
# -> zipalign -> apksigner -> build manifest JSON (BuildManifest schema + emu_only).
# Usage: build.sh --no-op [--label L]
#        build.sh --patch patches/0001-x.patch [--patch ...] [--label L] [--emu-only]
# A patch whose file name contains "-emu-" forces emu_only=true (DD-11): such builds never reach the device.
# Signing: user-space debug key under $XDG_CACHE_HOME/scratch/baobao-apk/keys (never the stock signer).
# Exit: 0 ok | 1 APK_BUILD_FAILED | 64 usage
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-apk"
APKTOOL="java -jar $HOME/.local/opt/apktool/apktool.jar"
BT="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}/build-tools/34.0.0"
APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
SRC="$REPO/work/apk/src"
PATCHES=(); NOOP=0; LABEL=""; EMU=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-op) NOOP=1; shift ;;
    --patch) PATCHES+=("$2"); shift 2 ;;
    --label) LABEL="$2"; shift 2 ;;
    --emu-only) EMU=1; shift ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done
if [ "$NOOP" = 1 ] && [ ${#PATCHES[@]} -gt 0 ]; then echo "--no-op excludes --patch" >&2; exit 64; fi
if [ "$NOOP" = 0 ] && [ ${#PATCHES[@]} -eq 0 ]; then echo "give --no-op or --patch" >&2; exit 64; fi
for p in "${PATCHES[@]}"; do case "$(basename "$p")" in *-emu-*) EMU=1 ;; esac; done
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
[ -n "$LABEL" ] || LABEL=$([ "$NOOP" = 1 ] && echo noop || echo "p$(basename "${PATCHES[0]}" | cut -c1-4)")
OUT="$REPO/work/apk/build/$LABEL-$STAMP"; W="$SCR/build/$LABEL-$STAMP"
export TMPDIR="$SCR/tmp"; mkdir -p -m 700 "$SCR" "$TMPDIR" "$SCR/build"; mkdir -p "$OUT"
fail() { echo "APK_BUILD_FAILED: $*" >&2; exit 1; }

(cd "$REPO/backups" && grep -E 'xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk$' sha256sums.txt | sha256sum -c --quiet) \
  || fail "RECON_PRISTINE_MISMATCH"
[ -f "$SRC/apktool.yml" ] || fail "no pristine tree; run scripts/apk/decompile.sh"

# ---- debug key (user space, 0600) ----
K="$SCR/keys"; KS="$K/baobao-debug.p12"; mkdir -p -m 700 "$K"
if [ ! -s "$KS" ]; then
  [ -s "$K/pass" ] || { head -c 24 /dev/urandom | base64 >"$K/pass"; chmod 600 "$K/pass"; }
  keytool -genkeypair -keystore "$KS" -storetype PKCS12 -storepass:file "$K/pass" -alias baobao-debug \
    -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=baobao emu debug, O=baobao" >/dev/null 2>&1 || fail keytool
  chmod 600 "$KS"
fi

# ---- copy pristine tree, apply patches in order ----
rm -rf "$W"; mkdir -p "$W"; cp -a "$SRC" "$W/src"
for p in "${PATCHES[@]}"; do
  pp="$(cd "$(dirname "$p")" && pwd)/$(basename "$p")"
  (cd "$W/src" && patch -p1 --forward --batch <"$pp") >>"$OUT/patch.log" 2>&1 || fail "patch $(basename "$p")"
done

$APKTOOL b -o "$W/unsigned.apk" "$W/src" >"$OUT/apktool-build.log" 2>&1 || fail "apktool b"
# apktool stamps every zip entry with the build wall-clock time (only variance source, content is identical);
# re-zip in the same entry order with a fixed 1980-01-01 mtime and the same per-entry compression method.
python3 - "$W/unsigned.apk" "$W/normalized.apk" <<'PY' || fail "normalize zip"
import sys, zipfile
src, dst = sys.argv[1:3]
with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
    for e in zi.infolist():
        n = zipfile.ZipInfo(e.filename, date_time=(1980, 1, 1, 0, 0, 0))
        n.compress_type = e.compress_type; n.external_attr = 0o644 << 16; n.create_system = 0
        zo.writestr(n, zi.read(e.filename), compress_type=e.compress_type, compresslevel=9)
PY
"$BT/zipalign" -f -p 4 "$W/normalized.apk" "$W/aligned.apk" >"$OUT/zipalign.log" 2>&1 || fail zipalign
"$BT/apksigner" sign --ks "$KS" --ks-pass "file:$K/pass" --ks-key-alias baobao-debug \
  --min-sdk-version 19 --out "$OUT/app.apk" "$W/aligned.apk" >"$OUT/apksigner.log" 2>&1 || fail apksigner
rm -f "$OUT/app.apk.idsig"
"$BT/apksigner" verify --print-certs "$OUT/app.apk" >"$OUT/apksigner-verify.log" 2>&1 || fail "apksigner verify"

python3 - "$OUT" "$APK" "$NOOP" "$EMU" "$STAMP" "${PATCHES[@]+"${PATCHES[@]}"}" <<'PY'
import hashlib, json, os, re, sys, datetime
out, apk, noop, emu, stamp, *patches = sys.argv[1:]
h = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
v = open(os.path.join(out, "apksigner-verify.log")).read()
m = re.search(r"certificate SHA-256 digest: ([0-9a-f]{64})", v)
man = {"pristine_sha256": h(apk), "patches": [os.path.basename(p) for p in patches],
       "patch_sha256": {os.path.basename(p): h(p) for p in patches},
       "apk_sha256": h(os.path.join(out, "app.apk")), "signer": m.group(1) if m else None,
       "signer_kind": "baobao user-space debug key (not stock signer)",
       "emu_only": emu == "1", "no_op": noop == "1",
       "built_at": datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").strftime("%Y-%m-%dT%H:%M:%SZ"),
       "toolchain": {"apktool": "3.0.3", "build-tools": "34.0.0"}}
if man["emu_only"]:
    man["deploy"] = "FORBIDDEN: emulator-only test build (DD-11); not valid for task 2.5 / gate G3"
json.dump(man, open(os.path.join(out, "build-manifest.json"), "w"), indent=1)
print(json.dumps({k: man[k] for k in ("apk_sha256", "signer", "patches", "emu_only")}))
PY
echo "$OUT"
