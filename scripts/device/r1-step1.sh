#!/usr/bin/env bash
# r1-step1.sh — cloud/server-replica R1 route A, STEP 1 ONLY (DD-14, user ruling 2026-11-30, G1 + su write).
# Pre-state record, hosts backup into /data/local/baobao-failover/orig, remount rw -> immediately ro test.
# Writes NOTHING to /system. No CA, no hosts edit, no adb root, no reboot, no setprop, no pm/am/settings, no logcat -c.
# Every device command goes through dev(); the calls below are the complete allowlist.
# Remote exit codes: Android 5.1 adb shell does not propagate them, so each command appends `; echo __rc=$?`.
# Exit: 0 ok | 1 failed (a step failed; see log) | 2 not-run (device unreachable) | 3 /system left rw (power-cycle restores ro)
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="$REPO/work/device/r1-step1-$TS"; SEC="$REPO/work/recon/secret/device/r1-step1-$TS"
mkdir -p "$OUT"; mkdir -p -m 700 "$REPO/work/recon/secret/device" "$SEC"
LOG="$OUT/device-commands.tsv"; printf 'n\tremote_rc\thost_rc\tcmd\n' >"$LOG"
BK=/data/local/baobao-failover/orig
H=/system/etc/hosts
n=0; RC=""; OUTF=""
dev() {  # dev <label> <device shell command>; sets RC (remote rc) and OUTF (raw output file)
  n=$((n + 1)); OUTF="$SEC/$(printf '%02d' $n)-$1.txt"
  timeout 30 "$ADB" -s "$SERIAL" shell "$2; echo __rc=\$?" 2>&1 | tr -d '\r' >"$OUTF"; local hrc=${PIPESTATUS[0]}
  chmod 600 "$OUTF"
  RC=$(grep -o '__rc=[0-9]*' "$OUTF" | tail -1 | cut -d= -f2); [ -n "$RC" ] || RC=x
  printf '%d\t%s\t%d\t%s\n' "$n" "$RC" "$hrc" "$2" >>"$LOG"
}
note() { printf -- '-\t-\t-\t# %s\n' "$*" >>"$LOG"; echo "$*"; }
sysmode() { grep -E ' /system ext4 ' "$OUTF" | awk '{split($4,o,","); print o[1]}'; }
md5of() { grep -o '^[0-9a-f]\{32\}' "$OUTF" | head -1; }
RES="$OUT/result.json"
finish() { printf '{"outcome":"%s","stopped_at":"%s","system_mode_final":"%s"}\n' "$1" "$2" "${3:-}" >"$RES"; echo "outcome=$1 at=$2"; exit "$4"; }

st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state -> $st"
[ "$st" = device ] || finish not-run connect "" 2

# ---- 1. pre-state (read-only) ----
dev su_id      "su -c id"
grep -q 'uid=0(' "$OUTF" || finish failed su_id "" 1
dev mounts_pre "cat /proc/mounts"; M0=$(sysmode); note "system mode pre = $M0"
[ "$M0" = ro ] || finish failed mounts_pre "$M0" 1
dev hosts_md5  "md5 $H"; MD5_0=$(md5of); note "hosts md5 pre = $MD5_0"
[ -n "$MD5_0" ] || finish failed hosts_md5 ro 1
dev hosts_ls   "ls -lZ $H"
# Windows adb.exe cannot write a WSL path directly: hand it the UNC form of the secret dir
timeout 30 "$ADB" -s "$SERIAL" pull "$H" "$(wslpath -w "$SEC/hosts.orig")" >"$SEC/pull.log" 2>&1; prc=$?
chmod 600 "$SEC/hosts.orig" 2>/dev/null; printf -- '-\t-\t%d\tadb pull %s (host side, read)\n' "$prc" "$H" >>"$LOG"
HOST_MD5=$(md5sum "$SEC/hosts.orig" 2>/dev/null | cut -d' ' -f1); note "hosts.orig host md5 = $HOST_MD5"
[ "$prc" = 0 ] && [ "$HOST_MD5" = "$MD5_0" ] || finish failed pull ro 1

