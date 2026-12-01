#!/usr/bin/env bash
# asr-pref.sh — baoserver P3.4 (G-DEV D-10): set final_time_out in speaker asr_prefer.xml.
#
# Fail-closed device script matching design §4.4 and hosts-repoint.sh conventions.
# Target pref: /data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml
# Target proc: com.cmcm.xiaobao.speaker.taiwan:asr
# Golden backup: /data/local/baobao-failover/orig/asr_prefer.xml (or .absent marker)
#
# Env / flags:
#   TARGET_MS=12000 | --target-ms <int>   Target final_time_out in ms (6000..20000)
#   DRY_RUN=1                             Read-only preflight + plan; zero device writes
#   ROLLBACK=1                            Restore from golden backup, restart :asr, verify logcat
#   ADB / ADB_BIN                         Override adb binary path (for offline tests)
#   SERIAL                                Target adb serial (default 192.168.50.64:9876)
#   OUT_DIR                               Override receipt output directory
#   SEC_DIR                               Override secret/raw capture output directory
#   RESPAWN_TIMEOUT_S                     Wait timeout for :asr respawn & logcat (default 30)
#   FORCE_BACKUP=1                        Allow overwriting existing golden backup (default 0)

set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ADB_EXEC="${ADB_BIN:-${ADB:-/mnt/d/Users/user/Projects/adb/adb.exe}}"
SERIAL="${SERIAL:-192.168.50.64:9876}"

PKG="com.cmcm.xiaobao.speaker.taiwan"
ASR_PROC="${PKG}:asr"
PREF_DIR="/data/data/${PKG}/shared_prefs"
PREF_PATH="${PREF_DIR}/asr_prefer.xml"
FO_DIR="/data/local/baobao-failover"
ORIG_DIR="${FO_DIR}/orig"
BACKUP_XML="${ORIG_DIR}/asr_prefer.xml"
BACKUP_ABSENT="${ORIG_DIR}/asr_prefer.absent"
STG_DIR="/data/local/tmp/baobao-pref"
STG_XML="${STG_DIR}/asr_prefer.xml"

TARGET_MS="${TARGET_MS:-12000}"
DRY_RUN="${DRY_RUN:-0}"
ROLLBACK="${ROLLBACK:-0}"
FORCE_BACKUP="${FORCE_BACKUP:-0}"
RESPAWN_TIMEOUT_S="${RESPAWN_TIMEOUT_S:-30}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --target-ms)
      [ "$#" -ge 2 ] || { echo "missing value for --target-ms" >&2; exit 1; }
      TARGET_MS="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --rollback)
      ROLLBACK=1
      shift
      ;;
    --out-dir)
      [ "$#" -ge 2 ] || { echo "missing value for --out-dir" >&2; exit 1; }
      OUT_DIR="$2"
      shift 2
      ;;
    *)
      echo "unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${OUT_DIR:-$REPO/work/device/asr-pref-$TS}"
SEC_DIR="${SEC_DIR:-$REPO/work/recon/secret/device/asr-pref-$TS}"
mkdir -p "$OUT_DIR"
mkdir -p -m 700 "$(dirname "$SEC_DIR")" "$SEC_DIR"
LOG_TSV="$OUT_DIR/device-commands.tsv"
printf 'n\tremote_rc\thost_rc\tcmd\n' >"$LOG_TSV"

HOST_ORIG_XML="$SEC_DIR/orig-asr_prefer.xml"
HOST_NEW_XML="$SEC_DIR/new-asr_prefer.xml"

