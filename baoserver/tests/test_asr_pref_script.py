"""Offline unit tests for scripts/device/asr-pref.sh (P3.4 / D-10)."""
from __future__ import annotations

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
        self.assertIn("192.168.50.12\\txb.asr.ainirobot.com", txt)
        self.assertIn("MD5_112=980ae1b1ab4a28b0c586520266630f0d", txt)
        self.assertIn("MD5_112_PREV=f5fa6214f0aa03c144866c12786da54a", txt)


if __name__ == "__main__":
    unittest.main()
