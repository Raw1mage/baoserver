#!/usr/bin/env bash
# run-m1.sh — cloud/server-replica task 2.8 (A5 Emulator Acceptance). EMULATOR ONLY: never the device/router.
# Starts the replica (server/replica/main.py, test range 18120-18127), a user-space mitmdump with the
# replica redirect addon (jp-* -> 127.0.0.1:1812x, Host/SNI unchanged), cold-boots a wiped AVD (DD-1 option B)
# with -http-proxy and the user CA, installs the emu build, fires one trigger, and writes a receipt.
# Scenarios:
#   M1-b        mute-key long press (monkey raw key, unpatched path g.java:132-155) -> longTermPress -> LAN audio
#   M1-a        push text query (patch 0003 extra_cmd 259 -> PushMsgHandler) -> xb.asr /text-asr/v1 -> set_command
#   qnet-probe  start an ASR session (patch 0003 extra_cmd 260); in-guest DNAT of the jp-h2asr IP to the
#               replica h2 listener (emulator iptables only); records what the native client sends (task 1.3)
# Usage: run-m1.sh --scenario M1-b|M1-a|qnet-probe [--apk <emu build app.apk>] [--observe s] [--settle s]
# Exit: 0 ok | 1 failed | 2 indeterminate | 3 empty | 64 usage
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SCR="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-replica"
CONF="${XDG_CACHE_HOME:-$HOME/.cache}/scratch/baobao-mitm/conf"   # same CA that emu-mitm-hook.sh installs
VENV="$HOME/.local/opt/mitmproxy-venv"
ADB="${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}/platform-tools/adb"
SER=emulator-5584; PKG=com.cmcm.xiaobao.speaker.taiwan
BASE=18120; MPORT=18127
SCEN=""; APK=""; OBS=60; SETTLE=90
while [ $# -gt 0 ]; do
  case "$1" in
    --scenario) SCEN="$2"; shift 2 ;;
    --apk) APK="$2"; shift 2 ;;
    --observe) OBS="$2"; shift 2 ;;
    --settle) SETTLE="$2"; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 64 ;;
  esac
done
case "$SCEN" in M1-a|M1-b|qnet-probe) ;; *) echo "--scenario M1-a|M1-b|qnet-probe" >&2; exit 64 ;; esac
[ -n "$APK" ] || APK=$(ls -d "$REPO"/work/apk/build/emu0003-*/app.apk 2>/dev/null | tail -1)
[ -f "$APK" ] || { echo "no emu0003 build; run scripts/apk/build.sh with patches 0001-0003" >&2; exit 64; }
python3 -c 'import json,sys; m=json.load(open(sys.argv[1])); sys.exit(0 if m.get("emu_only") else 1)' \
  "$(dirname "$APK")/build-manifest.json" || { echo "refusing: build is not emu_only" >&2; exit 64; }
[ -s "$CONF/mitmproxy-ca.pem" ] || { echo "mitm CA missing ($CONF); run scripts/recon/emu-mitm.sh once" >&2; exit 1; }
for p in $(seq $BASE $MPORT); do
  if ss -ltn "sport = :$p" | grep -q LISTEN; then echo "port $p busy" >&2; exit 1; fi
done

export TMPDIR="$SCR/tmp"; mkdir -p -m 700 "$SCR" "$TMPDIR" "$SCR/certs"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT="$REPO/work/replica/emu/$SCEN-$STAMP"; RAW="$REPO/work/recon/secret/replica-emu/$SCEN-$STAMP"
mkdir -p "$OUT"; mkdir -p -m 700 "$REPO/work/recon/secret/replica-emu" "$RAW"
STARTED=$(date -u +%Y-%m-%dT%H:%M:%SZ)