n=0
RC=""
HRC=1
OUTF=""
ASR_PID_BEFORE=""
ASR_PID_AFTER=""
PREV_MS=""
ORIG_OWNER="u0_a12"
ORIG_GROUP="u0_a12"
ORIG_MODE="660"
ORIG_SECON=""
PREF_EXISTS=0
MD5_ORIG=""
MD5_NEW=""
BACKUP_CREATED=0
MUT_STG=0
MUT_KILLED=0
MUT_PREF=0
ROLLED_BACK=0
LOGCAT_VERIFIED=0
ARMED=0
DONE=0
IN_RB=0
FAIL_AT=""
MODE="apply"
[ "$DRY_RUN" = "1" ] && MODE="dry_run"
[ "$ROLLBACK" = "1" ] && MODE="rollback"
validate_target_ms() {
  case "$TARGET_MS" in
    ''|*[!0-9]*)
      echo "invalid TARGET_MS (must be integer): $TARGET_MS" >&2
      exit 1
      ;;
  esac
  if [ "$TARGET_MS" -lt 6000 ] || [ "$TARGET_MS" -gt 20000 ]; then
    echo "TARGET_MS out of safe range 6000..20000: $TARGET_MS" >&2
    exit 1
  fi
}

dev() {
  local label="$1"
  local cmd="$2"
  n=$((n + 1))
  OUTF="$SEC_DIR/$(printf '%02d' "$n")-${label}.txt"
  set +e
  timeout 30 "$ADB_EXEC" -s "$SERIAL" shell "$cmd; echo __rc=\$?" 2>&1 | tr -d '\r' >"$OUTF"
  HRC=${PIPESTATUS[0]}
  set -e
  chmod 600 "$OUTF"
  RC="$(grep -o '__rc=[0-9]*' "$OUTF" | tail -1 | cut -d= -f2 || true)"
  [ -n "$RC" ] || RC=x
  printf '%d\t%s\t%d\t%s\n' "$n" "$RC" "$HRC" "$cmd" >>"$LOG_TSV"
}

push_file() {
  local src="$1"
  local dst="$2"
  case "$ADB_EXEC" in *.exe) src="$(wslpath -w "$src")" ;; esac
  set +e
  timeout 30 "$ADB_EXEC" -s "$SERIAL" push "$src" "$dst" >>"$SEC_DIR/push.log" 2>&1
  local r=$?
  set -e
  printf -- '-\t-\t%d\tadb push %s %s\n' "$r" "$(basename "$1")" "$dst" >>"$LOG_TSV"
  return "$r"
}

note() {
  printf -- '-\t-\t-\t# %s\n' "$*" >>"$LOG_TSV"
  echo "$*"
}

md5of() {
  grep -o '^[0-9a-f]\{32\}' "$OUTF" | head -1 || true
}

absent() {
  [ "$HRC" = 0 ] && [ "$RC" != 0 ] && [ "$RC" != x ] && grep -q 'No such file or directory' "$OUTF" && ! grep -q 'exec failed' "$OUTF"
}

write_result() {
  local status="$1"
  local outcome="$2"
  local stopped_at="$3"
  python3 - "$OUT_DIR/result.json" "$status" "$outcome" "$MODE" "$stopped_at" \
    "$TARGET_MS" "$PREV_MS" "$PREF_PATH" "$BACKUP_XML" "$ASR_PID_BEFORE" "$ASR_PID_AFTER" \
    "$MD5_ORIG" "$MD5_NEW" "$BACKUP_CREATED" "$MUT_STG" "$MUT_KILLED" "$MUT_PREF" \
    "$LOGCAT_VERIFIED" "$ROLLED_BACK" <<'PY'
import json, sys
(
    out_path, status, outcome, mode, stopped_at,
    target_ms, prev_ms, pref_path, backup_path, pid_before, pid_after,
    md5_orig, md5_new, backup_created, mut_stg, mut_killed, mut_pref,
    logcat_ok, rolled_back,
) = sys.argv[1:]
doc = {
    "status": status,
    "outcome": outcome,
    "mode": mode,
    "stopped_at": stopped_at,
    "target_ms": int(target_ms),
    "previous_ms": int(prev_ms) if prev_ms.isdigit() else None,
    "pref_path": pref_path,
    "backup_path": backup_path,
    "asr_pid_before": pid_before or None,
    "asr_pid_after": pid_after or None,
    "md5_orig": md5_orig or None,
    "md5_new": md5_new or None,
    "logcat_verified": logcat_ok == "1",
    "rolled_back": rolled_back == "1",
    "touched": {
        "backup_created": backup_created == "1",
        "staging": mut_stg == "1",
        "asr_killed": mut_killed == "1",
        "pref_written": mut_pref == "1",
    },
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=2, ensure_ascii=False)
    f.write("\n")
PY
}

