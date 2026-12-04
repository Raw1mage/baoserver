"""Offline unit tests for scripts/device/asr-pref.sh (P3.4 / D-10)."""
from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import subprocess
import unittest
import uuid

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT_PATH = os.path.join(REPO_ROOT, "scripts", "device", "asr-pref.sh")


def _scratch_root() -> str:
    xdg_cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    base = os.path.join(xdg_cache, "scratch")
    os.makedirs(base, mode=0o700, exist_ok=True)
    return base


FAKE_ADB_PY = r'''#!/usr/bin/env python3
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

STATE_FILE = os.environ["FAKE_ADB_STATE"]


def load_state():
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(st):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=2)


def extract_timeout(xml_text):
    try:
        root = ET.fromstring(xml_text)
        for el in root.findall("int"):
            if el.attrib.get("name") == "final_time_out":
                return el.attrib.get("value", "6000")
    except Exception:
        pass
    return "6000"


def respawn_asr_if_needed(st):
    if st.get("asr_pid") is None:
        st["next_pid"] = st.get("next_pid", 2000) + 1
        st["asr_pid"] = st["next_pid"]
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        val = "6000"
        if pref_path in st["files"]:
            val = extract_timeout(st["files"][pref_path]["content"])
        if not st.get("suppress_logcat_on_apply") or val != st.get("suppress_target_ms"):
            st["logcat"].append(f"I/FinalTimeOut: init final time out value:{val}")


def run_shell(st, cmd):
    # Strip trailing "; echo __rc=$?"
    core = re.sub(r";\s*echo\s+__rc=\$\?\s*$", "", cmd.strip())
    st["commands"].append(core)

    def reply(out, rc=0):
        if out and not out.endswith("\n"):
            out += "\n"
        sys.stdout.write(out)
        sys.stdout.write(f"__rc={rc}\n")
        save_state(st)
        return 0

    if core in ("su 0 id", "su -c id"):
        if st.get("non_root"):
            return reply("uid=2000(shell) gid=2000(shell)", 0)
        return reply("uid=0(root) gid=0(root)", 0)

    if core == "ps":
        respawn_asr_if_needed(st)
        lines = [
            "USER     PID   PPID  VSIZE  RSS     WCHAN    PC        NAME",
            "u0_a12    1001  100   100000 20000 ffffffff 00000000 S com.cmcm.xiaobao.speaker.taiwan",
        ]
        if st.get("asr_pid") is not None:
            lines.append(
                f"u0_a12    {st['asr_pid']}  100   100000 20000 ffffffff 00000000 S com.cmcm.xiaobao.speaker.taiwan:asr"
            )
        return reply("\n".join(lines), 0)

    if core == "logcat -d":
        respawn_asr_if_needed(st)
        return reply("\n".join(st.get("logcat", [])), 0)

    m = re.match(r"^su 0 kill (\d+)$", core)
    if m:
        pid = int(m.group(1))
        if st.get("asr_pid") == pid:
            st["killed_pids"].append(pid)
            st["asr_pid"] = None
            return reply("", 0)
        return reply(f"kill: {pid}: No such process", 1)

    m = re.match(r"^(?:su 0 )?ls -ld (\S+)$", core)
    if m:
        path = m.group(1)
        if path in st["dirs"]:
            return reply(f"drwxrwx--x u0_a12 u0_a12 {path}", 0)
        if path in st["files"]:
            meta = st["files"][path]
            return reply(f"-rw-rw---- {meta['owner']} {meta['group']} {path}", 0)
        return reply(f"{path}: No such file or directory", 1)

    m = re.match(r"^(?:su 0 )?ls -lZ (\S+)$", core)
    if m:
        path = m.group(1)
        if path in st["files"]:
            meta = st["files"][path]
            return reply(f"-rw-rw---- {meta['owner']} {meta['group']} {meta['secon']} {path}", 0)
        return reply(f"{path}: No such file or directory", 1)

    m = re.match(r"^(?:su 0 )?cat (\S+)$", core)
    if m:
        path = m.group(1)
        if path in st["files"]:
            return reply(st["files"][path]["content"], 0)
        return reply(f"{path}: No such file or directory", 1)

    m = re.match(r"^(?:su 0 )?md5 (\S+)$", core)
    if m:
        path = m.group(1)
        if path in st["files"]:
            h = hashlib.md5(st["files"][path]["content"].encode("utf-8")).hexdigest()
            return reply(f"{h}  {path}", 0)
        return reply(f"{path}: No such file or directory", 1)

    m = re.match(r"^(?:su 0 )?mkdir (?:-p )?(\S+)$", core)
    if m:
        path = m.group(1)
        parts = path.strip("/").split("/")
        cur = ""
        for p in parts:
            cur += "/" + p
            if cur not in st["dirs"]:
                st["dirs"].append(cur)
        return reply("", 0)

    m = re.match(r"^su 0 cp (\S+) (\S+)$", core)
    if m:
        src, dst = m.group(1), m.group(2)
        if src not in st["files"]:
            return reply(f"cp: {src}: No such file or directory", 1)
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        if dst == pref_path or dst == pref_path + ".tmp":
            st["write_events"].append({"dst": dst, "asr_alive": st.get("asr_pid") is not None})
        st["files"][dst] = dict(st["files"][src])
        return reply("", 0)

    m = re.match(r"^su 0 mv (\S+) (\S+)$", core)
    if m:
        src, dst = m.group(1), m.group(2)
        if src not in st["files"]:
            return reply(f"mv: {src}: No such file or directory", 1)
        st["files"][dst] = st["files"].pop(src)
        return reply("", 0)

    m = re.match(r"^su 0 chown ([^:\s]+):([^\s]+) (\S+)$", core)
    if m:
        owner, group, path = m.group(1), m.group(2), m.group(3)
        if path in st["files"]:
            st["files"][path]["owner"] = owner
            st["files"][path]["group"] = group
        return reply("", 0)

    m = re.match(r"^su 0 chmod (\d+) (\S+)$", core)
    if m:
        mode, path = m.group(1), m.group(2)
        if path in st["files"]:
            st["files"][path]["mode"] = mode
        return reply("", 0)

    m = re.match(r"^su 0 chcon (\S+) (\S+)$", core)
    if m:
        secon, path = m.group(1), m.group(2)
        if path in st["files"]:
            st["files"][path]["secon"] = secon
        return reply("", 0)

    m = re.match(r"^su 0 touch (\S+)$", core)
    if m:
        path = m.group(1)
        st["files"][path] = {"content": "", "owner": "root", "group": "root", "mode": "600", "secon": ""}
        return reply("", 0)

    m = re.match(r"^su 0 rm (\S+)$", core)
    if m:
        path = m.group(1)
        if path in st["files"]:
            del st["files"][path]
            return reply("", 0)
        return reply(f"rm: {path}: No such file or directory", 1)

    if core.startswith("if [ -e "):
        for fpath in list(st["files"].keys()):
            if fpath.startswith("/data/local/tmp/baobao-pref"):
                del st["files"][fpath]
        st["dirs"] = [d for d in st["dirs"] if d != "/data/local/tmp/baobao-pref"]
        return reply("", 0)

    return reply(f"unsupported fake command: {core}", 1)


def main():
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "-s":
        args = args[2:]
    if not args:
        sys.exit(1)
    st = load_state()
    sub = args[0]
    if sub == "get-state":
        sys.stdout.write("device\n")
        sys.exit(0)
    if sub == "push":
        src, dst = args[1], args[2]
        with open(src, "r", encoding="utf-8") as f:
            content = f.read()
        st["files"][dst] = {
            "content": content,
            "owner": "shell",
            "group": "shell",
            "mode": "644",
            "secon": "",
        }
        save_state(st)
        sys.exit(0)
    if sub == "shell":
        cmd = args[1] if len(args) > 1 else ""
        sys.exit(run_shell(st, cmd))
    sys.exit(1)


if __name__ == "__main__":
    main()
'''


