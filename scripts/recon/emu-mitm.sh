#!/usr/bin/env bash
# emu-mitm.sh — tasks 3.1-3.3 of plan cloud/dependency-recon (DD-9). EMULATOR ONLY: never the device/router.
# Starts user-space mitmdump, cold-boots a wiped AVD (scripts/emu/create-avd.sh, DD-1 option B) with
# -http-proxy, installs the mitmproxy CA into the AVD user CA store (/data/misc/user/0/cacerts-added,
# emulator adb root only), installs the given APK, launches it, and records scrubbed flows.
# Capture B (--dns-override) re-targets jp-*.ainirobot.com to the live non-jp production IPs inside the
# proxy only (hosts-file semantics: Host/SNI unchanged). No replay, no crafted requests.
# Usage: emu-mitm.sh --capture A|B --apk <build app.apk> [--port N] [--observe s] [--relaunch s]
# Exit: 0 ok | 1 failed | 3 empty (no flow seen) | 64 usage
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-mitm"
VENV="$HOME/.local/opt/mitmproxy-venv"
CAP=""; APK=""; PORT=10011; OBSERVE=180; RELAUNCH=120
if [ "${1:-}" = --hook ]; then
  # PRE_INSTALL_HOOK entry: $2=serial $3=adb ; installs the CA as a user-added CA (emulator only)
  SER="$2"; ADB="$3"; CA="$SCR/conf/mitmproxy-ca-cert.pem"
  H=$(openssl x509 -inform PEM -subject_hash_old -noout -in "$CA")
  "$ADB" -s "$SER" root; sleep 5; "$ADB" -s "$SER" wait-for-device
  # API 21+ user CA store is per user: /data/misc/user/<uid>/cacerts-added (TrustedCertificateStore)
  U=/data/misc/user/0/cacerts-added
  "$ADB" -s "$SER" shell mkdir -p "$U"
  "$ADB" -s "$SER" push "$CA" "$U/$H.0"
  "$ADB" -s "$SER" shell "chown system:system $U $U/$H.0; chmod 755 $U; chmod 644 $U/$H.0"
  "$ADB" -s "$SER" shell ls -l "$U/"
  "$ADB" -s "$SER" unroot || true; sleep 5; "$ADB" -s "$SER" wait-for-device
  exit 0
fi
while [ $# -gt 0 ]; do
  case "$1" in
    --capture) CAP="$2"; shift 2 ;;
    --apk) APK="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --observe) OBSERVE="$2"; shift 2 ;;
    --relaunch) RELAUNCH="$2"; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done
case "$CAP" in A|B) ;; *) echo "--capture A|B required" >&2; exit 64 ;; esac
[ -f "$APK" ] || { echo "--apk required" >&2; exit 64; }
[ -x "$VENV/bin/mitmdump" ] || { echo "mitmproxy venv missing ($VENV)" >&2; exit 1; }
export TMPDIR="$SCR/tmp"; mkdir -p -m 700 "$SCR" "$SCR/conf" "$TMPDIR"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
export MITM_OUT="$REPO/work/recon/emu/capture$CAP-$STAMP"
export MITM_RAW="$REPO/work/recon/secret/emu-mitm/capture$CAP-$STAMP"
mkdir -p "$MITM_OUT"; mkdir -p -m 700 "$REPO/work/recon/secret/emu-mitm" "$MITM_RAW"

DNSMAP="{}"
if [ "$CAP" = B ]; then
  # jp-* name -> IP of its live non-jp counterpart, taken from liveness.json (task 4.2)
  DNSMAP=$(python3 - "$REPO/work/recon/liveness.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
alive = {}
for r in d["results"]:
    if r.get("port") == 443 and r.get("tcp", {}).get("ok") and r.get("resolve", {}).get("ips"):
        alive[r["target"]] = r["resolve"]["ips"][0]
m = {}
for r in d["results"]:
    t = r["target"]
    if t.startswith("jp-") and t.endswith(".ainirobot.com") and r.get("port") == 443 and not r.get("tcp", {}).get("ok"):
        if t[3:] in alive:
            m[t] = alive[t[3:]]
print(json.dumps(m))
PY
)
fi
export MITM_DNSMAP="$DNSMAP"
printf '%s\n' "$DNSMAP" >"$MITM_OUT/dns-override.json"

