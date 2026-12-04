"""Unit tests for T7 (A5): Zero-AI execution order, extended commands, clock 24h/12h, alarms_list stub, sherpa_local."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest

from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnStore
from baoserver.edge import h2tts, nlu, stubs
from baoserver.edge.http1 import Request
from baoserver.portal.db import PortalQuotaError
from baoserver.portal.runtime import PortalRuntime
from baoserver.providers.tts.base import BaseTtsProvider, TtsResult
from baoserver.providers.tts.sherpa_vits import normalize_for_aishell3


class _DummyCloudAgent:
    name = "dummy_cloud"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def submit(self, req, store):
        self.calls.append({"text": req.transcript.text, "history": list(req.context.history)})
        from baoserver.core.turns import TurnReply

        tid = req.turn_id
        store.create(tid)
        store.complete(tid, TurnReply(speak_text="雲端回覆", commands=[], session="end_session"))
        return tid

    def handle_business(self, bi):
        return None


class _LocalSherpaStub(BaseTtsProvider):
    name = "sherpa_vits"

    def __init__(self) -> None:
        self.texts: list[str] = []

    def probe(self):
        return True, None

    def synthesize_pcm(self, text: str, *, voice=None, speed=None, bypass_cache: bool = False):
        del voice, speed, bypass_cache
        self.texts.append(normalize_for_aishell3(text))
        return TtsResult(
            ok=True,
            pcm_s16le_16k=b"\x00\x01" * 160,
            source_format="pcm16k",
            latency_ms=1.0,
            engine="sherpa_vits_aishell3",
        )


class T7ZeroAiExecutionAndTtsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.DEVICE_ID)
        self.orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)
        self.orig_alarms = stubs.ALARMS_LIST_PROVIDER

    def tearDown(self) -> None:
        nlu.configure(
            agent=self.orig_nlu[0],
            turn_store=self.orig_nlu[1],
            conversation=self.orig_nlu[2],
            hook=self.orig_nlu[3],
            device_id=self.orig_nlu[5],
            portal=self.orig_nlu[4],
        )
        h2tts.configure(self.orig_h2tts[0], policy_resolver=self.orig_h2tts[1], portal=self.orig_h2tts[2])
        stubs.configure_stubs(alarms_provider=self.orig_alarms)

    def test_tv3_zero_ai_commands_run_before_llm_quota_and_persist_alarms(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.legacy_single_device = False
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            cloud = _DummyCloudAgent()
            try:
                bob = rt.auth.create_user("bob", "BobStrongPass!1", role="member")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=bob.user_id)
                nlu.configure(
                    agent=cloud,
                    turn_store=TurnStore(),
                    conversation=ConversationManager(),
                    device_id=devid,
                    portal=rt,
                )
                stubs.configure_stubs(alarms_provider=rt.box_controls.list_alarms_for_device)

                # Zero-AI mode (llm_slot_id="none") handles ALL local categories with zero BYOK keys
                utterances = [
                    ("音量調到5", "general_command", "set_command"),
                    ("打開藍牙", "general_command", "open_command"),
                    ("切換藍牙", "general_command", "switch_command"),
                    ("播放藍牙音樂", "general_command", "play_bluetooth"),
                    ("單曲循環", "general_command", "set_play_mode"),
                    ("現在在播什麼", "general_command", "what_are_playing"),
                    ("30分鐘後關機", "general_command", "power_off"),
                    ("我要睡覺了", "general_command", "go_to_sleep"),
                    ("設早上7點30分鬧鐘", "alarm", "set"),
                    ("倒數5分鐘", "countdown", "set"),
                    ("提醒我吃藥", "reminder", "set"),
                ]
                for txt, exp_dom, exp_int in utterances:
                    ip, meta = nlu.dispatch_turn(sid="s-zai", source="asr", text=txt, device_id=devid)
                    self.assertEqual(meta["turn_status"], "local_handled", txt)
                    self.assertEqual(ip["domain"], exp_dom, txt)
                    self.assertEqual(ip["intent"], exp_int, txt)
                self.assertEqual(len(cloud.calls), 0)

                # Verify BizSpeaker/alarm_list stub returns SQLite-persisted alarm
                req_al = Request("front", "jp-xiaobaoapispeaker.ainirobot.com", "POST", "/v1/BizSpeaker/alarm_list", {}, {"deviceid": devid}, b"", "", {})
                resp_al = stubs.speaker_api(req_al)
                al_data = json.loads(resp_al.body)["data"]
                self.assertEqual(len(al_data["alarms"]), 1)
                self.assertEqual(al_data["alarms"][0]["time_hhmm"], "07:30")

                # Clock 24h vs 12h toggle
                ip_24, meta_24 = nlu.dispatch_turn(sid="s-clk", source="asr", text="現在幾點", device_id=devid)
                self.assertEqual(meta_24["turn_status"], "local_handled")
                rt.settings.update_settings(user_id=bob.user_id, devid=devid, updates={"clock_24h": False})
                ip_12, meta_12 = nlu.dispatch_turn(sid="s-clk2", source="asr", text="現在幾點", device_id=devid)
                self.assertEqual(meta_12["turn_status"], "local_handled")
                self.assertTrue(
                    any(p in ip_12["answer"]["text"] for p in ("凌晨", "上午", "中午", "下午", "晚上"))
                )

                # Freeform utterance still hits QUOTA_BYOK_REQUIRED cleanly without cloud leak
                ip_llm, meta_llm = nlu.dispatch_turn(sid="s-free", source="asr", text="幫我寫一首詩", device_id=devid)
                self.assertEqual(meta_llm["turn_status"], "quota_denied")
                self.assertEqual(meta_llm["error_code"], "QUOTA_BYOK_REQUIRED")
                self.assertEqual(len(cloud.calls), 0)

                # Disabling bluetooth Zero-AI toggle blocks deterministic rule when no LLM key
                rt.settings.update_settings(
                    user_id=bob.user_id,
                    devid=devid,
                    updates={"zero_ai_controls": {"bluetooth": False}},
                )
                _, meta_bt_off = nlu.dispatch_turn(sid="s-btoff", source="asr", text="打開藍牙", device_id=devid)
                self.assertEqual(meta_bt_off["turn_status"], "quota_denied")
            finally:
                rt.close()

    def test_tv7_sherpa_local_default_trad_to_simp_and_unbound_safe_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.legacy_single_device = False
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            sherpa = _LocalSherpaStub()
            h2tts.configure(sherpa, policy_resolver=rt.resolve_tts_overrides, portal=rt)
            try:
                alice = rt.auth.create_user("alice", "AliceStrongPass!1", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=alice.user_id)

                # Newly bound box uses sherpa_local without any BYOK keys
                req_ok = Request(
                    "tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {},
                    {"sn": "sn-1", "deviceid": devid, "idx": "1", "tex": "切換藍牙設定鬧鐘", "cod": "2", "aue": "2"},
                    b"", "application/x-www-form-urlencoded", {},
                )
                r1 = h2tts.text2audio(req_ok)
                self.assertEqual(r1.status, 200)
                self.assertIn("multipart/form-data", r1.ctype)
                self.assertEqual(sherpa.texts[-1], "切换蓝牙设定闹钟")

                # Unbound box hits PortalQuotaError -> falls back safely to sherpa_local instead of 502 silence!
                req_unb = Request(
                    "tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {},
                    {"sn": "sn-2", "deviceid": "unbound-999", "idx": "1", "tex": "請先綁定帳號", "cod": "2", "aue": "2"},
                    b"", "application/x-www-form-urlencoded", {},
                )
                r2 = h2tts.text2audio(req_unb)
                self.assertEqual(r2.status, 200)
                self.assertIn("multipart/form-data", r2.ctype)
                self.assertEqual(sherpa.texts[-1], "请先绑定账号")
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
