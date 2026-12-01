#!/usr/bin/env bash
# r1-step2.sh — cloud/server-replica R1 route A, STEP 2 (DD-14/15/16): install hosts.new + the replica system CA.
# DRAFT — NEVER RUN against the device. Running it needs its own work order (G1 + su write, step 2).
# Writes on the device: /data/local/tmp/baobao-r1/ (adb push staging, removed at the end),
#   /data/local/baobao-failover/new/ (root 0700 copy, removed at the end), /system/etc/hosts,
#   /system/etc/security/cacerts/<CAHASH>.0. Nothing else. No adb root, no reboot, no setprop, no pm/am/settings.
# su is AOSP debug su: `su 0 <cmd> <args>`, one command per call, no shell, no redirection (r1-step1 finding).
# Fail closed (offline safety hardening):
#  * Every local artifact is pinned and checked first (hosts.new = original 25 B + only 192.168.50.10 jp-* lines;
#    CA = one certificate, subject_hash_old == file name, SHA256SUMS-ca.txt).
#  * The whole device preflight is read-only and runs BEFORE any write: adb state, su uid 0, /system ro, hosts md5
#    == original, backup md5 == original, CA absent, staging/new dirs absent, chcon present, reference attrs,
#    and the full health baseline (4 uid10012 procs, wlan0 IPv4, listeners). Any mismatch = exit 1, nothing written.
#  * After the first write a trap rolls back on ANY exit (error, signal, set -u). Rollback touches only what THIS run
#    changed, uses the backup only after its md5 is verified, then verifies hosts md5, CA absent, attrs, /system ro.
#  * Temp files (staging + /data/.../new) are removed and verified gone on every path.
#  * Health baseline is re-checked after install; a deviation is rolled back too.
# Exit: 0 ok | 1 failed, nothing left changed (preflight failure, or failure before any /system write; temp cleaned)
#       2 not-run (adb unreachable) | 3 /system left rw | 4 failed AFTER a /system write, rolled back and verified
#       5 rollback incomplete or refused (state unknown/foreign): read result.json, /data backup is in
#         /data/local/baobao-failover/orig/hosts (power-cycle keeps content)
# Env: ROLLBACK=1  manual rollback (read-only detection; acts only on hosts == hosts.new and CA == our CA md5)
#      PREFLIGHT_ONLY=1  run the read-only preflight and stop (exit 0, outcome preflight-ok)
#      ADB, SERIAL, R1S2_PUB, R1S2_OUT_BASE, R1S2_SEC_BASE  overrides (offline tests use a mock adb)
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
PUB="${R1S2_PUB:-$REPO/work/device/r1-step2}"
MD5_ORIG=655229278d7cfeb89681ab8a9348abdd          # r1-step1 20261130T115824Z, 25 bytes
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="${R1S2_OUT_BASE:-$REPO/work/device}/r1-step2-$TS"; SEC="${R1S2_SEC_BASE:-$REPO/work/recon/secret/device}/r1-step2-$TS"
mkdir -p "$OUT"; mkdir -p -m 700 "$(dirname "$SEC")" "$SEC"
LOG="$OUT/device-commands.tsv"; printf 'n\tremote_rc\thost_rc\tcmd\n' >"$LOG"
STG=/data/local/tmp/baobao-r1; FO=/data/local/baobao-failover; NEW=$FO/new; BK=$FO/orig
H=/system/etc/hosts
LISTEN_EXP="tcp 0.0.0.0:9876;tcp 127.0.0.1:54332;tcp :::9090;udp 0.0.0.0:54321"   # R0-live / r1-step1 baseline
n=0; RC=""; HRC=1; OUTF=""; SM=""; CAFILE=""; C=""; MD5_NEW=""; MD5_CA=""
MUT_STG=0; MUT_NEW=0; MUT_HOSTS=0; MUT_CA=0; MUT_RW=0; DONE=0; IN_RB=0

