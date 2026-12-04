#!/usr/bin/env bash
# hosts-repoint.sh — baoserver P4 cutover B (DD-9): repoint speaker /system/etc/hosts from 192.168.50.10 to 192.168.50.12.
# Writes on the device:
#   /data/local/tmp/baobao-repoint/         (adb push staging, removed at end)
#   /data/local/baobao-failover/new/        (root 0700 copy, removed at end)
#   /data/local/baobao-failover/pre-112/    (root 0700 backup of .10 hosts, kept for rollback)
#   /system/etc/hosts                       (rewritten .10 -> .112; root:root 0644 system_file)
# Nothing else: CA 1bbc61a8.0 and /data/local/baobao-failover/orig/hosts are untouched. No reboot, no adb root.
# Exit: 0 ok | 1 preflight/pre-write failure | 2 adb unreachable | 3 /system left rw
#       4 failed AFTER /system write, rolled back to .10 and verified | 5 rollback incomplete/refused
# Env: ROLLBACK=1 (restore .10 from pre-112/hosts) | PREFLIGHT_ONLY=1 (read-only preflight only)
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB="${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}"
SERIAL="${SERIAL:-192.168.50.64:9876}"
MD5_ORIG=655229278d7cfeb89681ab8a9348abdd   # stock /system/etc/hosts (25 B)
MD5_10=c19ca77a208bbd11aeaadba3eca6d615     # R1 step-2 .10 hosts (271 B)
MD5_112_PREV=f5fa6214f0aa03c144866c12786da54a # prior P4 cutover B .112 hosts (277 B)
MD5_112_MQTT=a6dd2a0f48049c8d06ca4da7ed8f394f # P4 .112 + Aliyun MQTT host (342 B)
MD5_112=78315a6239417bf7bd8975f3406d5b9c    # P4 cutover B .112 + MQTT + xb.asr (379 B)
MD5_CA=c3defcb3b2809f0b0f59580dbded8eee     # installed replica CA 1bbc61a8.0
CA_PATH=/system/etc/security/cacerts/1bbc61a8.0
H=/system/etc/hosts
STG=/data/local/tmp/baobao-repoint
FO=/data/local/baobao-failover
NEW=$FO/new
BK_ORIG=$FO/orig
BK_112=$FO/pre-112
BK_MQTT=$FO/pre-mqtt
LISTEN_EXP="tcp 0.0.0.0:9876;tcp 127.0.0.1:54332;tcp :::9090;udp 0.0.0.0:54321"
ATTR_RE='^-rw-r--r-- +root +root +u:object_r:system_file:s0 '

TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="${REPOINT_OUT_BASE:-$REPO/work/device}/hosts-repoint-$TS"
SEC="${REPOINT_SEC_BASE:-$REPO/work/recon/secret/device}/hosts-repoint-$TS"
mkdir -p "$OUT"; mkdir -p -m 700 "$(dirname "$SEC")" "$SEC"
LOG="$OUT/device-commands.tsv"; printf 'n\tremote_rc\thost_rc\tcmd\n' >"$LOG"
HOSTS_112="$OUT/hosts.112"

n=0; RC=""; HRC=1; OUTF=""; SM=""; M0_PRE=""; RB_SRC="$BK_112/hosts"; RB_EXP_MD5="$MD5_10"
MUT_STG=0; MUT_NEW=0; MUT_HOSTS=0; MUT_RW=0; DONE=0; IN_RB=0
FAIL_AT=""; HEALTH_OK=0; HEALTH_NOTE=""; RB_NOTE=""; RB_BAD=0