finish() {
  local status="$1"
  local outcome="$2"
  local stopped_at="$3"
  local exit_rc="$4"
  DONE=1
  ARMED=0
  write_result "$status" "$outcome" "$stopped_at"
  echo "status=$status outcome=$outcome at=$stopped_at"
  exit "$exit_rc"
}

find_asr_pid() {
  dev "$1" "ps"
  [ "$HRC" = 0 ] && [ "$RC" = 0 ] || return 1
  awk -v proc="$ASR_PROC" '$NF == proc { print $2; exit }' "$OUTF"
}

parse_pref_attrs() {
  # Extract owner, group, and optional SELinux context from ls -l / ls -lZ output
  local line
  line="$(grep -E "asr_prefer\.xml" "$OUTF" | head -1 || true)"
  [ -n "$line" ] || return 1
  local parsed
  parsed="$(python3 - "$line" <<'PY'
import re, sys
line = sys.argv[1].strip()
parts = line.split()
# Android ls -lZ: -rw-rw---- u0_a12 u0_a12 u:object_r:app_data_file:s0 ...
owner = parts[1] if len(parts) > 2 else "u0_a12"
group = parts[2] if len(parts) > 3 else owner
secon = ""
for tok in parts[3:]:
    if tok.startswith("u:object_r:"):
        secon = tok
        break
mode_str = parts[0]
mode = "660"
if len(mode_str) >= 10:
    def bits(s):
        return (4 if s[0] == "r" else 0) + (2 if s[1] == "w" else 0) + (1 if s[2] in ("x", "s", "t") else 0)
    mode = f"{bits(mode_str[1:4])}{bits(mode_str[4:7])}{bits(mode_str[7:10])}"
print(f"{owner} {group} {mode} {secon}")
PY
)"
  read -r ORIG_OWNER ORIG_GROUP ORIG_MODE ORIG_SECON <<<"$parsed"
}

strip_rc_footer_to_file() {
  local src="$1"
  local dst="$2"
  python3 - "$src" "$dst" <<'PY'
import sys
with open(sys.argv[1], "rb") as f:
    raw = f.read()
lines = raw.splitlines(keepends=True)
if lines and lines[-1].strip().startswith(b"__rc="):
    lines = lines[:-1]
with open(sys.argv[2], "wb") as f:
    f.writelines(lines)
PY
}

build_updated_xml() {
  python3 - "$PREF_EXISTS" "$HOST_ORIG_XML" "$HOST_NEW_XML" "$TARGET_MS" <<'PY'
import hashlib, sys, xml.etree.ElementTree as ET

exists, orig_path, new_path, target_ms = sys.argv[1:]
if exists == "1":
    tree = ET.parse(orig_path)
    root = tree.getroot()
    if root.tag != "map":
        raise SystemExit(f"unexpected root tag: {root.tag}")
else:
    root = ET.Element("map")
    tree = ET.ElementTree(root)

found = None
for elem in root.findall("int"):
    if elem.attrib.get("name") == "final_time_out":
        found = elem
        break
if found is not None:
    found.set("value", str(target_ms))
else:
    el = ET.SubElement(root, "int", {"name": "final_time_out", "value": str(target_ms)})
    el.tail = "\n"

ET.indent(tree, space="    ")
xml_bytes = b"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n" + ET.tostring(root, encoding="utf-8") + b"\n"
with open(new_path, "wb") as f:
    f.write(xml_bytes)
print(hashlib.md5(xml_bytes).hexdigest())
PY
}