dev() {  # dev <label> <device shell command>; sets RC (remote rc, x = unknown), HRC (host rc), and OUTF
  n=$((n + 1)); OUTF="$SEC/$(printf '%02d' $n)-$1.txt"
  timeout 30 "$ADB" -s "$SERIAL" shell "$2; echo __rc=\$?" 2>&1 | tr -d '\r' >"$OUTF"; HRC=${PIPESTATUS[0]}
  chmod 600 "$OUTF"
  RC=$(grep -o '__rc=[0-9]*' "$OUTF" | tail -1 | cut -d= -f2); [ -n "$RC" ] || RC=x
  printf '%d\t%s\t%d\t%s\n' "$n" "$RC" "$HRC" "$2" >>"$LOG"
}
push() {  # push <local> <remote>
  local src="$1"
  case "$ADB" in *.exe) src=$(wslpath -w "$1") ;; esac
  timeout 30 "$ADB" -s "$SERIAL" push "$src" "$2" >>"$SEC/push.log" 2>&1; local r=$?
  printf -- '-\t-\t%d\tadb push %s %s\n' "$r" "$(basename "$1")" "$2" >>"$LOG"; return $r
}
note() { printf -- '-\t-\t-\t# %s\n' "$*" >>"$LOG"; echo "$*"; }
sysmode() { grep -E ' /system ext4 ' "$OUTF" | awk '{split($4,o,","); print o[1]}'; }
md5of() { grep -o '^[0-9a-f]\{32\}' "$OUTF" | head -1; }
absent() { [ "$HRC" = 0 ] && [ "$RC" != 0 ] && [ "$RC" != x ] && grep -q ': No such file or directory' "$OUTF" && ! grep -q 'exec failed' "$OUTF"; }
write_result() {  # write_result <outcome> <stopped_at> <system_mode>
  printf '{"outcome":"%s","stopped_at":"%s","system_mode_final":"%s","ca":"%s","touched":{"staging":%s,"new_dir":%s,"hosts":%s,"ca":%s,"system_rw_open":%s}}\n' \
    "$1" "$2" "${3:-}" "$CAFILE" "$MUT_STG" "$MUT_NEW" "$MUT_HOSTS" "$MUT_CA" "$MUT_RW" >"$OUT/result.json"
}
finish() { DONE=1; write_result "$1" "$2" "${3:-}"; echo "outcome=$1 at=$2"; exit "$4"; }
remount() {  # remount rw|ro ; verify via /proc/mounts; ro gets one retry
  local want=$1 i
  [ "$want" = rw ] && MUT_RW=1
  for i in 1 2; do
    dev "remount_$want" "su 0 mount -o remount,$want /system"
    dev "mounts_$want" "cat /proc/mounts"; SM=$(sysmode); note "system mode after remount $want (try $i) = $SM"
    if [ "$SM" = "$want" ]; then [ "$want" = ro ] && MUT_RW=0; return 0; fi
    if [ "$want" = rw ]; then [ "$SM" = ro ] && MUT_RW=0; return 1; fi
  done
  return 1
}
FAIL_AT=""; HEALTH_OK=0; HEALTH_NOTE=""; RB_NOTE=""; RB_BAD=0
ATTR_RE='^-rw-r--r-- +root +root +u:object_r:system_file:s0 '
health() {  # read-only; sets HEALTH_OK (same baseline as r1-step1: adb, 4 uid10012 procs, wlan0, listeners)
  dev ps_h "ps"; local pn; pn=$(grep -c '^u0_a12 .*com.cmcm.xiaobao.speaker.taiwan' "$OUTF")
  dev net_h "ip -4 addr show wlan0"; local wip; wip=$(grep -o 'inet [0-9.]*/[0-9]*' "$OUTF" | head -1 | cut -d' ' -f2)
  dev lsn_h "cat /proc/net/tcp /proc/net/tcp6 /proc/net/udp"
  local lis; lis=$(python3 - "$OUTF" <<'PY'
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
  local st; st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r')
  HEALTH_NOTE="adb=$st uid10012_procs=$pn wlan0=$wip listeners=[$lis]"; note "health: $HEALTH_NOTE"
  HEALTH_OK=0
  [ "$st" = device ] && [ "$pn" = 4 ] && [ "$wip" = 192.168.50.64/24 ] && [ "$lis" = "$LISTEN_EXP" ] && HEALTH_OK=1
}
local_checks() {  # offline pins on the artifacts; any failure = exit 1 before the device is contacted
  local f cnt
  [ -s "$PUB/hosts.new" ] || { echo "missing $PUB/hosts.new"; return 1; }
  MD5_NEW=$(md5sum "$PUB/hosts.new" | cut -d' ' -f1)
  [ "$(head -c 25 "$PUB/hosts.new" | md5sum | cut -d' ' -f1)" = "$MD5_ORIG" ] || { echo "hosts.new first 25 B != original"; return 1; }
  [ "$(wc -c <"$PUB/hosts.new")" -gt 25 ] && [ "$(wc -c <"$PUB/hosts.new")" -le 2048 ] || { echo "hosts.new size invalid"; return 1; }
  [ -z "$(tail -c 1 "$PUB/hosts.new")" ] || { echo "hosts.new must end with a newline"; return 1; }
  tail -c +26 "$PUB/hosts.new" | grep -Eqv $'^192\\.168\\.100\\.10\tjp-[a-z0-9.-]+\\.ainirobot\\.com$' && { echo "hosts.new has a line outside '192.168.50.10 jp-*.ainirobot.com'"; return 1; }
  cnt=$(cd "$PUB" && ls -1 | grep -Ec '^[0-9a-f]{8}\.0$'); [ "$cnt" = 1 ] || { echo "expected exactly one <hash>.0 in $PUB, found $cnt"; return 1; }
  CAFILE=$(cd "$PUB" && ls -1 | grep -E '^[0-9a-f]{8}\.0$'); C=/system/etc/security/cacerts/$CAFILE
  f="$PUB/$CAFILE"
  [ "$(grep -c 'BEGIN CERTIFICATE' "$f")" = 1 ] || { echo "$CAFILE must hold exactly one certificate"; return 1; }
  [ "$(openssl x509 -in "$f" -noout -subject_hash_old)" = "${CAFILE%.0}" ] || { echo "subject_hash_old != file name"; return 1; }
  openssl x509 -in "$f" -noout -text | grep -q 'CA:TRUE' || { echo "certificate is not a CA"; return 1; }
  [ "$(wc -c <"$f")" -le 20000 ] || { echo "CA file too large"; return 1; }
  [ -s "$PUB/SHA256SUMS-ca.txt" ] || { echo "missing $PUB/SHA256SUMS-ca.txt"; return 1; }
  grep -qE " $CAFILE\$" "$PUB/SHA256SUMS-ca.txt" || { echo "$CAFILE missing from SHA256SUMS-ca.txt"; return 1; }
  (cd "$PUB" && grep -E " (hosts\.new|$CAFILE)\$" SHA256SUMS-ca.txt | sha256sum -c --quiet) || { echo "SHA256SUMS-ca.txt mismatch"; return 1; }
  MD5_CA=$(md5sum "$f" | cut -d' ' -f1); return 0
}
CLEAN_BAD=0; RB_OK_RC=4; RB_OK_OUT=rolled_back
cleanup_temps() {
  CLEAN_BAD=0; local f
  if [ "$MUT_NEW" = 1 ]; then
    dev cln_new_ls "su 0 ls $NEW"
    if [ "$RC" = 0 ]; then
      for f in hosts.new "$CAFILE"; do
        [ -n "$f" ] || continue
        dev cln_new_f "su 0 ls -ld $NEW/$f"
        if [ "$RC" = 0 ]; then dev cln_new_rm "su 0 rm $NEW/$f"; fi
      done
      dev cln_new_rmdir "su 0 rmdir $NEW"
    fi
    dev cln_new_chk "su 0 ls -ld $NEW"
    if [ "$RC" != 0 ] && absent; then MUT_NEW=0; else CLEAN_BAD=1; note "cleanup: $NEW still present"; fi
  fi
  if [ "$MUT_STG" = 1 ]; then
    dev cln_stg "for f in $STG/hosts.new $STG/$CAFILE; do [ -e \"\$f\" ] && rm \"\$f\"; done; [ -d $STG ] && rmdir $STG"
    dev cln_stg_chk "ls -ld $STG"
    if [ "$RC" != 0 ] && absent; then MUT_STG=0; else CLEAN_BAD=1; note "cleanup: $STG still present"; fi
  fi
}

rollback_changes() {
  [ "$IN_RB" = 1 ] && return; IN_RB=1; RB_BAD=0; RB_NOTE=""
  trap '' INT TERM HUP
  note "ROLLBACK starting (at=$FAIL_AT hosts=$MUT_HOSTS ca=$MUT_CA rw=$MUT_RW)"
  if [ "$MUT_HOSTS" = 1 ] || [ "$MUT_CA" = 1 ]; then
    if [ "$MUT_RW" = 0 ]; then
      remount rw || { RB_BAD=1; RB_NOTE="$RB_NOTE remount_rw_failed;"; }
    fi
    if [ "$MUT_HOSTS" = 1 ] && [ "$MUT_RW" = 1 ]; then
      dev rb_bk_md5 "su 0 md5 $BK/hosts"
      if [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_ORIG" ]; then
        dev rb_h_cp    "su 0 cp $BK/hosts $H";                    [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_cp;"; }
        dev rb_h_chown "su 0 chown root:root $H";                 [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chown;"; }
        dev rb_h_chmod "su 0 chmod 644 $H";                       [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chmod;"; }
        dev rb_h_chcon "su 0 chcon u:object_r:system_file:s0 $H"; [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chcon;"; }
      else
        RB_BAD=1; RB_NOTE="$RB_NOTE backup_md5_mismatch;"
      fi
    fi
    if [ "$MUT_CA" = 1 ] && [ "$MUT_RW" = 1 ]; then
      dev rb_ca_chk0 "su 0 ls -ld $C"
      if [ "$RC" = 0 ]; then
        dev rb_ca_rm "su 0 rm $C"; [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE ca_rm;"; }
      elif ! absent; then
        RB_BAD=1; RB_NOTE="$RB_NOTE ca_stat;"
      fi
    fi
    remount ro || { RB_BAD=1; RB_NOTE="$RB_NOTE remount_ro_failed;"; }
    if [ "$MUT_HOSTS" = 1 ]; then
      dev rb_h_md5 "md5 $H";    [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_ORIG" ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_md5_verify;"; }
      dev rb_h_ls  "ls -lZ $H"; grep -Eq -- "$ATTR_RE" "$OUTF"                 || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_attr_verify;"; }
    fi
    if [ "$MUT_CA" = 1 ]; then
      dev rb_ca_chk "ls -lZ $C"; { [ "$RC" != 0 ] && absent; }                 || { RB_BAD=1; RB_NOTE="$RB_NOTE ca_still_present;"; }
    fi
  elif [ "$MUT_RW" = 1 ]; then
    remount ro || { RB_BAD=1; RB_NOTE="$RB_NOTE remount_ro_failed;"; }
  fi
  cleanup_temps; [ "$CLEAN_BAD" = 0 ] || RB_BAD=1
  dev rb_mounts_end "cat /proc/mounts"; SM=$(sysmode)
  [ "$SM" = ro ] && MUT_RW=0
  note "ROLLBACK done (system=$SM rw=$MUT_RW bad=$RB_BAD note='$RB_NOTE')"
  [ "$SM" = ro ] || finish failed "rollback_${FAIL_AT}_rw_open" "${SM:-unknown}" 3
  [ "$RB_BAD" = 0 ] || finish failed "rollback_${FAIL_AT}_incomplete" "$SM" 5
  finish "$RB_OK_OUT" "$FAIL_AT" "$SM" "$RB_OK_RC"
}
preflight() {  # strictly read-only checks on device before any write; any mismatch = exit 1, nothing written
  local st m0 mbk
  st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state -> $st"
  [ "$st" = device ] || finish not-run connect "" 2
  dev pre_su_id    "su -c id";           [ "$RC" = 0 ] && grep -q 'uid=0(' "$OUTF"        || finish failed pre_su_id "" 1
  dev pre_mounts   "cat /proc/mounts";   SM=$(sysmode); note "system mode pre = $SM"
  [ "$SM" = ro ]                                                                           || finish failed pre_mounts "${SM:-unknown}" 1
  dev pre_h_md5    "md5 $H";             m0=$(md5of); note "hosts md5 pre = $m0"
  [ "$RC" = 0 ] && [ "$m0" = "$MD5_ORIG" ]                                                 || finish failed pre_hosts_md5 "$SM" 1
  dev pre_h_ls     "ls -lZ $H";          [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF"  || finish failed pre_hosts_attrs "$SM" 1
  dev pre_bk_md5   "su 0 md5 $BK/hosts"; mbk=$(md5of); note "backup md5 pre = $mbk"
  [ "$RC" = 0 ] && [ "$mbk" = "$MD5_ORIG" ]                                                || finish failed pre_backup_md5 "$SM" 1
  dev pre_ca_abs   "ls -lZ $C";          [ "$RC" != 0 ] && absent                          || finish failed pre_ca_exists "$SM" 1
  dev pre_ca_ref   "ls -lZ /system/etc/security/cacerts"
  [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF"                                          || finish failed pre_cacerts_ref "$SM" 1
  dev pre_chcon    "ls -l /system/bin/chcon"; [ "$RC" = 0 ]                                || finish failed pre_chcon "$SM" 1
  dev pre_stg_abs  "ls -ld $STG";        [ "$RC" != 0 ] && absent                          || finish failed pre_stg_exists "$SM" 1
  dev pre_new_abs  "su 0 ls -ld $NEW";   [ "$RC" != 0 ] && absent                          || finish failed pre_new_exists "$SM" 1
  health; [ "$HEALTH_OK" = 1 ]                                                             || finish failed pre_health "$SM" 1
}

manual_rollback() {  # read-only detection; acts only on hosts == hosts.new and CA == our CA md5
  local st mh mc
  st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state -> $st"
  [ "$st" = device ] || finish not-run connect "" 2
  dev rb_su_id   "su -c id";           [ "$RC" = 0 ] && grep -q 'uid=0(' "$OUTF" || finish failed rb_su_id "" 1
  dev rb_mounts  "cat /proc/mounts";   SM=$(sysmode)
  if [ "$SM" = rw ]; then MUT_RW=1
  elif [ "$SM" != ro ]; then finish failed rb_mounts_pre "${SM:-unknown}" 1; fi
  dev rb_bk_md5  "su 0 md5 $BK/hosts"; [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_ORIG" ] || finish failed rb_backup_md5 "$SM" 1
  dev rb_h_md5   "md5 $H";             [ "$RC" = 0 ]                             || finish failed rb_hosts_md5 "$SM" 5
  mh=$(md5of)
  if   [ "$mh" = "$MD5_NEW" ];  then MUT_HOSTS=1
  elif [ "$mh" = "$MD5_ORIG" ]; then MUT_HOSTS=0
  else finish failed rb_foreign_hosts "$SM" 5; fi
  dev rb_c_ls "ls -ld $C"
  if [ "$RC" != 0 ] && absent; then MUT_CA=0
  elif [ "$RC" = 0 ]; then
    dev rb_c_md5 "md5 $C"; [ "$RC" = 0 ] || finish failed rb_ca_md5 "$SM" 5
    mc=$(md5of); [ "$mc" = "$MD5_CA" ] && MUT_CA=1 || finish failed rb_foreign_ca "$SM" 5
  else finish failed rb_ca_stat "$SM" 5; fi
  dev rb_new_ls "su 0 ls -ld $NEW"
  if [ "$RC" = 0 ]; then MUT_NEW=1
  elif absent; then MUT_NEW=0
  else finish failed rb_new_stat "$SM" 5; fi
  dev rb_stg_ls "ls -ld $STG"
  if [ "$RC" = 0 ]; then MUT_STG=1
  elif absent; then MUT_STG=0
  else finish failed rb_stg_stat "$SM" 5; fi
  if [ "$MUT_HOSTS" = 0 ] && [ "$MUT_CA" = 0 ] && [ "$MUT_NEW" = 0 ] && [ "$MUT_STG" = 0 ] && [ "$MUT_RW" = 0 ]; then
    note "manual rollback: already in original state"; finish ok already_original "$SM" 0
  fi
  FAIL_AT=manual_rollback; RB_OK_RC=0; RB_OK_OUT=ok; rollback_changes
}

on_exit() {
  local rc=$?
  [ "$DONE" = 1 ] && return
  if [ "$MUT_HOSTS" = 1 ] || [ "$MUT_CA" = 1 ] || [ "$MUT_RW" = 1 ] || [ "$MUT_NEW" = 1 ] || [ "$MUT_STG" = 1 ]; then
    [ -n "$FAIL_AT" ] || FAIL_AT="trap_rc_$rc"
    rollback_changes
  else
    write_result failed "${FAIL_AT:-aborted}" "${SM:-}"
  fi
}

# ---- main ----
local_checks || finish failed local_checks "" 1
[ "${ROLLBACK:-0}" = 1 ] && manual_rollback
preflight
[ "${PREFLIGHT_ONLY:-0}" = 1 ] && finish preflight-ok done "$SM" 0

trap on_exit EXIT
trap 'FAIL_AT=signal; exit 130' INT TERM HUP

RB_OK_RC=1; RB_OK_OUT=failed
MUT_STG=1
dev mk_stg     "mkdir $STG";                                   [ "$RC" = 0 ] || { FAIL_AT=mk_stg; rollback_changes; }
push "$PUB/hosts.new" "$STG/hosts.new"                                       || { FAIL_AT=push_hosts; rollback_changes; }
push "$PUB/$CAFILE"   "$STG/$CAFILE"                                         || { FAIL_AT=push_ca; rollback_changes; }
dev stg_md5_h  "md5 $STG/hosts.new"; [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_NEW" ] || { FAIL_AT=stg_md5_hosts; rollback_changes; }
dev stg_md5_c  "md5 $STG/$CAFILE";   [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_CA" ]  || { FAIL_AT=stg_md5_ca; rollback_changes; }

MUT_NEW=1
dev mk_new     "su 0 mkdir $NEW";                              [ "$RC" = 0 ] || { FAIL_AT=mk_new; rollback_changes; }
dev new_chmod  "su 0 chmod 700 $NEW";                          [ "$RC" = 0 ] || { FAIL_AT=new_chmod; rollback_changes; }
dev new_chown  "su 0 chown root:root $NEW";                    [ "$RC" = 0 ] || { FAIL_AT=new_chown; rollback_changes; }
dev new_cp_h   "su 0 cp $STG/hosts.new $NEW/hosts.new";        [ "$RC" = 0 ] || { FAIL_AT=new_cp_hosts; rollback_changes; }
dev new_cp_c   "su 0 cp $STG/$CAFILE $NEW/$CAFILE";            [ "$RC" = 0 ] || { FAIL_AT=new_cp_ca; rollback_changes; }
dev new_md5_h  "su 0 md5 $NEW/hosts.new"; [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_NEW" ] || { FAIL_AT=new_md5_hosts; rollback_changes; }
dev new_md5_c  "su 0 md5 $NEW/$CAFILE";   [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_CA" ]  || { FAIL_AT=new_md5_ca; rollback_changes; }

remount rw || { FAIL_AT=remount_rw; rollback_changes; }
RB_OK_RC=4; RB_OK_OUT=rolled_back

MUT_HOSTS=1
dev inst_h_cp    "su 0 cp $NEW/hosts.new $H";                  [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_cp; rollback_changes; }
dev inst_h_chown "su 0 chown root:root $H";                    [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chown; rollback_changes; }
dev inst_h_chmod "su 0 chmod 644 $H";                          [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chmod; rollback_changes; }
dev inst_h_chcon "su 0 chcon u:object_r:system_file:s0 $H";    [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chcon; rollback_changes; }

MUT_CA=1
dev inst_c_cp    "su 0 cp $NEW/$CAFILE $C";                    [ "$RC" = 0 ] || { FAIL_AT=inst_ca_cp; rollback_changes; }
dev inst_c_chown "su 0 chown root:root $C";                    [ "$RC" = 0 ] || { FAIL_AT=inst_ca_chown; rollback_changes; }
dev inst_c_chmod "su 0 chmod 644 $C";                          [ "$RC" = 0 ] || { FAIL_AT=inst_ca_chmod; rollback_changes; }
dev inst_c_chcon "su 0 chcon u:object_r:system_file:s0 $C";    [ "$RC" = 0 ] || { FAIL_AT=inst_ca_chcon; rollback_changes; }

remount ro || { FAIL_AT=remount_ro; rollback_changes; }

dev v_h_md5 "md5 $H";    [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_NEW" ] || { FAIL_AT=verify_hosts_md5; rollback_changes; }
dev v_h_ls  "ls -lZ $H"; [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF" || { FAIL_AT=verify_hosts_attrs; rollback_changes; }
dev v_c_md5 "md5 $C";    [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_CA" ]  || { FAIL_AT=verify_ca_md5; rollback_changes; }
dev v_c_ls  "ls -lZ $C"; [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF" || { FAIL_AT=verify_ca_attrs; rollback_changes; }

cleanup_temps; [ "$CLEAN_BAD" = 0 ] || { FAIL_AT=cleanup; rollback_changes; }
health;        [ "$HEALTH_OK" = 1 ] || { FAIL_AT=post_health; rollback_changes; }
dev mounts_end "cat /proc/mounts"; SM=$(sysmode)
[ "$SM" = ro ] || { FAIL_AT=post_mounts_ro; rollback_changes; }
finish ok done "$SM" 0