dev() {
  n=$((n + 1)); OUTF="$SEC/$(printf '%02d' $n)-$1.txt"
  timeout 30 "$ADB" -s "$SERIAL" shell "$2; echo __rc=\$?" 2>&1 | tr -d '\r' >"$OUTF"; HRC=${PIPESTATUS[0]}
  chmod 600 "$OUTF"
  RC=$(grep -o '__rc=[0-9]*' "$OUTF" | tail -1 | cut -d= -f2); [ -n "$RC" ] || RC=x
  printf '%d\t%s\t%d\t%s\n' "$n" "$RC" "$HRC" "$2" >>"$LOG"
}
push() {
  local src="$1"
  case "$ADB" in *.exe) src=$(wslpath -w "$1") ;; esac
  timeout 30 "$ADB" -s "$SERIAL" push "$src" "$2" >>"$SEC/push.log" 2>&1; local r=$?
  printf -- '-\t-\t%d\tadb push %s %s\n' "$r" "$(basename "$1")" "$2" >>"$LOG"; return $r
}
note() { printf -- '-\t-\t-\t# %s\n' "$*" >>"$LOG"; echo "$*"; }
sysmode() { grep -E ' /system ext4 ' "$OUTF" | awk '{split($4,o,","); print o[1]}'; }
md5of() { grep -o '^[0-9a-f]\{32\}' "$OUTF" | head -1; }
absent() { [ "$HRC" = 0 ] && [ "$RC" != 0 ] && [ "$RC" != x ] && grep -q ': No such file or directory' "$OUTF" && ! grep -q 'exec failed' "$OUTF"; }
write_result() {
  printf '{"outcome":"%s","stopped_at":"%s","system_mode_final":"%s","target_ip":"192.168.50.12","hosts_md5_expected":"%s","touched":{"staging":%s,"new_dir":%s,"hosts":%s,"system_rw_open":%s}}\n' \
    "$1" "$2" "${3:-}" "$MD5_112" "$MUT_STG" "$MUT_NEW" "$MUT_HOSTS" "$MUT_RW" >"$OUT/result.json"
}
finish() { DONE=1; write_result "$1" "$2" "${3:-}"; echo "outcome=$1 at=$2"; exit "$4"; }