read_final_timeout_from_xml() {
  python3 - "$1" <<'PY'
import sys, xml.etree.ElementTree as ET
tree = ET.parse(sys.argv[1])
root = tree.getroot()
if root.tag != "map":
    raise SystemExit(f"unexpected root tag: {root.tag}")
for elem in root.findall("int"):
    if elem.attrib.get("name") == "final_time_out":
        val = elem.attrib.get("value", "")
        if not val.isdigit():
            raise SystemExit(f"non-integer final_time_out: {val!r}")
        print(val)
        raise SystemExit(0)
print("6000")
PY
}
cleanup_staging() {
  if [ "$MUT_STG" = "1" ]; then
    dev cln_stg_rm "if [ -e $STG_XML ]; then rm $STG_XML; fi; if [ -d $STG_DIR ]; then rmdir $STG_DIR; fi"
    MUT_STG=0
  fi
}

wait_for_asr_and_logcat() {
  local want_ms="$1"
  local deadline_epoch=$(( $(date +%s) + RESPAWN_TIMEOUT_S ))
  local new_pid=""
  local last_marker=""
  while true; do
    new_pid="$(find_asr_pid poll_ps || true)"
    if [ -n "$new_pid" ] && [ "$new_pid" != "$ASR_PID_BEFORE" ]; then
      ASR_PID_AFTER="$new_pid"
    elif [ -n "$new_pid" ] && [ -z "$ASR_PID_BEFORE" ]; then
      ASR_PID_AFTER="$new_pid"
    fi
    dev poll_logcat "logcat -d"
    if [ "$HRC" = "0" ] && [ "$RC" = "0" ]; then
      last_marker="$(grep -oE 'init final time out value:[0-9]+' "$OUTF" | tail -1 || true)"
      if [ -n "$ASR_PID_AFTER" ] && [ "$last_marker" = "init final time out value:${want_ms}" ]; then
        LOGCAT_VERIFIED=1
        note "verified respawn pid=$ASR_PID_AFTER marker='$last_marker'"
        return 0
      fi
    fi
    if [ "$(date +%s)" -ge "$deadline_epoch" ]; then
      note "timeout waiting for :asr respawn + logcat marker 'init final time out value:${want_ms}' (pid='$ASR_PID_AFTER' last_marker='$last_marker')"
      return 1
    fi
    sleep 0.2
  done
}

rollback_restore() {
  [ "$IN_RB" = "1" ] && return 0
  IN_RB=1
  trap '' INT TERM HUP ERR
  note "ROLLBACK starting (fail_at=${FAIL_AT:-unknown} mut_pref=$MUT_PREF)"

  local rb_ok=1
  local cur_pid=""
  cur_pid="$(find_asr_pid rb_ps || true)"
  if [ -n "$cur_pid" ]; then
    dev rb_kill "su 0 kill $cur_pid"
    [ "$RC" = "0" ] || rb_ok=0
    ASR_PID_BEFORE="$cur_pid"
  fi

  dev rb_bk_ls "su 0 ls -ld $BACKUP_XML"
  if [ "$RC" = "0" ]; then
    dev rb_bk_cat "su 0 cat $BACKUP_XML"
    local orig_xml_tmp="$SEC_DIR/rb-orig.xml"
    strip_rc_footer_to_file "$OUTF" "$orig_xml_tmp"
    local orig_val
    orig_val="$(read_final_timeout_from_xml "$orig_xml_tmp" || echo 6000)"
    local tmp_pref="${PREF_PATH}.tmp"
    dev rb_cp "su 0 cp $BACKUP_XML $tmp_pref"; [ "$RC" = "0" ] || rb_ok=0
    dev rb_chown "su 0 chown ${ORIG_OWNER}:${ORIG_GROUP} $tmp_pref"; [ "$RC" = "0" ] || rb_ok=0
    dev rb_chmod "su 0 chmod ${ORIG_MODE} $tmp_pref"; [ "$RC" = "0" ] || rb_ok=0
    if [ -n "$ORIG_SECON" ]; then
      dev rb_chcon "su 0 chcon ${ORIG_SECON} $tmp_pref"; [ "$RC" = "0" ] || rb_ok=0
    fi
    dev rb_mv "su 0 mv $tmp_pref $PREF_PATH"; [ "$RC" = "0" ] || rb_ok=0
    if ! wait_for_asr_and_logcat "$orig_val"; then
      rb_ok=0
    fi
  else
    dev rb_abs_ls "su 0 ls -ld $BACKUP_ABSENT"
    if [ "$RC" = "0" ]; then
      dev rb_rm_pref "su 0 rm $PREF_PATH"; [ "$RC" = "0" ] || rb_ok=0
      if ! wait_for_asr_and_logcat "6000"; then
        rb_ok=0
      fi
    else
      note "rollback error: neither $BACKUP_XML nor $BACKUP_ABSENT exists"
      rb_ok=0
    fi
  fi

  cleanup_staging
  if [ "$rb_ok" = "1" ]; then
    ROLLED_BACK=1
    return 0
  fi
  return 1
}

