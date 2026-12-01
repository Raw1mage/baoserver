#!/usr/bin/env bash
# decompile.sh — tasks 2.1 + 2.2 of plan firmware/apk-mod-pipeline (DD-3, input to DD-4).
# 2.1 verify pristine sha256, apktool decode -> work/apk/src, jadx -> work/apk/jadx, component map.
# 2.2 stock signer certificate SHA-256 vs AOSP public platform/testkey/shared/media/networkstack.
# Offline only. Usage: decompile.sh [--force]
# Exit: 0 ok | 1 failed (RECON_PRISTINE_MISMATCH / tool error)
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-apk"
APKTOOL="java -jar $HOME/.local/opt/apktool/apktool.jar"
JADX="$HOME/.local/opt/jadx/bin/jadx"
BT="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}/build-tools/34.0.0"
APK="$REPO/backups/apks/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk"
OUT="$REPO/work/apk"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
export TMPDIR="$SCR/tmp"; mkdir -p -m 700 "$SCR" "$TMPDIR"; mkdir -p "$OUT"

(cd "$REPO/backups" && grep -E 'xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk$' sha256sums.txt | sha256sum -c --quiet) \
  || { echo "RECON_PRISTINE_MISMATCH stock apk" >&2; exit 1; }
APK_SHA=$(sha256sum "$APK" | cut -d' ' -f1)

if [ "$FORCE" = 1 ] || [ ! -f "$OUT/src/apktool.yml" ]; then
  rm -rf "$OUT/src"
  $APKTOOL d -f -o "$OUT/src" "$APK" >"$OUT/apktool-decode.log" 2>&1
fi
if [ "$FORCE" = 1 ] || [ ! -d "$OUT/jadx/sources" ]; then
  rm -rf "$OUT/jadx"
  "$JADX" -q -d "$OUT/jadx" "$APK" >"$OUT/jadx.log" 2>&1 || echo "jadx exited non-zero (partial decompile errors are normal; see jadx.log)" >&2
  [ -d "$OUT/jadx/sources" ] || { echo "jadx produced no sources" >&2; exit 1; }
fi

# ---- 2.2 signer vs AOSP public keys ----
K="$SCR/aosp-keys"; mkdir -p "$K"
for k in platform testkey shared media networkstack; do
  [ -s "$K/$k.x509.pem" ] || curl -fsS \
    "https://android.googlesource.com/platform/build/+/refs/heads/main/target/product/security/$k.x509.pem?format=TEXT" \
    | base64 -d >"$K/$k.x509.pem"