remount() {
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

health() {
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

local_build_and_check() {
  python3 - "$HOSTS_112" "$MD5_112" <<'PY'
import hashlib, sys
out_path, exp_md5 = sys.argv[1], sys.argv[2]
data = (
    b"127.0.0.1\t\t    localhost\n"
    b"192.168.50.12\tjp-ovs.ainirobot.com\n"
    b"192.168.50.12\tjp-passport.ainirobot.com\n"
    b"192.168.50.12\tjp-xiaobaoapispeaker.ainirobot.com\n"
    b"192.168.50.12\tjp-h2asr.ainirobot.com\n"
    b"192.168.50.12\tjp-h2tts.ainirobot.com\n"
    b"192.168.50.12\tjp-api.update.ainirobot.com\n"
    b"192.168.50.12\ta1baoserver.iot-as-mqtt.cn-shanghai.aliyuncs.com\n"
    b"192.168.50.12\txb.asr.ainirobot.com\n"
)
got = hashlib.md5(data).hexdigest()
if got != exp_md5:
    raise SystemExit(f"hosts.112 md5 mismatch: {got} != {exp_md5}")
with open(out_path, "wb") as f:
    f.write(data)
PY
}

CLEAN_BAD=0; RB_OK_RC=4; RB_OK_OUT=rolled_back
cleanup_temps() {
  CLEAN_BAD=0
  if [ "$MUT_NEW" = 1 ]; then
    dev cln_new_ls "su 0 ls $NEW"
    if [ "$RC" = 0 ]; then
      dev cln_new_f "su 0 ls -ld $NEW/hosts.112"
      if [ "$RC" = 0 ]; then dev cln_new_rm "su 0 rm $NEW/hosts.112"; fi
      dev cln_new_rmdir "su 0 rmdir $NEW"
    fi
    dev cln_new_chk "su 0 ls -ld $NEW"
    if [ "$RC" != 0 ] && absent; then MUT_NEW=0; else CLEAN_BAD=1; note "cleanup: $NEW still present"; fi
  fi
  if [ "$MUT_STG" = 1 ]; then
    dev cln_stg "if [ -e $STG/hosts.112 ]; then rm $STG/hosts.112; fi; if [ -d $STG ]; then rmdir $STG; fi"
    dev cln_stg_chk "ls -ld $STG"
    if [ "$RC" != 0 ] && absent; then MUT_STG=0; else CLEAN_BAD=1; note "cleanup: $STG still present"; fi
  fi
}

rollback_changes() {
  [ "$IN_RB" = 1 ] && return; IN_RB=1; RB_BAD=0; RB_NOTE=""
  trap '' INT TERM HUP
  note "ROLLBACK starting (at=$FAIL_AT hosts=$MUT_HOSTS rw=$MUT_RW)"
  if [ "$MUT_HOSTS" = 1 ]; then
    if [ "$MUT_RW" = 0 ]; then
      remount rw || { RB_BAD=1; RB_NOTE="$RB_NOTE remount_rw_failed;"; }
    fi
    if [ "$MUT_RW" = 1 ]; then
      dev rb_bk_md5 "su 0 md5 $RB_SRC"
      if [ "$RC" = 0 ] && [ "$(md5of)" = "$RB_EXP_MD5" ]; then
        dev rb_h_cp    "su 0 cp $RB_SRC $H";                 [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_cp;"; }
        dev rb_h_chown "su 0 chown root:root $H";                 [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chown;"; }
        dev rb_h_chmod "su 0 chmod 644 $H";                       [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chmod;"; }
        dev rb_h_chcon "su 0 chcon u:object_r:system_file:s0 $H"; [ "$RC" = 0 ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_chcon;"; }
      else
        RB_BAD=1; RB_NOTE="$RB_NOTE pre112_backup_md5_mismatch;"
      fi
    fi
    remount ro || { RB_BAD=1; RB_NOTE="$RB_NOTE remount_ro_failed;"; }
    dev rb_h_md5 "md5 $H";    [ "$RC" = 0 ] && [ "$(md5of)" = "$RB_EXP_MD5" ] || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_md5_verify;"; }
    dev rb_h_ls  "ls -lZ $H"; grep -Eq -- "$ATTR_RE" "$OUTF"               || { RB_BAD=1; RB_NOTE="$RB_NOTE hosts_attr_verify;"; }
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

preflight() {
  local st m0 mca mbk bk112_m bkmqtt_m
  st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state -> $st"
  [ "$st" = device ] || finish not-run connect "" 2
  dev pre_su_id    "su -c id";              [ "$RC" = 0 ] && grep -q 'uid=0(' "$OUTF"        || finish failed pre_su_id "" 1
  dev pre_mounts   "cat /proc/mounts";      SM=$(sysmode); note "system mode pre = $SM"
  [ "$SM" = ro ]                                                                              || finish failed pre_mounts "${SM:-unknown}" 1
  dev pre_h_md5    "md5 $H";                m0=$(md5of); M0_PRE="$m0"; note "hosts md5 pre = $m0"
  [ "$RC" = 0 ] && { [ "$m0" = "$MD5_10" ] || [ "$m0" = "$MD5_112_PREV" ] || [ "$m0" = "$MD5_112_MQTT" ] || [ "$m0" = "$MD5_112" ]; } || finish failed pre_hosts_md5 "$SM" 1
  dev pre_h_ls     "ls -lZ $H";             [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF"  || finish failed pre_hosts_attrs "$SM" 1
  dev pre_ca_md5   "md5 $CA_PATH";          mca=$(md5of); note "ca md5 pre = $mca"
  [ "$RC" = 0 ] && [ "$mca" = "$MD5_CA" ]                                                     || finish failed pre_ca_md5 "$SM" 1
  dev pre_ca_ls    "ls -lZ $CA_PATH";       [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF"  || finish failed pre_ca_attrs "$SM" 1
  dev pre_orig_md5 "su 0 md5 $BK_ORIG/hosts"; mbk=$(md5of); note "orig backup md5 = $mbk"
  [ "$RC" = 0 ] && [ "$mbk" = "$MD5_ORIG" ]                                                   || finish failed pre_orig_backup_md5 "$SM" 1
  dev pre_chcon    "ls -l /system/bin/chcon"; [ "$RC" = 0 ]                                   || finish failed pre_chcon "$SM" 1
  dev pre_stg_abs  "ls -ld $STG";           [ "$RC" != 0 ] && absent                          || finish failed pre_stg_exists "$SM" 1
  dev pre_new_abs  "su 0 ls -ld $NEW";      [ "$RC" != 0 ] && absent                          || finish failed pre_new_exists "$SM" 1
  dev pre_bk112_ls "su 0 ls -ld $BK_112/hosts"
  if [ "$RC" = 0 ]; then
    dev pre_bk112_md5 "su 0 md5 $BK_112/hosts"; bk112_m=$(md5of)
    [ "$RC" = 0 ] && { [ "$bk112_m" = "$MD5_10" ] || { [ "$m0" != "$MD5_10" ] && [ "$bk112_m" = "$MD5_112_MQTT" ]; }; } || finish failed pre_112_foreign "$SM" 1
    RB_SRC="$BK_112/hosts"; RB_EXP_MD5="$bk112_m"
  elif ! absent; then
    finish failed pre_112_stat "$SM" 1
  elif [ "$m0" = "$MD5_112_PREV" ] || [ "$m0" = "$MD5_112_MQTT" ] || [ "$m0" = "$MD5_112" ]; then
    dev pre_bkmqtt_md5 "su 0 md5 $BK_MQTT/hosts"; bkmqtt_m=$(md5of)
    [ "$RC" = 0 ] && { [ "$bkmqtt_m" = "$MD5_112_PREV" ] || [ "$bkmqtt_m" = "$MD5_10" ]; } || finish failed pre_hosts_md5_bk "$SM" 1
    if [ "$m0" = "$MD5_112" ]; then
      RB_SRC="$BK_MQTT/hosts"; RB_EXP_MD5="$bkmqtt_m"
    else
      RB_SRC="$BK_112/hosts"; RB_EXP_MD5="$m0"
    fi
  else
    RB_SRC="$BK_112/hosts"; RB_EXP_MD5="$MD5_10"
  fi
  health; [ "$HEALTH_OK" = 1 ]                                                                || finish failed pre_health "$SM" 1
}

manual_rollback() {
  local st mh bkm
  st=$(timeout 15 "$ADB" -s "$SERIAL" get-state 2>&1 | tr -d '\r'); note "adb get-state -> $st"
  [ "$st" = device ] || finish not-run connect "" 2
  dev rb_su_id   "su -c id";              [ "$RC" = 0 ] && grep -q 'uid=0(' "$OUTF" || finish failed rb_su_id "" 1
  dev rb_mounts  "cat /proc/mounts";      SM=$(sysmode)
  if [ "$SM" = rw ]; then MUT_RW=1
  elif [ "$SM" != ro ]; then finish failed rb_mounts_pre "${SM:-unknown}" 1; fi
  dev rb_bk_md5 "su 0 md5 $BK_112/hosts"; bkm=$(md5of)
  if [ "$RC" = 0 ] && { [ "$bkm" = "$MD5_10" ] || [ "$bkm" = "$MD5_112_MQTT" ]; }; then
    RB_SRC="$BK_112/hosts"; RB_EXP_MD5="$bkm"
  else
    dev rb_bkmqtt_md5 "su 0 md5 $BK_MQTT/hosts"; bkm=$(md5of)
    [ "$RC" = 0 ] && { [ "$bkm" = "$MD5_112_PREV" ] || [ "$bkm" = "$MD5_10" ]; } || finish failed rb_backup_md5 "$SM" 1
    RB_SRC="$BK_MQTT/hosts"; RB_EXP_MD5="$bkm"
  fi
  dev rb_h_md5   "md5 $H";                [ "$RC" = 0 ]                              || finish failed rb_hosts_md5 "$SM" 5
  mh=$(md5of)
  if   [ "$mh" = "$MD5_112" ] || [ "$mh" = "$MD5_112_MQTT" ] || [ "$mh" = "$MD5_112_PREV" ]; then
    [ "$mh" = "$RB_EXP_MD5" ] && MUT_HOSTS=0 || MUT_HOSTS=1
  elif [ "$mh" = "$MD5_10"  ]; then MUT_HOSTS=0
  else finish failed rb_foreign_hosts "$SM" 5; fi
  dev rb_new_ls "su 0 ls -ld $NEW"
  if [ "$RC" = 0 ]; then MUT_NEW=1; elif absent; then MUT_NEW=0; else finish failed rb_new_stat "$SM" 5; fi
  dev rb_stg_ls "ls -ld $STG"
  if [ "$RC" = 0 ]; then MUT_STG=1; elif absent; then MUT_STG=0; else finish failed rb_stg_stat "$SM" 5; fi
  if [ "$MUT_HOSTS" = 0 ] && [ "$MUT_NEW" = 0 ] && [ "$MUT_STG" = 0 ] && [ "$MUT_RW" = 0 ]; then
    note "manual rollback: already at .10 hosts"; finish ok already_at_10 "$SM" 0
  fi
  FAIL_AT=manual_rollback; RB_OK_RC=0; RB_OK_OUT=ok; rollback_changes
}

on_exit() {
  local rc=$?
  [ "$DONE" = 1 ] && return
  if [ "$MUT_HOSTS" = 1 ] || [ "$MUT_RW" = 1 ] || [ "$MUT_NEW" = 1 ] || [ "$MUT_STG" = 1 ]; then
    [ -n "$FAIL_AT" ] || FAIL_AT="trap_rc_$rc"
    rollback_changes
  else
    write_result failed "${FAIL_AT:-aborted}" "${SM:-}"
  fi
}

local_build_and_check || finish failed local_checks "" 1
[ "${ROLLBACK:-0}" = 1 ] && manual_rollback
preflight
[ "${PREFLIGHT_ONLY:-0}" = 1 ] && finish preflight-ok done "$SM" 0
[ "$M0_PRE" = "$MD5_112" ] && finish ok already_at_112 "$SM" 0

trap on_exit EXIT
trap 'FAIL_AT=signal; exit 130' INT TERM HUP

RB_OK_RC=1; RB_OK_OUT=failed

# Backup current pre-cutover hosts to /data/local/baobao-failover/pre-112/hosts (never overwriting an existing .10 backup)
dev pre112_ls "su 0 ls -ld $BK_112"
if [ "$RC" != 0 ] && absent; then
  dev mk_bk112 "su 0 mkdir $BK_112";       [ "$RC" = 0 ] || finish failed mk_bk112 "$SM" 1
  dev chm_bk112 "su 0 chmod 700 $BK_112";  [ "$RC" = 0 ] || finish failed chm_bk112 "$SM" 1
  dev cho_bk112 "su 0 chown root:root $BK_112"; [ "$RC" = 0 ] || finish failed cho_bk112 "$SM" 1
fi
dev pre112_f_chk "su 0 md5 $BK_112/hosts"; existing_bk=$(md5of)
if [ "$RC" != 0 ] || { [ "$existing_bk" != "$MD5_10" ] && [ "$existing_bk" != "$MD5_112_MQTT" ]; }; then
  dev cp_bk112  "su 0 cp $H $BK_112/hosts";          [ "$RC" = 0 ] || finish failed cp_bk112 "$SM" 1
  dev cho_bkf   "su 0 chown root:root $BK_112/hosts"; [ "$RC" = 0 ] || finish failed cho_bkf "$SM" 1
  dev chm_bkf   "su 0 chmod 600 $BK_112/hosts";       [ "$RC" = 0 ] || finish failed chm_bkf "$SM" 1
  dev md5_bk112 "su 0 md5 $BK_112/hosts"
  [ "$RC" = 0 ] && [ "$(md5of)" = "$RB_EXP_MD5" ] || finish failed md5_bk112 "$SM" 1
fi

MUT_STG=1
dev mk_stg "mkdir $STG";                                   [ "$RC" = 0 ] || { FAIL_AT=mk_stg; rollback_changes; }
push "$HOSTS_112" "$STG/hosts.112"                                       || { FAIL_AT=push_hosts; rollback_changes; }
dev stg_md5 "md5 $STG/hosts.112"; [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_112" ] || { FAIL_AT=stg_md5; rollback_changes; }

MUT_NEW=1
dev mk_new    "su 0 mkdir $NEW";                           [ "$RC" = 0 ] || { FAIL_AT=mk_new; rollback_changes; }
dev new_chmod "su 0 chmod 700 $NEW";                       [ "$RC" = 0 ] || { FAIL_AT=new_chmod; rollback_changes; }
dev new_chown "su 0 chown root:root $NEW";                 [ "$RC" = 0 ] || { FAIL_AT=new_chown; rollback_changes; }
dev new_cp    "su 0 cp $STG/hosts.112 $NEW/hosts.112";     [ "$RC" = 0 ] || { FAIL_AT=new_cp; rollback_changes; }
dev new_md5   "su 0 md5 $NEW/hosts.112"; [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_112" ] || { FAIL_AT=new_md5; rollback_changes; }

remount rw || { FAIL_AT=remount_rw; rollback_changes; }
RB_OK_RC=4; RB_OK_OUT=rolled_back

MUT_HOSTS=1
dev inst_h_cp    "su 0 cp $NEW/hosts.112 $H";                  [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_cp; rollback_changes; }
dev inst_h_chown "su 0 chown root:root $H";                    [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chown; rollback_changes; }
dev inst_h_chmod "su 0 chmod 644 $H";                          [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chmod; rollback_changes; }
dev inst_h_chcon "su 0 chcon u:object_r:system_file:s0 $H";    [ "$RC" = 0 ] || { FAIL_AT=inst_hosts_chcon; rollback_changes; }

remount ro || { FAIL_AT=remount_ro; rollback_changes; }

dev v_h_md5 "md5 $H";    [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_112" ] || { FAIL_AT=verify_hosts_md5; rollback_changes; }
dev v_h_ls  "ls -lZ $H"; [ "$RC" = 0 ] && grep -Eq -- "$ATTR_RE" "$OUTF" || { FAIL_AT=verify_hosts_attrs; rollback_changes; }

cleanup_temps; [ "$CLEAN_BAD" = 0 ] || { FAIL_AT=cleanup; rollback_changes; }
health;        [ "$HEALTH_OK" = 1 ] || { FAIL_AT=post_health; rollback_changes; }
dev mounts_end "cat /proc/mounts"; SM=$(sysmode)
[ "$SM" = ro ] || { FAIL_AT=post_mounts_ro; rollback_changes; }
finish ok done "$SM" 0