# ---- 2. backup on /data (only write allowed in step 1) ----
# This su is AOSP 5.1 debug su: `su <user> <cmd> [args]` and it execs argv[2] directly (no shell). `-c` is parsed
# as the user name (getpwnam fails -> uid 0), so `su -c id` works but `su -c 'a b'` execs the whole string as one
# path (run 20261130T115738Z: "exec failed ... No such file or directory"). Use `su 0 <cmd> <args>`, one cmd each.
dev bk_mkdir   "su 0 mkdir -p $BK";                                      [ "$RC" = 0 ] || finish failed bk_mkdir ro 1
dev bk_chmod   "su 0 chmod 700 /data/local/baobao-failover $BK";       [ "$RC" = 0 ] || finish failed bk_chmod ro 1
dev bk_chown   "su 0 chown root:root /data/local/baobao-failover $BK"; [ "$RC" = 0 ] || finish failed bk_chown ro 1
dev bk_copy    "su 0 cp -p $H $BK/hosts";                               [ "$RC" = 0 ] || finish failed bk_copy ro 1
dev bk_ls      "su 0 ls -l $BK/hosts"
dev bk_verify  "su 0 md5 $BK/hosts"
MD5_BK=$(md5of); note "backup md5 = $MD5_BK"
[ "$MD5_BK" = "$MD5_0" ] || finish failed bk_verify ro 1

# ---- 3. remount test: rw, verify, IMMEDIATELY ro, verify. Nothing is written to /system. ----
back_to_ro() {  # remount ro, verify; one retry; sets M2
  local i
  for i in 1 2; do
    dev remount_ro "su 0 mount -o remount,ro /system"
    dev mounts_ro  "cat /proc/mounts"; M2=$(sysmode); note "system mode after remount ro (try $i) = $M2"
    [ "$M2" = ro ] && return 0
  done
  return 1
}
dev remount_rw "su 0 mount -o remount,rw /system"; RW_RC=$RC
dev mounts_rw  "cat /proc/mounts"; M1=$(sysmode); note "system mode after remount rw = $M1 (rc $RW_RC)"
if [ "$M1" != rw ]; then
  # rw did not take: stop. /system should still be ro; confirm it without further su.
  [ "$M1" = ro ] && finish failed remount_rw ro 1
  finish failed remount_rw "$M1" 1
fi
back_to_ro || finish failed remount_ro "$M2" 3

# ---- 4. post-check (read-only) ----
dev hosts_md5_post "md5 $H"; MD5_1=$(md5of); note "hosts md5 post = $MD5_1"
dev ps_post        "ps"; P_N=$(grep -c '^u0_a12 .*com.cmcm.xiaobao.speaker.taiwan' "$OUTF")
cp "$OUTF" "$SEC/ps.txt"
dev net_post       "ip -4 addr show wlan0"; W_IP=$(grep -o 'inet [0-9.]*/[0-9]*' "$OUTF" | head -1 | cut -d' ' -f2)
dev listen_post    "cat /proc/net/tcp /proc/net/tcp6 /proc/net/udp"
LISTEN=$(python3 - "$OUTF" <<'PY'
import socket, struct, sys
out = set()
for l in open(sys.argv[1]):
    p = l.split()
    if len(p) < 10 or ":" not in p[1] or p[0] == "sl":
        continue
    ip, port = p[1].split(":"); port = int(port, 16)
    ip = socket.inet_ntoa(struct.pack("<I", int(ip, 16))) if len(ip) == 8 else "::"
    if p[3] == "0A":
        out.add("tcp %s:%d" % (ip, port))
    elif p[3] == "07" and p[2].endswith(":0000"):
        out.add("udp %s:%d" % (ip, port))
print(";".join(sorted(out)))
PY
)
st2=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state (end) -> $st2"
EXP="tcp 0.0.0.0:9876;tcp 127.0.0.1:54332;tcp :::9090;udp 0.0.0.0:54321"
note "post: md5_equal=$([ "$MD5_1" = "$MD5_0" ] && echo yes || echo no) system=$M2 uid10012_procs=$P_N wlan0=$W_IP listeners=[$LISTEN]"
ok=1
[ "$MD5_1" = "$MD5_0" ] || ok=0
[ "$st2" = device ] || ok=0
[ "$P_N" = 4 ] || ok=0
[ "$W_IP" = 192.168.50.64/24 ] || ok=0
[ "$LISTEN" = "$EXP" ] || ok=0
python3 - "$OUT/post-check.json" "$MD5_0" "$MD5_1" "$MD5_BK" "$M0" "$M1" "$M2" "$P_N" "$W_IP" "$LISTEN" "$EXP" "$st2" <<'PY'
import json, sys
k = ["hosts_md5_pre", "hosts_md5_post", "backup_md5", "system_pre", "system_after_rw", "system_final",
     "uid10012_procs", "wlan0_ipv4", "listeners", "listeners_expected_r0_live", "adb_state_end"]
json.dump(dict(zip(k, sys.argv[2:])), open(sys.argv[1], "w"), indent=1)
PY
[ "$ok" = 1 ] && finish ok done ro 0
finish failed post_check ro 1