class AsrPrefScriptTest(unittest.TestCase):
    def setUp(self):
        self.work_dir = os.path.join(_scratch_root(), f"asr-pref-test-{uuid.uuid4().hex[:10]}")
        os.makedirs(self.work_dir, mode=0o700, exist_ok=True)
        self.adb_path = os.path.join(self.work_dir, "fake_adb.py")
        with open(self.adb_path, "w", encoding="utf-8") as f:
            f.write(FAKE_ADB_PY)
        os.chmod(self.adb_path, 0o700)
        self.state_path = os.path.join(self.work_dir, "state.json")

    def tearDown(self):
        shutil.rmtree(self.work_dir, ignore_errors=True)

    def _init_state(self, *, non_root=False, suppress_logcat_on_apply=False, initial_ms="6000"):
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        xml_content = (
            "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n"
            "<map>\n"
            f'    <int name="final_time_out" value="{initial_ms}" />\n'
            "</map>\n"
        )
        state = {
            "non_root": non_root,
            "suppress_logcat_on_apply": suppress_logcat_on_apply,
            "suppress_target_ms": "12000",
            "asr_pid": 1234,
            "next_pid": 2000,
            "killed_pids": [],
            "write_events": [],
            "commands": [],
            "logcat": [f"I/FinalTimeOut: init final time out value:{initial_ms}"],
            "dirs": [
                "/data",
                "/data/data",
                "/data/data/com.cmcm.xiaobao.speaker.taiwan",
                "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs",
                "/data/local",
                "/data/local/tmp",
                "/data/local/baobao-failover",
                "/data/local/baobao-failover/orig",
            ],
            "files": {
                pref_path: {
                    "content": xml_content,
                    "owner": "u0_a12",
                    "group": "u0_a12",
                    "mode": "660",
                    "secon": "u:object_r:app_data_file:s0",
                }
            },
        }
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        return state

    def _read_state(self):
        with open(self.state_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _run_script(self, extra_env=None, args=None):
        out_dir = os.path.join(self.work_dir, "out-" + uuid.uuid4().hex[:6])
        sec_dir = os.path.join(self.work_dir, "sec-" + uuid.uuid4().hex[:6])
        env = os.environ.copy()
        env.update(
            {
                "ADB_BIN": self.adb_path,
                "FAKE_ADB_STATE": self.state_path,
                "OUT_DIR": out_dir,
                "SEC_DIR": sec_dir,
                "RESPAWN_TIMEOUT_S": "2",
            }
        )
        if extra_env:
            env.update(extra_env)
        cmd = ["bash", SCRIPT_PATH] + list(args or [])
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        receipt = None
        receipt_path = os.path.join(out_dir, "result.json")
        if os.path.exists(receipt_path):
            with open(receipt_path, "r", encoding="utf-8") as f:
                receipt = json.load(f)
        return proc, receipt

    def test_bash_syntax_and_executable_bit(self):
        st_mode = stat.S_IMODE(os.stat(SCRIPT_PATH).st_mode)
        self.assertTrue(st_mode & stat.S_IXUSR, "scripts/device/asr-pref.sh must be executable")
        res = subprocess.run(["bash", "-n", SCRIPT_PATH], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_happy_path_apply_6000_to_12000(self):
        self._init_state(initial_ms="6000")
        proc, receipt = self._run_script()
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(receipt["outcome"], "applied")
        self.assertEqual(receipt["previous_ms"], 6000)
        self.assertEqual(receipt["target_ms"], 12000)
        self.assertTrue(receipt["logcat_verified"])
        self.assertTrue(receipt["touched"]["backup_created"])
        self.assertTrue(receipt["touched"]["asr_killed"])
        self.assertTrue(receipt["touched"]["pref_written"])

        st = self._read_state()
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        bk_path = "/data/local/baobao-failover/orig/asr_prefer.xml"
        self.assertIn(bk_path, st["files"])
        self.assertIn('value="6000"', st["files"][bk_path]["content"])
        self.assertIn('value="12000"', st["files"][pref_path]["content"])
        # Verify :asr was killed BEFORE pref write
        self.assertEqual(st["killed_pids"], [1234])
        self.assertTrue(st["write_events"])
        self.assertFalse(st["write_events"][0]["asr_alive"])

    def test_missing_logcat_marker_triggers_trap_rollback(self):
        self._init_state(initial_ms="6000", suppress_logcat_on_apply=True)
        proc, receipt = self._run_script()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.returncode, 4, msg=proc.stdout + proc.stderr)
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["outcome"], "rolled_back")
        self.assertTrue(receipt["rolled_back"])

        st = self._read_state()
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        self.assertIn('value="6000"', st["files"][pref_path]["content"])

    def test_manual_rollback_restores_golden_backup_and_verifies_logcat(self):
        self._init_state(initial_ms="6000")
        proc1, _ = self._run_script()
        self.assertEqual(proc1.returncode, 0)

        proc2, receipt2 = self._run_script(extra_env={"ROLLBACK": "1"})
        self.assertEqual(proc2.returncode, 0, msg=proc2.stdout + proc2.stderr)
        self.assertEqual(receipt2["status"], "ok")
        self.assertEqual(receipt2["outcome"], "rolled_back")
        self.assertTrue(receipt2["logcat_verified"])
        self.assertTrue(receipt2["rolled_back"])

        st = self._read_state()
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        self.assertIn('value="6000"', st["files"][pref_path]["content"])
        self.assertEqual(st["logcat"][-1], "I/FinalTimeOut: init final time out value:6000")

    def test_dry_run_makes_zero_device_writes(self):
        self._init_state(initial_ms="6000")
        proc, receipt = self._run_script(extra_env={"DRY_RUN": "1"})
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual(receipt["outcome"], "dry_run")
        self.assertFalse(receipt["touched"]["backup_created"])
        self.assertFalse(receipt["touched"]["asr_killed"])
        self.assertFalse(receipt["touched"]["pref_written"])

        st = self._read_state()
        pref_path = "/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml"
        self.assertIn('value="6000"', st["files"][pref_path]["content"])
        self.assertEqual(st["write_events"], [])
        self.assertEqual(st["killed_pids"], [])
        self.assertNotIn("/data/local/baobao-failover/orig/asr_prefer.xml", st["files"])

    def test_preflight_non_root_aborts_cleanly(self):
        self._init_state(non_root=True, initial_ms="6000")
        proc, receipt = self._run_script()
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["outcome"], "preflight_failed")
        self.assertEqual(receipt["stopped_at"], "pre_su_id")

        st = self._read_state()
        self.assertEqual(st["write_events"], [])
        self.assertEqual(st["killed_pids"], [])

    def test_hosts_repoint_script_syntax_and_xb_asr_md5(self):
        hosts_script = os.path.join(REPO_ROOT, "scripts", "device", "hosts-repoint.sh")
        self.assertTrue(os.path.isfile(hosts_script))
        syn = subprocess.run(["bash", "-n", hosts_script], capture_output=True, text=True, check=False)
        self.assertEqual(syn.returncode, 0, syn.stderr)
        with open(hosts_script, encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("192.168.50.12\\ta1baoserver.iot-as-mqtt.cn-shanghai.aliyuncs.com", txt)
        self.assertIn("192.168.50.12\\txb.asr.ainirobot.com", txt)
        self.assertIn("MD5_112=78315a6239417bf7bd8975f3406d5b9c", txt)
        self.assertIn("MD5_112_MQTT=a6dd2a0f48049c8d06ca4da7ed8f394f", txt)
        self.assertIn("MD5_112_PREV=f5fa6214f0aa03c144866c12786da54a", txt)

    def test_hosts_repoint_transitions_from_10_and_mqtt_and_rollback(self):
        import hashlib

        hosts_script = os.path.join(REPO_ROOT, "scripts", "device", "hosts-repoint.sh")
        orig_bytes = b"127.0.0.1\t\t    localhost\n"  # 25 B (MD5_ORIG)
        self.assertEqual(hashlib.md5(orig_bytes).hexdigest(), "655229278d7cfeb89681ab8a9348abdd")
        b10 = (
            b"127.0.0.1\t\t    localhost\n"
            b"192.168.50.10\tjp-ovs.ainirobot.com\n"
            b"192.168.50.10\tjp-passport.ainirobot.com\n"
            b"192.168.50.10\tjp-xiaobaoapispeaker.ainirobot.com\n"
            b"192.168.50.10\tjp-h2asr.ainirobot.com\n"
            b"192.168.50.10\tjp-h2tts.ainirobot.com\n"
            b"192.168.50.10\tjp-api.update.ainirobot.com\n"
        )
        self.assertEqual(hashlib.md5(b10).hexdigest(), "c19ca77a208bbd11aeaadba3eca6d615")
        b112_prev = (
            b"127.0.0.1\t\t    localhost\n"
            b"192.168.50.12\tjp-ovs.ainirobot.com\n"
            b"192.168.50.12\tjp-passport.ainirobot.com\n"
            b"192.168.50.12\tjp-xiaobaoapispeaker.ainirobot.com\n"
            b"192.168.50.12\tjp-h2asr.ainirobot.com\n"
            b"192.168.50.12\tjp-h2tts.ainirobot.com\n"
            b"192.168.50.12\tjp-api.update.ainirobot.com\n"
        )
        self.assertEqual(hashlib.md5(b112_prev).hexdigest(), "f5fa6214f0aa03c144866c12786da54a")
        b112_mqtt = b112_prev + b"192.168.50.12\ta1baoserver.iot-as-mqtt.cn-shanghai.aliyuncs.com\n"
        self.assertEqual(hashlib.md5(b112_mqtt).hexdigest(), "a6dd2a0f48049c8d06ca4da7ed8f394f")
        exp_md5_112 = "78315a6239417bf7bd8975f3406d5b9c"

        fake_repoint_adb = os.path.join(self.work_dir, "repoint_adb.py")
        repoint_state = os.path.join(self.work_dir, "repoint_state.json")
        out_base = os.path.join(self.work_dir, "out")
        sec_base = os.path.join(self.work_dir, "sec")
        with open(fake_repoint_adb, "w", encoding="utf-8") as f:
            f.write(
                r'''#!/usr/bin/env python3
import base64, hashlib, json, os, sys
SF = os.environ["FAKE_REPOINT_STATE"]
def load():
    with open(SF, encoding="utf-8") as fp: return json.load(fp)
def save(st):
    with open(SF, "w", encoding="utf-8") as fp: json.dump(st, fp)
def ls_line(meta):
    return f"-rw-r--r-- {meta.get('owner','root')} {meta.get('group','root')} {meta.get('secon','u:object_r:system_file:s0')} 0 {meta.get('name','')}"
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "-s": args = args[2:]
st = load()
if args[0] == "get-state": print("device"); sys.exit(0)
if args[0] == "push":
    data = open(args[1], "rb").read()
    st["files"][args[2]] = {"b64": base64.b64encode(data).decode(), "owner": "root", "group": "root", "mode": "644", "secon": "u:object_r:system_file:s0"}
    save(st); sys.exit(0)
if args[0] == "shell":
    raw = args[1]
    if raw.endswith("; echo __rc=$?"): raw = raw[:-len("; echo __rc=$?")]
    cmd = raw[5:] if raw.startswith("su 0 ") else raw
    rc = 0
    if cmd == "su -c id": print("uid=0(root) gid=0(root)")
    elif cmd == "cat /proc/mounts": print(f"/dev/block/sys /system ext4 {st['system_mode']},relatime 0 0")
    elif cmd.startswith("mount -o remount,"): st["system_mode"] = cmd.split(",", 1)[1].split()[0]; save(st)
    elif cmd == "ps": print("\n".join(f"u0_a12 p{i} com.cmcm.xiaobao.speaker.taiwan" for i in range(4)))
    elif cmd == "ip -4 addr show wlan0": print("    inet 192.168.50.64/24 brd 192.168.50.255 scope global wlan0")
    elif cmd.startswith("cat /proc/net/tcp"):
        print("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode")
        print("   0: 00000000:2694 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1")
        print("   1: 0100007F:D43C 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 2")
        print("   2: 00000000000000000000000000000000:2382 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000 0 0 3")
        print("   3: 00000000:D431 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 4")
    elif cmd.startswith("md5 "):
        p = cmd.split(" ", 1)[1]
        if p in st["files"]: print(hashlib.md5(base64.b64decode(st["files"][p]["b64"])).hexdigest(), p)
        else: print(f"md5: {p}: No such file or directory"); rc = 1
    elif cmd.startswith("ls -lZ "):
        p = cmd.split(" ", 2)[2]
        if p in st["files"]: print(ls_line({**st["files"][p], "name": p}))
        else: print(f"{p}: No such file or directory"); rc = 1
    elif cmd == "ls -l /system/bin/chcon": print("-rwxr-xr-x root shell /system/bin/chcon")
    elif cmd.startswith("ls -ld ") or cmd.startswith("ls "):
        p = cmd.split()[-1]
        if p in st["dirs"] or p in st["files"]: print(p)
        else: print(f"{p}: No such file or directory"); rc = 1
    elif cmd.startswith("mkdir "):
        p = cmd.split(" ", 1)[1]
        if p not in st["dirs"]: st["dirs"].append(p); save(st)
    elif cmd.startswith("cp "):
        _, src, dst = cmd.split()
        st["files"][dst] = dict(st["files"][src]); save(st)
    elif cmd.startswith("chown "):
        _, og, p = cmd.split(); o, g = og.split(":")
        if p in st["files"]: st["files"][p]["owner"] = o; st["files"][p]["group"] = g; save(st)
    elif cmd.startswith("chmod "):
        _, md, p = cmd.split()
        if p in st["files"]: st["files"][p]["mode"] = md; save(st)
    elif cmd.startswith("chcon "):
        _, sc, p = cmd.split()
        if p in st["files"]: st["files"][p]["secon"] = sc; save(st)
    elif cmd.startswith("rm "):
        st["files"].pop(cmd.split(" ", 1)[1], None); save(st)
    elif cmd.startswith("rmdir "):
        p = cmd.split(" ", 1)[1]
        if p in st["dirs"]: st["dirs"].remove(p); save(st)
    elif "rm /data/local/tmp/baobao-repoint/hosts.112" in cmd:
        st["files"].pop("/data/local/tmp/baobao-repoint/hosts.112", None)
        if "/data/local/tmp/baobao-repoint" in st["dirs"]: st["dirs"].remove("/data/local/tmp/baobao-repoint")
        save(st)
    print(f"__rc={rc}")
    sys.exit(0)
sys.exit(1)
'''
            )
        os.chmod(fake_repoint_adb, 0o700)

        def _make_state(hosts_bytes, extra_files=None):
            files = {
                "/system/etc/hosts": {"b64": base64.b64encode(hosts_bytes).decode(), "owner": "root", "group": "root", "mode": "644", "secon": "u:object_r:system_file:s0"},
                "/system/etc/security/cacerts/1bbc61a8.0": {"b64": "", "md5": "c3defcb3b2809f0b0f59580dbded8eee", "owner": "root", "group": "root", "mode": "644", "secon": "u:object_r:system_file:s0"},
                "/data/local/baobao-failover/orig/hosts": {"b64": base64.b64encode(orig_bytes).decode(), "owner": "root", "group": "root", "mode": "600", "secon": "u:object_r:system_file:s0"},
            }
            # Allow CA md5 check against synthetic fixed digest by writing exact 0-byte marker or overriding in helper:
            # Simpler: set real MD5_CA bytes? Wait, CA md5 is checked via hashlib on b64 -> let's test pre_ca using exact bytes? We can't invert md5; just teach fake adb CA_PATH!
            if extra_files:
                files.update(extra_files)
            st = {"system_mode": "ro", "dirs": ["/data/local/tmp", "/data/local/baobao-failover", "/data/local/baobao-failover/orig"], "files": files}
            with open(repoint_state, "w", encoding="utf-8") as fp:
                json.dump(st, fp)

        # Teach fake adb fixed md5 override when present on CA_PATH
        with open(fake_repoint_adb, encoding="utf-8") as fp:
            adb_txt = fp.read()
        adb_txt = adb_txt.replace(
            'if p in st["files"]: print(hashlib.md5(base64.b64decode(st["files"][p]["b64"])).hexdigest(), p)',
            'if p in st["files"]: print(st["files"][p].get("md5") or hashlib.md5(base64.b64decode(st["files"][p]["b64"])).hexdigest(), p)',
        )
        with open(fake_repoint_adb, "w", encoding="utf-8") as fp:
            fp.write(adb_txt)

        def _run_repoint(extra=None):
            env = {
                **os.environ,
                "ADB": fake_repoint_adb,
                "FAKE_REPOINT_STATE": repoint_state,
                "REPOINT_OUT_BASE": out_base,
                "REPOINT_SEC_BASE": sec_base,
            }
            if extra:
                env.update(extra)
            proc = subprocess.run(["bash", hosts_script], env=env, capture_output=True, text=True, check=False)
            dirs = sorted(d for d in os.listdir(out_base) if d.startswith("hosts-repoint-"))
            with open(os.path.join(out_base, dirs[-1], "result.json"), encoding="utf-8") as fp:
                res = json.load(fp)
            with open(repoint_state, encoding="utf-8") as fp:
                st = json.load(fp)
            return proc, res, st

        # 1) .10 -> .112 (includes a1baoserver + xb.asr) -> rollback restores .10
        _make_state(b10)
        p1, r1, s1 = _run_repoint()
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertEqual(r1["outcome"], "ok")
        applied1 = base64.b64decode(s1["files"]["/system/etc/hosts"]["b64"])
        self.assertEqual(hashlib.md5(applied1).hexdigest(), exp_md5_112)
        self.assertIn(b"a1baoserver.iot-as-mqtt.cn-shanghai.aliyuncs.com", applied1)
        self.assertIn(b"xb.asr.ainirobot.com", applied1)
        self.assertEqual(hashlib.md5(base64.b64decode(s1["files"]["/data/local/baobao-failover/pre-112/hosts"]["b64"])).hexdigest(), hashlib.md5(b10).hexdigest())

        prb, rrb, srb = _run_repoint({"ROLLBACK": "1"})
        self.assertEqual(prb.returncode, 0, prb.stdout + prb.stderr)
        self.assertEqual(hashlib.md5(base64.b64decode(srb["files"]["/system/etc/hosts"]["b64"])).hexdigest(), hashlib.md5(b10).hexdigest())

        # 2) Live .112+MQTT (6734679c...) with existing pre-112/hosts (.10) & pre-mqtt/hosts -> preserves a1baoserver, adds xb.asr, keeps .10 backup intact!
        _make_state(
            b112_mqtt,
            extra_files={
                "/data/local/baobao-failover/pre-112/hosts": {"b64": base64.b64encode(b10).decode(), "owner": "root", "group": "root", "mode": "600", "secon": "u:object_r:system_file:s0"},
                "/data/local/baobao-failover/pre-mqtt/hosts": {"b64": base64.b64encode(b112_prev).decode(), "owner": "root", "group": "root", "mode": "600", "secon": "u:object_r:system_file:s0"},
            },
        )
        p2, r2, s2 = _run_repoint()
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        applied2 = base64.b64decode(s2["files"]["/system/etc/hosts"]["b64"])
        self.assertEqual(hashlib.md5(applied2).hexdigest(), exp_md5_112)
        self.assertIn(b"a1baoserver.iot-as-mqtt.cn-shanghai.aliyuncs.com", applied2)
        self.assertIn(b"xb.asr.ainirobot.com", applied2)
        self.assertEqual(hashlib.md5(base64.b64decode(s2["files"]["/data/local/baobao-failover/pre-112/hosts"]["b64"])).hexdigest(), hashlib.md5(b10).hexdigest())

        # Re-run when already at MD5_112 -> idempotent ok without error
        p2_idem, r2_idem, _ = _run_repoint()
        self.assertEqual(p2_idem.returncode, 0, p2_idem.stdout + p2_idem.stderr)
        self.assertEqual(r2_idem["stopped_at"], "already_at_112")

        # 3) Live .112+MQTT with only pre-mqtt/hosts (no pre-112/hosts) -> applies MD5_112 & ROLLBACK restores .112+MQTT cleanly
        _make_state(
            b112_mqtt,
            extra_files={
                "/data/local/baobao-failover/pre-mqtt/hosts": {"b64": base64.b64encode(b112_prev).decode(), "owner": "root", "group": "root", "mode": "600", "secon": "u:object_r:system_file:s0"},
            },
        )
        p3, r3, s3 = _run_repoint()
        self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
        self.assertEqual(hashlib.md5(base64.b64decode(s3["files"]["/system/etc/hosts"]["b64"])).hexdigest(), exp_md5_112)
        p3_rb, _, s3_rb = _run_repoint({"ROLLBACK": "1"})
        self.assertEqual(p3_rb.returncode, 0, p3_rb.stdout + p3_rb.stderr)
        self.assertEqual(hashlib.md5(base64.b64decode(s3_rb["files"]["/system/etc/hosts"]["b64"])).hexdigest(), hashlib.md5(b112_mqtt).hexdigest())


if __name__ == "__main__":
    unittest.main()