on_exit() {
  local rc=$?
  [ "$DONE" = "1" ] && return 0
  if [ "$ARMED" = "1" ]; then
    [ -n "$FAIL_AT" ] || FAIL_AT="trap_rc_${rc}"
    if rollback_restore; then
      finish "failed" "rolled_back" "$FAIL_AT" 4
    else
      finish "failed" "rollback_incomplete" "$FAIL_AT" 5
    fi
  else
    cleanup_staging
    finish "failed" "aborted" "${FAIL_AT:-exit_${rc}}" "${rc:-1}"
  fi
}

preflight() {
  local st=""
  set +e
  st="$(timeout 15 "$ADB_EXEC" -s "$SERIAL" get-state 2>&1 | tr -d '\r')"
  local st_rc=$?
  set -e
  note "adb get-state -> $st (rc=$st_rc)"
  [ "$st_rc" = 0 ] && [ "$st" = "device" ] || finish "failed" "unreachable" "connect" 2

  dev pre_su_id "su 0 id"
  if [ "$HRC" != 0 ] || [ "$RC" != 0 ] || ! grep -q 'uid=0(' "$OUTF"; then
    finish "failed" "preflight_failed" "pre_su_id" 1
  fi

  dev pre_pref_dir "su 0 ls -ld $PREF_DIR"
  if [ "$HRC" != 0 ] || [ "$RC" != 0 ]; then
    finish "failed" "preflight_failed" "pre_pref_dir" 1
  fi

  dev pre_pref_ls "su 0 ls -lZ $PREF_PATH"
  if [ "$HRC" = 0 ] && [ "$RC" = 0 ]; then
    PREF_EXISTS=1
    parse_pref_attrs || true
    dev pre_pref_cat "su 0 cat $PREF_PATH"
    [ "$HRC" = 0 ] && [ "$RC" = 0 ] || finish "failed" "preflight_failed" "pre_pref_cat" 1
    strip_rc_footer_to_file "$OUTF" "$HOST_ORIG_XML"
    MD5_ORIG="$(md5sum "$HOST_ORIG_XML" | cut -d' ' -f1)"
    PREV_MS="$(read_final_timeout_from_xml "$HOST_ORIG_XML" || true)"
    [ -n "$PREV_MS" ] || finish "failed" "preflight_failed" "pre_pref_parse" 1
    dev pre_pref_md5 "su 0 md5 $PREF_PATH"
    if [ "$RC" = 0 ]; then
      local dev_md5
      dev_md5="$(md5of)"
      if [ -n "$dev_md5" ] && [ "$dev_md5" != "$MD5_ORIG" ]; then
        finish "failed" "preflight_failed" "pre_pref_md5_mismatch" 1
      fi
    fi
  elif absent; then
    PREF_EXISTS=0
    PREV_MS="6000"
  else
    finish "failed" "preflight_failed" "pre_pref_ls" 1
  fi

  dev pre_fo_ls "su 0 ls -ld $FO_DIR"
  if [ "$RC" != 0 ] && ! absent; then
    finish "failed" "preflight_failed" "pre_fo_ls" 1
  fi

  ASR_PID_BEFORE="$(find_asr_pid pre_ps || true)"
  note "preflight ok: pref_exists=$PREF_EXISTS prev_ms=$PREV_MS owner=${ORIG_OWNER}:${ORIG_GROUP} mode=$ORIG_MODE pid=${ASR_PID_BEFORE:-none}"
}