# ---- h2asr listener cert (jp-h2asr name, signed by the same mitm CA the AVD trusts; emulator only) ----
C="$SCR/certs"
if [ ! -s "$C/h2asr.crt" ]; then
  openssl req -new -newkey rsa:2048 -nodes -keyout "$C/h2asr.key" -subj "/CN=jp-h2asr.ainirobot.com" -out "$C/h2asr.csr" 2>/dev/null
  printf 'subjectAltName=DNS:jp-h2asr.ainirobot.com,DNS:*.ainirobot.com\nextendedKeyUsage=serverAuth\n' >"$C/ext.cnf"
  openssl x509 -req -in "$C/h2asr.csr" -CA "$CONF/mitmproxy-ca.pem" -CAkey "$CONF/mitmproxy-ca.pem" -CAcreateserial \
    -days 30 -sha256 -extfile "$C/ext.cnf" -out "$C/h2asr.crt" 2>/dev/null
  chmod 600 "$C"/*
fi

PIDS=()
cleanup() {
  "$ADB" -s "$SER" emu kill >/dev/null 2>&1 || true
  for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
  sleep 2; for p in "${PIDS[@]}"; do kill -9 "$p" 2>/dev/null || true; done
}
trap cleanup EXIT
REPLICA_RAW_DIR="$RAW" "$VENV/bin/python" "$REPO/server/replica/main.py" --base-port $BASE --log "$OUT/replica.jsonl" \
  --media-host 10.200.2.2 --h2-cert "$C/h2asr.crt" --h2-key "$C/h2asr.key" >"$OUT/replica.out" 2>&1 &
PIDS+=($!)
MITM_OUT="$OUT" MITM_RAW="$RAW" REPLICA_BASE=$BASE "$VENV/bin/mitmdump" --set confdir="$CONF" \
  --listen-host 127.0.0.1 --listen-port $MPORT --set connection_strategy=lazy --set block_global=false -q \
  -s "$REPO/scripts/replica/replica_mitm_addon.py" >"$OUT/mitmdump.log" 2>&1 &
PIDS+=($!)
sleep 4
for p in "${PIDS[@]}"; do kill -0 "$p" || { echo "replica or mitmdump died (see $OUT)" >&2; exit 1; }; done

# ---- cold boot (wiped AVD, user CA, emu build, MainActivity launched) ----
set +e
EMU_EXTRA_ARGS="-http-proxy http://127.0.0.1:$MPORT" PRE_INSTALL_HOOK="$REPO/scripts/recon/emu-mitm-hook.sh" \
  "$REPO/scripts/emu/create-avd.sh" --wipe --keep-running --apk "$APK" --observe "$SETTLE" >"$OUT/create-avd.out" 2>&1
AVD_RC=$?
set -e
AVD_R=$(ls -d "$REPO"/work/emu/avd-* | tail -1)
[ "$AVD_RC" = 0 ] || { echo "create-avd failed rc=$AVD_RC (see $OUT/create-avd.out)" >&2; exit 1; }

"$ADB" -s "$SER" root >/dev/null; sleep 4; "$ADB" -s "$SER" wait-for-device
vol() { "$ADB" -s "$SER" shell dumpsys audio | tr -d '\r' >"$OUT/$1"; }
vol audio-before.txt
"$ADB" -s "$SER" logcat -v threadtime >"$RAW/logcat.txt" 2>&1 &
PIDS+=($!)
"$ADB" -s "$SER" shell ps | tr -d '\r' >"$OUT/ps-before.txt"
TRIG_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
case "$SCEN" in
  M1-b)
    # unpatched trigger: KEYCODE_MUTE (91) down held > 2500 ms (MuteKeyProcessor c()=2500, b.java:63-65) on the
    # focused MainActivity (BaseActivity.onKeyDown -> hardware.key.f) -> g.d() -> j() longTermPress
    U=$("$ADB" -s "$SER" shell cat /proc/uptime | cut -d. -f1); T=$(( (U + 3) * 1000 ))
    # monkey rebases the first event to eventTime==downTime and replays later events with their recorded
    # deltas: DOWN, repeat DOWN at +3000 ms (eventTime-downTime > 2500 -> g.d()), UP at +3100 ms
    printf 'type= raw events\ncount= 3\nspeed= 1.0\nstart data >>\nDispatchKey(%d,%d,0,91,0,0,0,0)\nDispatchKey(%d,%d,0,91,1,0,0,0)\nDispatchKey(%d,%d,1,91,0,0,0,0)\n' \
      $T $T $T $((T + 3000)) $T $((T + 3100)) >"$SCR/trigger.txt"
    "$ADB" -s "$SER" push "$SCR/trigger.txt" /data/local/tmp/trigger.txt >/dev/null
    "$ADB" -s "$SER" shell monkey -f /data/local/tmp/trigger.txt 1 >"$OUT/trigger.out" 2>&1 || true ;;
  M1-a)
    # patch 0003: extra_cmd 259 -> PushMsgHandler.a(push_json) -> BizInverseControl.pushAction action 13
    # -> InverseHandler text query -> POST xb.asr:8003/text-asr/v1 -> Directive(general_command, set_command)
    python3 - "$SCR/trigger.sh" "$PKG" <<'PY'
import json, sys, time
now = int(time.time())
push = {"english_domain": "BizInverseControl", "intent": "pushAction", "expiredDt": now + 900,
        "messageId": "emu-m1a-%d" % now,
        "data": {"action": "13", "action_key": "emu-m1a", "ts_start": now, "ts_expire": now + 900,
                 "value": {"text": "volume 3"}}}
open(sys.argv[1], "w").write("am broadcast -a action.com.cmcm.speaker.command -n %s/com.cmcm.xiaobao.speaker.impl.CommandReceiver "
                             "--ei extra_cmd 259 --es push_json '%s'\n" % (sys.argv[2], json.dumps(push, separators=(",", ":"))))
PY
    "$ADB" -s "$SER" push "$SCR/trigger.sh" /data/local/tmp/trigger.sh >/dev/null
    "$ADB" -s "$SER" shell sh /data/local/tmp/trigger.sh >"$OUT/trigger.out" 2>&1 || true ;;
  qnet-probe)
    # libqnet opens native sockets and ignores the Java proxy: DNAT the guest-resolved jp-h2asr IP (emulator
    # iptables only, wiped with the AVD) to the replica h2 listener on the host (10.200.2.2)
    # ping header is "PING <host> (<ip>) 56(84) bytes": take the first parenthesised group after the host only
    # (a greedy match picked "84" from "56(84)" and produced a bogus 84.0.0.0 rule)
    H2IP=$("$ADB" -s "$SER" shell ping -c1 -W2 jp-h2asr.ainirobot.com 2>/dev/null | tr -d '\r' \
      | sed -n 's/^PING [^ ]* (\([0-9]\{1,3\}\.[0-9]\{1,3\}\.[0-9]\{1,3\}\.[0-9]\{1,3\}\)).*/\1/p' | head -1)
    [ -n "$H2IP" ] || H2IP=203.0.113.111
    for ip in $(printf '%s\n' "$H2IP" 203.0.113.111 | sort -u); do
      "$ADB" -s "$SER" shell iptables -t nat -A OUTPUT -p tcp -d "$ip" --dport 443 -j DNAT --to-destination 10.200.2.2:$((BASE + 4))
    done
    "$ADB" -s "$SER" shell iptables -t nat -L OUTPUT -n | tr -d '\r' >"$OUT/guest-dnat.txt"
    "$ADB" -s "$SER" shell am broadcast -a action.com.cmcm.speaker.command \
      -n "$PKG/com.cmcm.xiaobao.speaker.impl.CommandReceiver" --ei extra_cmd 260 >"$OUT/trigger.out" 2>&1 || true ;;
esac
for i in $(seq 1 "$OBS"); do
  [ $((i % 2)) = 1 ] && [ "$i" -le 20 ] && "$ADB" -s "$SER" shell dumpsys media.player 2>/dev/null | tr -d '\r' >"$OUT/media-player-$i.txt"
  sleep 1
done
vol audio-after.txt
"$ADB" -s "$SER" shell ps | tr -d '\r' >"$OUT/ps-after.txt"
cp "$AVD_R/receipt.json" "$OUT/boot-receipt.json" 2>/dev/null || true
chmod 600 "$RAW"/* 2>/dev/null || true
cleanup; trap - EXIT
FINISHED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
set +e
"$VENV/bin/python" "$REPO/scripts/replica/m1_receipt.py" --scenario "$SCEN" --out "$OUT" --raw "$RAW" --apk "$APK" \
  --started "$STARTED" --trigger-at "$TRIG_AT" --finished "$FINISHED" --pkg "$PKG"
exit $?