"$VENV/bin/mitmdump" --set confdir="$SCR/conf" --listen-host 127.0.0.1 --listen-port "$PORT" \
  --set connection_strategy=lazy --set block_global=false -q \
  -s "$REPO/scripts/recon/emu_mitm_addon.py" >"$MITM_OUT/mitmdump.log" 2>&1 &
MPID=$!
trap 'kill -9 "$MPID" 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do [ -s "$SCR/conf/mitmproxy-ca-cert.pem" ] && break; sleep 1; done
kill -0 "$MPID" || { echo "mitmdump died (see $MITM_OUT/mitmdump.log)" >&2; exit 1; }

set +e
EMU_EXTRA_ARGS="-http-proxy http://127.0.0.1:$PORT" PRE_INSTALL_HOOK="$REPO/scripts/recon/emu-mitm-hook.sh" \
  RELAUNCH_AFTER="$RELAUNCH" "$REPO/scripts/emu/create-avd.sh" --wipe --apk "$APK" --observe "$OBSERVE" \
  >"$MITM_OUT/create-avd.out" 2>&1
AVD_RC=$?
set -e
# mitmdump can ignore SIGTERM while upstream connects are pending: bounded wait, then SIGKILL
stop_mitm() {
  kill "$MPID" 2>/dev/null || return 0
  for _ in $(seq 1 15); do kill -0 "$MPID" 2>/dev/null || return 0; sleep 1; done
  kill -9 "$MPID" 2>/dev/null || true
}
summarize() {
set +e
python3 - "$MITM_OUT" "$CAP" "$AVD_RC" "$APK" <<'PY'
import collections, hashlib, json, os, sys
out, cap, rc, apk = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
p = os.path.join(out, "flows.jsonl")
fl = [json.loads(l) for l in open(p)] if os.path.exists(p) else []
rows = collections.OrderedDict()
for f in fl:
    if f["kind"] in ("http", "http-error"):
        k = (f["host"], f["port"], f["method"], f["path"], f.get("status"), f.get("dns_override"),
             (f.get("error") or "")[:80])
    else:
        k = (f.get("sni"), tuple(f.get("dst") or ()), f["kind"], (f.get("error") or "")[:80])
    r = rows.setdefault(k, {"n": 0, **{x: f.get(x) for x in ("kind", "host", "port", "method", "path", "status",
                                                             "dns_override", "error", "sni", "dst", "resp_body")}})
    r["n"] += 1
https_ok = any(f["kind"] == "http" and f["scheme"] == "https" for f in fl)
pinned = sorted({f.get("sni") or str(f.get("dst")) for f in fl if f["kind"] == "tls-client-reject"})
s = {"capture": cap, "apk_sha256": hashlib.sha256(open(apk, "rb").read()).hexdigest(),
     "create_avd_rc": rc, "flows": len(fl), "kinds": dict(collections.Counter(f["kind"] for f in fl)),
     "https_intercepted_ok": https_ok,
     "pinned": pinned if https_ok else [],
     "pinned_indeterminate": [] if https_ok else pinned,
     "pinned_rule": "tls-client-reject while other HTTPS flows succeed under the same CA = pinned (3.3)",
     "table": [{k: v for k, v in r.items() if v not in (None, [], "")} for r in rows.values()],
     "outcome": "ok" if fl else "empty"}
json.dump(s, open(os.path.join(out, "summary.json"), "w"), indent=1, ensure_ascii=False)
print(json.dumps({k: s[k] for k in ("capture", "flows", "kinds", "https_intercepted_ok", "pinned", "outcome",
                                     "create_avd_rc")}))
sys.exit(0 if fl else 3)
PY
SUM_RC=$?
set -e
}
stop_mitm
chmod 600 "$MITM_RAW"/* 2>/dev/null || true
summarize
exit $SUM_RC