ensure_golden_backup() {
  dev bk_ls "su 0 ls -ld $BACKUP_XML"
  local has_xml=0
  [ "$RC" = 0 ] && has_xml=1
  dev bk_abs_ls "su 0 ls -ld $BACKUP_ABSENT"
  local has_abs=0
  [ "$RC" = 0 ] && has_abs=1

  if [ "$has_xml" = "1" ] || [ "$has_abs" = "1" ]; then
    if [ "$FORCE_BACKUP" != "1" ]; then
      note "golden backup already exists; preserving untouched"
      return 0
    fi
  fi

  dev bk_orig_ls "su 0 ls -ld $ORIG_DIR"
  if [ "$RC" != 0 ]; then
    dev bk_fo_ls "su 0 ls -ld $FO_DIR"
    if [ "$RC" != 0 ]; then
      dev bk_mk_fo "su 0 mkdir $FO_DIR"; [ "$RC" = 0 ] || { FAIL_AT="mk_fo"; return 1; }
      dev bk_chm_fo "su 0 chmod 700 $FO_DIR"; [ "$RC" = 0 ] || { FAIL_AT="chm_fo"; return 1; }
      dev bk_cho_fo "su 0 chown root:root $FO_DIR"; [ "$RC" = 0 ] || { FAIL_AT="cho_fo"; return 1; }
    fi
    dev bk_mk_orig "su 0 mkdir $ORIG_DIR"; [ "$RC" = 0 ] || { FAIL_AT="mk_orig"; return 1; }
    dev bk_chm_orig "su 0 chmod 700 $ORIG_DIR"; [ "$RC" = 0 ] || { FAIL_AT="chm_orig"; return 1; }
    dev bk_cho_orig "su 0 chown root:root $ORIG_DIR"; [ "$RC" = 0 ] || { FAIL_AT="cho_orig"; return 1; }
  fi

  if [ "$PREF_EXISTS" = "1" ]; then
    dev bk_cp "su 0 cp $PREF_PATH $BACKUP_XML"; [ "$RC" = 0 ] || { FAIL_AT="bk_cp"; return 1; }
    dev bk_cho "su 0 chown root:root $BACKUP_XML"; [ "$RC" = 0 ] || { FAIL_AT="bk_chown"; return 1; }
    dev bk_chm "su 0 chmod 600 $BACKUP_XML"; [ "$RC" = 0 ] || { FAIL_AT="bk_chmod"; return 1; }
    dev bk_md5 "su 0 md5 $BACKUP_XML"
    [ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_ORIG" ] || { FAIL_AT="bk_md5_verify"; return 1; }
  else
    dev bk_abs_mk "su 0 touch $BACKUP_ABSENT"; [ "$RC" = 0 ] || { FAIL_AT="bk_absent_touch"; return 1; }
    dev bk_abs_chm "su 0 chmod 600 $BACKUP_ABSENT"; [ "$RC" = 0 ] || { FAIL_AT="bk_absent_chmod"; return 1; }
  fi
  BACKUP_CREATED=1
  note "golden backup created"
}

run_manual_rollback() {
  local st=""
  set +e
  st="$(timeout 15 "$ADB_EXEC" -s "$SERIAL" get-state 2>&1 | tr -d '\r')"
  local st_rc=$?
  set -e
  [ "$st_rc" = 0 ] && [ "$st" = "device" ] || finish "failed" "unreachable" "connect" 2

  dev rb_su_id "su 0 id"
  if [ "$HRC" != 0 ] || [ "$RC" != 0 ] || ! grep -q 'uid=0(' "$OUTF"; then
    finish "failed" "preflight_failed" "rb_su_id" 1
  fi

  dev rb_pref_ls "su 0 ls -lZ $PREF_PATH"
  if [ "$HRC" = 0 ] && [ "$RC" = 0 ]; then
    parse_pref_attrs || true
  fi

  dev rb_check_bk "su 0 ls -ld $BACKUP_XML"
  local has_xml=0
  [ "$RC" = 0 ] && has_xml=1
  dev rb_check_abs "su 0 ls -ld $BACKUP_ABSENT"
  local has_abs=0
  [ "$RC" = 0 ] && has_abs=1
  if [ "$has_xml" = "0" ] && [ "$has_abs" = "0" ]; then
    finish "failed" "no_golden_backup" "rb_backup_missing" 1
  fi

  FAIL_AT="manual_rollback"
  if rollback_restore; then
    finish "ok" "rolled_back" "done" 0
  else
    finish "failed" "rollback_incomplete" "manual_rollback" 5
  fi
}

if [ "$ROLLBACK" = "1" ]; then
  run_manual_rollback
fi

validate_target_ms
preflight
MD5_NEW="$(build_updated_xml)"
note "built target XML final_time_out=$TARGET_MS md5=$MD5_NEW"

if [ "$DRY_RUN" = "1" ]; then
  note "DRY_RUN=1: skipping backup, process kill, and device pref write"
  finish "ok" "dry_run" "done" 0
fi

ensure_golden_backup || finish "failed" "backup_failed" "${FAIL_AT:-backup}" 1

trap on_exit EXIT
trap 'FAIL_AT=signal; exit 130' INT TERM HUP
trap 'FAIL_AT="err_line_${LINENO}"' ERR

dev stg_mkdir "mkdir -p $STG_DIR"; [ "$RC" = 0 ] || { FAIL_AT="stg_mkdir"; exit 1; }
MUT_STG=1
push_file "$HOST_NEW_XML" "$STG_XML" || { FAIL_AT="stg_push"; exit 1; }
dev stg_md5 "md5 $STG_XML"
[ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_NEW" ] || { FAIL_AT="stg_md5"; exit 1; }

ARMED=1

if [ -n "$ASR_PID_BEFORE" ]; then
  dev kill_asr "su 0 kill $ASR_PID_BEFORE"
  [ "$RC" = 0 ] || { FAIL_AT="kill_asr"; exit 1; }
  MUT_KILLED=1
fi

TMP_PREF="${PREF_PATH}.tmp"
dev wr_cp "su 0 cp $STG_XML $TMP_PREF"; [ "$RC" = 0 ] || { FAIL_AT="write_cp"; exit 1; }
MUT_PREF=1
dev wr_chown "su 0 chown ${ORIG_OWNER}:${ORIG_GROUP} $TMP_PREF"; [ "$RC" = 0 ] || { FAIL_AT="write_chown"; exit 1; }
dev wr_chmod "su 0 chmod ${ORIG_MODE} $TMP_PREF"; [ "$RC" = 0 ] || { FAIL_AT="write_chmod"; exit 1; }
if [ -n "$ORIG_SECON" ]; then
  dev wr_chcon "su 0 chcon ${ORIG_SECON} $TMP_PREF"; [ "$RC" = 0 ] || { FAIL_AT="write_chcon"; exit 1; }
fi
dev wr_mv "su 0 mv $TMP_PREF $PREF_PATH"; [ "$RC" = 0 ] || { FAIL_AT="write_mv"; exit 1; }

dev wr_md5 "su 0 md5 $PREF_PATH"
[ "$RC" = 0 ] && [ "$(md5of)" = "$MD5_NEW" ] || { FAIL_AT="verify_pref_md5"; exit 1; }

if ! wait_for_asr_and_logcat "$TARGET_MS"; then
  FAIL_AT="verify_logcat"
  exit 1
fi

cleanup_staging
finish "ok" "applied" "done" 0