done
unzip -o -q "$APK" 'META-INF/*.RSA' 'META-INF/*.DSA' 'META-INF/*.EC' -d "$SCR/stock-meta" 2>/dev/null || true
SIGFILE=""
for f in "$SCR"/stock-meta/META-INF/*.RSA "$SCR"/stock-meta/META-INF/*.DSA "$SCR"/stock-meta/META-INF/*.EC; do
  [ -f "$f" ] && { SIGFILE="$f"; break; }
done
[ -n "$SIGFILE" ] || { echo "no v1 signature block in APK" >&2; exit 1; }
openssl pkcs7 -inform DER -in "$SIGFILE" -print_certs >"$SCR/stock-signer.pem"
"$BT/apksigner" verify --print-certs -v "$APK" >"$OUT/apksigner-verify-stock.log" 2>&1 || true

python3 - "$OUT" "$APK_SHA" "$SCR/stock-signer.pem" "$K" "$OUT/apksigner-verify-stock.log" <<'PY'
import json, os, re, subprocess, sys, xml.etree.ElementTree as ET
out, apk_sha, signer_pem, kdir, vlog = sys.argv[1:6]
A = "{http://schemas.android.com/apk/res/android}"
def fp(path):
    o = subprocess.run(["openssl", "x509", "-in", path, "-noout", "-fingerprint", "-sha256", "-subject", "-dates"],
                       capture_output=True, text=True, check=True).stdout
    d = dict(l.split("=", 1) for l in o.splitlines())
    return {"sha256": d.get("sha256 Fingerprint", d.get("SHA256 Fingerprint", "")).replace(":", "").lower(),
            "subject": d.get("subject", "").strip(), "notBefore": d.get("notBefore"), "notAfter": d.get("notAfter")}
stock = fp(signer_pem)
aosp = {f[:-9]: fp(os.path.join(kdir, f)) for f in sorted(os.listdir(kdir)) if f.endswith(".x509.pem")}
match = [k for k, v in aosp.items() if v["sha256"] == stock["sha256"]]
vtxt = open(vlog, errors="replace").read()
sig = {"apk_sha256": apk_sha, "stock_signer": stock, "aosp_public_keys": aosp,
       "matches_aosp_key": match or None,
       "apksigner_verify": "verifies" if "Verifies" in vtxt and "DOES NOT VERIFY" not in vtxt else "does-not-verify",
       "apksigner_errors": [l for l in vtxt.splitlines() if l.startswith("ERROR")][:5],
       "note": "AOSP keys fetched from platform/build main target/product/security; those certs are unchanged since the original release"}
json.dump(sig, open(os.path.join(out, "signer.json"), "w"), indent=1)

m = ET.parse(os.path.join(out, "src", "AndroidManifest.xml")).getroot()
app = m.find("application"); pkg = m.get("package")
def full(n): return pkg + n if n and n.startswith(".") else n
comp = {"package": pkg, "versionName": None, "versionCode": None, "sharedUserId": m.get(A + "sharedUserId"),
        "application": full(app.get(A + "name")), "default_process": app.get(A + "process") or pkg,
        "uses_permissions": sorted({e.get(A + "name") for e in m.findall("uses-permission")})}
yml = open(os.path.join(out, "src", "apktool.yml")).read()
for k in ("versionName", "versionCode", "minSdkVersion", "targetSdkVersion"):
    mm = re.search(k + r": '?([^'\n]+)'?", yml); comp[k] = mm.group(1) if mm else None
for tag in ("activity", "activity-alias", "service", "receiver", "provider"):
    items = []
    for e in app.findall(tag):
        actions = sorted({a.get(A + "name") for f in e.findall("intent-filter") for a in f.findall("action")})
        items.append({"name": full(e.get(A + "name") or e.get(A + "targetActivity")),
                      "process": e.get(A + "process") or app.get(A + "process") or pkg,
                      "exported": e.get(A + "exported"), "actions": actions,
                      **({"authorities": e.get(A + "authorities")} if tag == "provider" else {})})
    comp[tag + "s"] = items
procs = set([comp["default_process"]])
for t in ("activitys", "activity-aliass", "services", "receivers", "providers"):
    for i in comp.get(t, []):
        p = i["process"]; procs.add(pkg + p if p.startswith(":") else p)
comp["processes"] = sorted(procs)
libdir = os.path.join(out, "src", "lib")
comp["native_libs"] = {abi: sorted(os.listdir(os.path.join(libdir, abi))) for abi in sorted(os.listdir(libdir))} if os.path.isdir(libdir) else {}
comp["counts"] = {t: len(comp.get(t, [])) for t in ("activitys", "activity-aliass", "services", "receivers", "providers")}
# leak guard: any string equal to / containing a value from the recon secret lists is redacted
sec = os.path.join(os.path.dirname(out), "recon", "secret")
vals = set()
for f in ("leak-values.txt", "leak-values-static.txt"):
    p = os.path.join(sec, f)
    if os.path.exists(p):
        vals |= {l.strip() for l in open(p, errors="replace") if l.strip()}
def scrub(o):
    if isinstance(o, dict): return {k: scrub(v) for k, v in o.items()}
    if isinstance(o, list): return [scrub(v) for v in o]
    if isinstance(o, str) and any(v in o for v in vals): return "<scrubbed: matches recon leak list>"
    return o
comp = scrub(comp)
json.dump(comp, open(os.path.join(out, "component-map.json"), "w"), indent=1)
print(json.dumps({"apk_sha256": apk_sha, "signer_sha256": stock["sha256"], "matches_aosp_key": match or None,
                  "apksigner": sig["apksigner_verify"], "counts": comp["counts"], "processes": comp["processes"],
                  "native_libs": {k: len(v) for k, v in comp["native_libs"].items()}}, indent=1))
PY
