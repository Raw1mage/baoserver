"""Unit & flow tests for direct voice ack, bounded nag_retry, TTS cache, and listen headroom."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
import os
import secrets
import shutil
import struct
import time
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from baoserver.agent.base import AgentError, BaseAgent
from baoserver.codec.kratos_opus import decode_kratos_opus, parse_kratos_frames
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore
from baoserver.edge import h2asr, h2tts, http1, nlu
from baoserver.edge.http1 import JsonlLog, Request
from baoserver.edge.zero_ai_dispatch import is_alarm_ack_utterance, is_explicit_stop_reminder_utterance
from baoserver.portal.alarm_scheduler import AlarmNagScheduler, build_nag_prompt_text
from baoserver.portal.runtime import PortalRuntime
from baoserver.providers.tts.base import BaseTtsProvider, TtsResult


def _scratch_dir(tag: str) -> str:
    base = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "scratch", "baoserver-tests")
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = os.path.join(base, f"{tag}-{secrets.token_hex(4)}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _make_cfg(td: str) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.legacy_single_device = False
    return cfg


def _pcm_24k_payload(freq: float = 440.0) -> bytes:
    import base64

    samples = [int(round(9000 * math.sin(2.0 * math.pi * freq * i / 24000))) for i in range(4800)]
    raw_pcm = struct.pack(f"<{len(samples)}h", *samples)
    b64 = base64.b64encode(raw_pcm).decode("ascii")
    return json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"inlineData": {"mimeType": "audio/L16;rate=24000;channels=1", "data": b64}}
                        ]
                    }
                }
            ]
        }
    ).encode("utf-8")


def _gen_ed25519_pem() -> str:
    priv = ed25519.Ed25519PrivateKey.generate()
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


class _MockBroker:
    def __init__(self, *, online: bool = True) -> None:
        self.online = online
        self.published: list[tuple[str, str, str, dict]] = []

    def is_listening(self) -> bool:
        return True

    def broker_port(self) -> int:
        return 1883

    def is_device_online(self, devid: str) -> bool:
        del devid
        return self.online

    def is_device_subscribed(self, devid: str) -> bool:
        del devid
        return self.online

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        self.published.append((devid, domain, intent, data))
        return {"message_id": f"m-{len(self.published)}", "qos": 1}


class _ScriptedStt:
    def __init__(self, text: str | None, *, recognized: bool = True) -> None:
        self.text = text
        self.recognized = recognized

    def recognize_with_meta(self, chunks, hdr):
        del chunks, hdr
        return self.text, {"recognized": self.recognized, "asr_engine": "sensevoice", "asr_ms": 6.0}


class _RecordingAgent(BaseAgent):
    name = "recording"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def handle(self, request: TurnRequest) -> TurnReply:
        self.seen.append(request.transcript.text)
        return TurnReply(speak_text=f"收到：{request.transcript.text}", commands=[], session="end_session")


def _asr_pkt(sid: str, devid: str, *, ptc: str = "309", audio: bytes | None = None):
    payload = audio if audio is not None else (b"\x01" * 3788)
    return [
        {
            "header": {"sid": sid, "idx": -1, "protocol": ptc, "deviceid": devid},
            "header_err": None,
            "audio_len": len(payload),
            "audio": payload,
        }
    ]


class ZeroAiAlarmAckMatcherTest(unittest.TestCase):
    def test_expanded_tw_and_cn_phrases_and_normalizations(self) -> None:
        positive_phrases = [
            "嗯", "嗯嗯", "喔", "哦", "好", "好的", "好了", "好啦", "好喔", "好哦", "好啊", "好呀",
            "可以", "行", "知道", "知道啦", "我知道", "我知道啦", "知道了", "我知道了",
            "收到", "收到了", "明白", "明白了", "了解", "馬上去", "馬上", "马上去", "马上",
            "關掉", "关掉", "關閉", "关闭", "關閉提醒", "关闭提醒", "關掉提醒", "关掉提醒",
            "取消提醒", "取消鬧鐘", "取消闹钟", "關鬧鐘", "关闹钟", "關閉鬧鐘", "关闭闹钟",
            "別叫了", "别叫了", "不要叫了", "不要再叫了", "不用再提醒了", "不要再提醒了",
            "欸", "嗯，知道了！", "好，馬上去。", "請關掉鬧鐘", "幫我關閉提醒！", "OK",
            "知道了關閉提醒", "知道了，关闭提醒。", "知道了，可以關閉提醒了。",
            "好的，可以關掉提醒了", "好，把提醒關掉", "不用再提醒了，謝謝", "知道了謝謝",
        ]
        for phrase in positive_phrases:
            self.assertTrue(is_alarm_ack_utterance(phrase), f"expected ack match for {phrase!r}")

        negative_phrases = [
            "", "   ", "。。。", "今天天氣如何", "嗯今天有什麼行程", "幫我設八點的鬧鐘", "好喔請問現在幾點",
            "知道了，幫我查天氣", "知道了，明天幾點開會", "幫我設定提醒", "可以關閉提醒嗎", "為什麼不能關閉提醒",
        ]
        for phrase in negative_phrases:
            self.assertFalse(is_alarm_ack_utterance(phrase), f"unexpected ack match for {phrase!r}")

        for stop_phrase in (
            "關閉提醒", "關掉提醒", "停止提醒", "知道了，可以關閉提醒了。",
            "知道了，关闭提醒。", "好的，可以關掉提醒了", "好，把提醒關掉", "不用再提醒了，謝謝",
        ):
            self.assertTrue(is_explicit_stop_reminder_utterance(stop_phrase), f"expected explicit stop match for {stop_phrase!r}")
        for non_stop in ("嗯", "好", "知道了", "知道了謝謝", "幫我設定提醒", "知道了，幫我查天氣", "可以關閉提醒嗎"):
            self.assertFalse(is_explicit_stop_reminder_utterance(non_stop), f"unexpected explicit stop match for {non_stop!r}")


class NagAlarmDirectAckAndRetryFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.DEVICE_ID)
        self.orig_log = http1.LOG
        self.logs: list[dict] = []
        http1.LOG = JsonlLog(None, on_record=self.logs.append)

    def tearDown(self) -> None:
        nlu.configure(
            agent=self.orig_nlu[0],
            turn_store=self.orig_nlu[1],
            conversation=self.orig_nlu[2],
            hook=self.orig_nlu[3],
            portal=self.orig_nlu[4],
            device_id=self.orig_nlu[5],
        )
        http1.LOG = self.orig_log

    def test_active_nag_bypasses_ghost_filler_for_ack_particles_only_and_preserves_non_nag(self) -> None:
        td = _scratch_dir("nag-bypass")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            agent = _RecordingAgent()
            nlu.configure(agent=agent, turn_store=TurnStore(), conversation=ConversationManager(), portal=rt, device_id="bao-nag-1")
            try:
                owner = rt.auth.create_user("own_bypass", "StrongPass!123", role="owner")
                devid = "bao-nag-1"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.credentials.save_credential(user_id=owner.user_id, provider_id="gemini_ai_studio", api_key="AIzaDummyTestKey123456")
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"llm_provider": "gemini_ai_studio"})
                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="18:00", repeat_mask="daily",
                    label="洗便當盒", ringtone_type="tts", ringtone_source="便當盒要記得拿出來洗唷",
                    alarm_mode="nag", nag_interval_s=30, nag_max_attempts=5,
                )

                # 1. No active nag -> <= 6000 B particles remain filler_filtered (zero regression)
                for particle in ("嗯。", "喔", "哦", "欸"):
                    res0, summ0 = h2asr.respond_packets(_asr_pkt("s-nonag", devid, audio=b"\x01" * 3788), backend=_ScriptedStt(particle), min_bytes=640)
                    self.assertEqual(summ0["reply_kind"], "filler_filtered", particle)
                    self.assertEqual(res0["asr_content"]["resource"], "", particle)
                    self.assertFalse(summ0["open_mic"], particle)

                # 2. No active nag -> > MAX_FILLER_AUDIO_BYTES "嗯" is NOT intercepted (goes to agent)
                res_chat, summ_chat = h2asr.respond_packets(
                    _asr_pkt("s-chat", devid, audio=b"\x01" * (h2asr.MAX_FILLER_AUDIO_BYTES + 1000)),
                    backend=_ScriptedStt("嗯"),
                    min_bytes=640,
                )
                self.assertEqual(summ_chat["reply_kind"], "speak")
                self.assertEqual(agent.seen, ["嗯"])
                self.assertIn("收到：嗯", json.loads(res_chat["asr_content"]["resource"])["answer"]["text"])

                # 2b. Real Kratos-Opus 1.54s "嗯。" and 1.16s "哎。" are filler_filtered; 2.8s "嗯" and real phrases pass through
                from baoserver.codec.kratos_opus import encode_kratos_opus
                import struct

                pcm_154 = struct.pack("<" + "h" * int(16000 * 1.54), *([1500] * int(16000 * 1.54)))
                opus_154, _ = encode_kratos_opus(pcm_154)
                res_um, summ_um = h2asr.respond_packets(_asr_pkt("s-um-154", devid, audio=opus_154), backend=_ScriptedStt("嗯。"), min_bytes=640)
                self.assertEqual(summ_um["reply_kind"], "filler_filtered")
                self.assertEqual(res_um["asr_content"]["resource"], "")

                pcm_116 = struct.pack("<" + "h" * int(16000 * 1.16), *([300] * int(16000 * 1.16)))
                opus_116, _ = encode_kratos_opus(pcm_116)
                res_ai, summ_ai = h2asr.respond_packets(_asr_pkt("s-ai-116", devid, audio=opus_116), backend=_ScriptedStt("哎。"), min_bytes=640)
                self.assertEqual(summ_ai["reply_kind"], "filler_filtered")
                self.assertEqual(res_ai["asr_content"]["resource"], "")

                pcm_280 = struct.pack("<" + "h" * int(16000 * 2.80), *([1500] * int(16000 * 2.80)))
                opus_280, _ = encode_kratos_opus(pcm_280)
                _, summ_long = h2asr.respond_packets(_asr_pkt("s-um-280", devid, audio=opus_280), backend=_ScriptedStt("嗯"), min_bytes=640)
                self.assertEqual(summ_long["reply_kind"], "speak")

                _, summ_real = h2asr.respond_packets(_asr_pkt("s-real-116", devid, audio=opus_116), backend=_ScriptedStt("播放周杰倫"), min_bytes=640)
                self.assertEqual(summ_real["reply_kind"], "speak")
                agent.seen.clear()
                agent.seen.append("嗯")

                # 3. Trigger active nag -> short <= 6000 B ack particles bypass filler_filtered and ack immediately
                t0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)  # 18:00 Taipei
                for idx, particle in enumerate(("嗯。", "嗯嗯", "喔", "哦", "好", "欸")):
                    rt.alarm_scheduler._upsert_state(
                        al, "nagging",
                        last_fired_minute=f"2026-12-10 18:0{idx}",
                        started_at=t0.isoformat(),
                        next_nag_at=(t0 + timedelta(seconds=30)).isoformat(),
                        attempt_count=1,
                        updated_at=t0.isoformat(),
                    )
                    self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))
                    res_ack, summ_ack = h2asr.respond_packets(
                        _asr_pkt(f"s-ack-{idx}", devid, audio=b"\x01" * 3788),
                        backend=_ScriptedStt(particle),
                        min_bytes=640,
                    )
                    ip_ack = json.loads(res_ack["asr_content"]["resource"])
                    self.assertEqual(summ_ack["turn_status"], "alarm_nag_ack", particle)
                    self.assertEqual(summ_ack["nag_ack_count"], 1, particle)
                    self.assertEqual(summ_ack["nag_ack_reason"], "asr_ack", particle)
                    self.assertEqual(ip_ack["answer"], {"type": "T", "text": "好的，已停止提醒。"})
                    self.assertFalse(summ_ack["open_mic"], particle)
                    self.assertNotIn("is_middle_result", ip_ack)
                    self.assertNotIn("is_timeout", ip_ack)
                    self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))
                # Agent was never called for any of the ack particles
                self.assertEqual(agent.seen, ["嗯"])

                # 4. Compound nag ack utterances ("知道了，关闭提醒。" & "知道了，可以關閉提醒了。") ack active nag without calling LLM
                for idx, compound in enumerate(("知道了，关闭提醒。", "知道了，可以關閉提醒了。", "好的，可以關掉提醒了")):
                    rt.alarm_scheduler._upsert_state(
                        al, "nagging",
                        last_fired_minute=f"2026-12-10 19:0{idx}",
                        started_at=t0.isoformat(),
                        next_nag_at=(t0 + timedelta(seconds=30)).isoformat(),
                        attempt_count=1,
                        updated_at=t0.isoformat(),
                    )
                    self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))
                    res_c, summ_c = h2asr.respond_packets(
                        _asr_pkt(f"s-comp-{idx}", devid, audio=b"\x01" * 7000),
                        backend=_ScriptedStt(compound),
                        min_bytes=640,
                    )
                    ip_c = json.loads(res_c["asr_content"]["resource"])
                    self.assertEqual(summ_c["turn_status"], "alarm_nag_ack", compound)
                    self.assertEqual(summ_c["nag_ack_reason"], "asr_ack", compound)
                    self.assertEqual(ip_c["answer"], {"type": "T", "text": "好的，已停止提醒。"})
                    self.assertFalse(summ_c["open_mic"], compound)
                    self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))
                self.assertEqual(agent.seen, ["嗯"])

                # 5. Post-wake_ptc_200 (has_active_nags == False): explicit stop-reminder returns deterministic reply without LLM,
                #    while bare "嗯"/"好"/"知道了" still go to normal chat
                rt.alarm_scheduler._upsert_state(
                    al, "nagging",
                    last_fired_minute="2026-12-10 19:10",
                    started_at=t0.isoformat(),
                    next_nag_at=(t0 + timedelta(seconds=30)).isoformat(),
                    attempt_count=1,
                    updated_at=t0.isoformat(),
                )
                _, summ_w = h2asr.respond_packets(_asr_pkt("s-wake-200", devid, ptc="200"), backend=None, min_bytes=640)
                self.assertEqual(summ_w["nag_ack_reason"], "wake_ptc_200")
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))

                for post_phrase in ("知道了，可以關閉提醒了。", "關閉提醒", "關掉提醒", "停止提醒"):
                    res_p, summ_p = h2asr.respond_packets(
                        _asr_pkt("s-post-stop", devid, audio=b"\x01" * 7000),
                        backend=_ScriptedStt(post_phrase),
                        min_bytes=640,
                    )
                    ip_p = json.loads(res_p["asr_content"]["resource"])
                    self.assertEqual(summ_p["turn_status"], "alarm_nag_ack", post_phrase)
                    self.assertEqual(ip_p["answer"], {"type": "T", "text": "好的，已停止提醒。"})
                    self.assertFalse(summ_p["open_mic"], post_phrase)
                self.assertEqual(agent.seen, ["嗯"])

                for bare_chat in ("嗯", "好", "知道了"):
                    _, summ_b = h2asr.respond_packets(
                        _asr_pkt("s-post-chat", devid, audio=b"\x01" * (h2asr.MAX_FILLER_AUDIO_BYTES + 1000)),
                        backend=_ScriptedStt(bare_chat),
                        min_bytes=640,
                    )
                    self.assertEqual(summ_b["reply_kind"], "speak", bare_chat)
                self.assertEqual(agent.seen, ["嗯", "嗯", "好", "知道了"])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_nag_retry_reprompt_bounded_at_two_resets_on_ack_and_new_attempt_and_preserves_fences(self) -> None:
        td = _scratch_dir("nag-retry")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)

            class _BoomAgent(BaseAgent):
                name = "boom"

                def handle(self, request: TurnRequest) -> TurnReply:
                    raise AgentError("upstream_down", "boom", adapter=self.name)

            nlu.configure(agent=_BoomAgent(), turn_store=TurnStore(), conversation=ConversationManager(), portal=rt, device_id="bao-retry-1")
            try:
                owner = rt.auth.create_user("own_retry", "StrongPass!123", role="owner")
                devid = "bao-retry-1"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.credentials.save_credential(user_id=owner.user_id, provider_id="gemini_ai_studio", api_key="AIzaDummyRetryKey123456")
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"llm_provider": "gemini_ai_studio"})
                rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="21:30", repeat_mask="daily",
                    label="睡覺", ringtone_type="tts", ringtone_source="準備洗澡睡覺囉",
                    alarm_mode="nag", nag_interval_s=30, nag_max_attempts=5,
                )
                t0 = datetime(2026, 12, 10, 13, 30, 0, tzinfo=timezone.utc)  # 21:30 Taipei
                now_holder = [t0]
                rt.alarm_scheduler._now_fn = lambda: now_holder[0]
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t0)["dispatched"], 1)
                self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))

                # 1st mishear (unrecognized) -> nag_retry #1 with (1, 1)
                r1, s1 = h2asr.respond_packets(_asr_pkt("sr-1", devid, audio=b"\x01" * 7000), backend=_ScriptedStt("", recognized=False), min_bytes=640)
                ip1 = json.loads(r1["asr_content"]["resource"])
                self.assertEqual(s1["reply_kind"], "nag_retry")
                self.assertEqual(s1["nag_retry_count"], 1)
                self.assertTrue(s1["open_mic"])
                self.assertEqual(ip1["answer"], {"type": "T", "text": h2asr.NAG_RETRY_PROMPT_TEXT})
                self.assertEqual((ip1.get("is_middle_result"), ip1.get("is_timeout")), (1, 1))
                self.assertNotIn("确认", ip1["answer"]["text"])

                # 2nd mishear (insufficient_audio) -> nag_retry #2 with (1, 1)
                r2, s2 = h2asr.respond_packets(_asr_pkt("sr-2", devid, audio=b"\x01" * 100), backend=_ScriptedStt("你好"), min_bytes=640)
                ip2 = json.loads(r2["asr_content"]["resource"])
                self.assertEqual(s2["reply_kind"], "nag_retry")
                self.assertEqual(s2["nag_retry_count"], 2)
                self.assertTrue(s2["open_mic"])
                self.assertEqual((ip2.get("is_middle_result"), ip2.get("is_timeout")), (1, 1))

                # 3rd consecutive mishear (residual non-ack noise "uh") -> capped! Does NOT re-open mic
                r3, s3 = h2asr.respond_packets(_asr_pkt("sr-3", devid, audio=b"\x01" * 3000), backend=_ScriptedStt("uh"), min_bytes=640)
                self.assertEqual(s3["reply_kind"], "filler_filtered")
                self.assertEqual(s3["nag_retry_count"], 0)
                self.assertFalse(s3["open_mic"])
                self.assertEqual(r3["asr_content"]["resource"], "")
                self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))

                # New nag attempt fires at t0 + 30s -> resets retry budget!
                now_holder[0] = t0 + timedelta(seconds=30)
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=now_holder[0])["dispatched"], 1)
                r4, s4 = h2asr.respond_packets(_asr_pkt("sr-4", devid, audio=b"\x01" * 3000), backend=_ScriptedStt("呃"), min_bytes=640)
                self.assertEqual(s4["reply_kind"], "nag_retry")
                self.assertEqual(s4["nag_retry_count"], 1)
                self.assertTrue(s4["open_mic"])

                # Direct ack resets retry budget and stops nag
                _, s_ack = h2asr.respond_packets(_asr_pkt("sr-ack", devid, audio=b"\x01" * 3788), backend=_ScriptedStt("嗯"), min_bytes=640)
                self.assertEqual(s_ack["turn_status"], "alarm_nag_ack")
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))

                # Existing fences remain intact when NO nag is active
                r_unrec, s_unrec = h2asr.respond_packets(_asr_pkt("s-u", devid, audio=b"\x01" * 7000), backend=_ScriptedStt("", recognized=False), min_bytes=640)
                self.assertEqual((s_unrec["reply_kind"], s_unrec["open_mic"], r_unrec["asr_content"]["resource"]), ("unrecognized", False, ""))
                r_low, s_low = h2asr.respond_packets(_asr_pkt("s-l", devid, audio=b"\x01" * 100), backend=_ScriptedStt("你好"), min_bytes=640)
                self.assertEqual((s_low["reply_kind"], s_low["open_mic"], r_low["asr_content"]["resource"]), ("insufficient_audio", False, ""))
                r_err, s_err = h2asr.respond_packets(_asr_pkt("s-e", devid, audio=b"\x01" * 7000), backend=_ScriptedStt("你好"), min_bytes=640)
                self.assertEqual((s_err["reply_kind"], s_err["open_mic"]), ("agent_error", False))
                self.assertNotIn("is_middle_result", json.loads(r_err["asr_content"]["resource"]))
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)


class NagTtsCachingAndHeadroomTest(unittest.TestCase):
    def test_repeated_nag_text2audio_hits_cache_and_isolates_voice_speed_provider_and_tenant(self) -> None:
        td = _scratch_dir("nag-tts-cache")
        orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)
        orig_cache_bounds = (h2tts.TTS_CACHE_MAX_ENTRIES, h2tts.TTS_CACHE_MAX_BYTES)
        try:
            cfg = _make_cfg(td)
            tts_calls: list[dict] = []

            def _fake_relay_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                del headers, timeout_s
                env = json.loads(body.decode("utf-8"))
                tts_calls.append({"url": url, "env": env})
                return 200, _pcm_24k_payload(440.0 + len(tts_calls) * 10.0)

            rt = PortalRuntime(cfg, master_key=os.urandom(32), tts_http_post=_fake_relay_post)
            try:
                owner_a = rt.auth.create_user("tts_a", "StrongPass!123", role="owner")
                owner_b = rt.auth.create_user("tts_b", "StrongPass!123", role="owner")
                dev_a, dev_b = "dev-nag-a", "dev-nag-b"
                rt.registry.bind_device(dev_a, user_id=owner_a.user_id)
                rt.registry.bind_device(dev_b, user_id=owner_b.user_id)

                pem = _gen_ed25519_pem()
                slot_a = rt.credentials.create_slot(
                    user_id=owner_a.user_id, provider_kind="cmsgw_relay", label="Relay A",
                    base_url="https://cmsgw.example.internal", client_id="bao-a",
                    auth_mode="ed25519", ed25519_private_key_pem=pem,
                    account_mode="pinned", pinned_account_id="acc-a",
                    gcp_project="proj-a", gcp_location="us-central1",
                )
                slot_b = rt.credentials.create_slot(
                    user_id=owner_b.user_id, provider_kind="cmsgw_relay", label="Relay B",
                    base_url="https://cmsgw.example.internal", client_id="bao-b",
                    auth_mode="ed25519", ed25519_private_key_pem=pem,
                    account_mode="pinned", pinned_account_id="acc-b",
                    gcp_project="proj-b", gcp_location="us-central1",
                )
                rt.settings.update_settings(
                    user_id=owner_a.user_id, devid=dev_a,
                    updates={"tts_provider": "slot", "tts_slot_id": slot_a.slot_id, "tts_voice": "Kore", "tts_speed": 1.0},
                )
                rt.settings.update_settings(
                    user_id=owner_b.user_id, devid=dev_b,
                    updates={"tts_provider": "slot", "tts_slot_id": slot_b.slot_id, "tts_voice": "Kore", "tts_speed": 1.0},
                )

                local_calls: list[tuple[str, float | None]] = []

                class _DummyLocal(BaseTtsProvider):
                    name = "sherpa_vits"

                    def synthesize_pcm(self, text: str, *, voice=None, speed=None, bypass_cache=False) -> TtsResult:
                        del voice, bypass_cache
                        local_calls.append((text, speed))
                        return TtsResult(ok=True, pcm_s16le_16k=b"\x01\x00" * 1600, engine="sherpa_vits", cached=False)

                h2tts.configure(
                    _DummyLocal(),
                    policy_resolver=rt.resolve_tts_overrides,
                    portal=rt,
                    cold_start_leading_silence_ms=0,
                )

                # Single-chunk reminder (deterministic sync call) AND multi-chunk > 40-char reminder
                short_nag = "駱品希，準備洗澡睡覺囉，書包收拾好沒有？"
                long_nag = "駱品希，準備洗澡睡覺囉，書包和便當盒都已經收拾好了沒有？記得還要刷牙洗臉再上床睡覺唷！"
                self.assertGreater(len(long_nag), 40)

                def _call_tts(sn: str, devid: str, tex: str = short_nag, idx: str = "1", extra: dict | None = None):
                    form = {"sn": sn, "deviceid": devid, "idx": idx}
                    if idx == "1":
                        form.update({"tex": tex, "cod": "2", "aue": "2"})
                    if extra:
                        form.update(extra)
                    req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, form, b"", "", {})
                    t_s = time.monotonic()
                    resp = h2tts.text2audio(req)
                    dt_ms = (time.monotonic() - t_s) * 1000.0
                    return resp, req, dt_ms

                # 1st attempt -> miss (calls relay once)
                r1, req1, _ = _call_tts("sn-nag-1", dev_a)
                self.assertEqual(r1.status, 200)
                self.assertFalse(req1.note.get("tts_cached"))
                self.assertEqual(len(tts_calls), 1)

                # 2nd attempt -> cache hit (< 50ms, 0 extra HTTP calls, identical audio)
                r2, req2, dt2 = _call_tts("sn-nag-2", dev_a)
                self.assertEqual(r2.status, 200)
                self.assertTrue(req2.note.get("tts_cached"))
                self.assertEqual(len(tts_calls), 1)
                self.assertLess(dt2, 50.0)
                self.assertEqual(r2.body.split(h2tts.SEP)[2], r1.body.split(h2tts.SEP)[2])

                # Multi-chunk > 40-char reminder: 1st call synthesizes both chunks; 2nd call hits cache on BOTH chunks
                chunks_long = h2tts.split_tts_chunks(long_nag)
                self.assertEqual(len(chunks_long), 2)
                rl1, reql1, _ = _call_tts("sn-long-1", dev_a, tex=long_nag, idx="1")
                self.assertFalse(reql1.note.get("tts_cached"))
                rl2, reql2, _ = _call_tts("sn-long-1", dev_a, tex=long_nag, idx="2")
                self.assertFalse(reql2.note.get("tts_cached"))
                calls_after_long = len(tts_calls)

                rl1_hit, reql1_hit, dtl1 = _call_tts("sn-long-2", dev_a, tex=long_nag, idx="1")
                rl2_hit, reql2_hit, dtl2 = _call_tts("sn-long-2", dev_a, tex=long_nag, idx="2")
                self.assertTrue(reql1_hit.note.get("tts_cached"))
                self.assertTrue(reql2_hit.note.get("tts_cached"))
                self.assertEqual(len(tts_calls), calls_after_long)
                self.assertLess(dtl1, 50.0)
                self.assertLess(dtl2, 50.0)
                self.assertEqual(rl1_hit.body.split(h2tts.SEP)[2], rl1.body.split(h2tts.SEP)[2])
                self.assertEqual(rl2_hit.body.split(h2tts.SEP)[2], rl2.body.split(h2tts.SEP)[2])

                # Voice change -> cache miss
                rt.settings.update_settings(user_id=owner_a.user_id, devid=dev_a, updates={"tts_voice": "Aoede"})
                _, req_v, _ = _call_tts("sn-nag-v", dev_a)
                self.assertFalse(req_v.note.get("tts_cached"))
                self.assertEqual(len(tts_calls), calls_after_long + 1)

                # Different tenant with identical text & voice & speed -> cache miss (zero cross-tenant leak)
                rt.settings.update_settings(user_id=owner_b.user_id, devid=dev_b, updates={"tts_voice": "Aoede", "tts_speed": 1.0})
                _, req_b, _ = _call_tts("sn-nag-b", dev_b)
                self.assertFalse(req_b.note.get("tts_cached"))
                self.assertEqual(len(tts_calls), calls_after_long + 2)

                # Provider change to sherpa_local -> cache miss; repeat hits; speed change misses & forwards new speed
                rt.settings.update_settings(user_id=owner_a.user_id, devid=dev_a, updates={"tts_provider": "sherpa_local", "tts_speed": 1.0})
                _, req_loc1, _ = _call_tts("sn-loc-1", dev_a)
                self.assertFalse(req_loc1.note.get("tts_cached"))
                self.assertEqual(local_calls[-1], (short_nag, 1.0))
                _, req_loc2, dtl_loc = _call_tts("sn-loc-2", dev_a)
                self.assertTrue(req_loc2.note.get("tts_cached"))
                self.assertLess(dtl_loc, 50.0)
                self.assertEqual(len(local_calls), 1)
                rt.settings.update_settings(user_id=owner_a.user_id, devid=dev_a, updates={"tts_speed": 1.35})
                _, req_loc_spd, _ = _call_tts("sn-loc-3", dev_a)
                self.assertFalse(req_loc_spd.note.get("tts_cached"))
                self.assertEqual(local_calls[-1], (short_nag, 1.35))

                # Probe bypasses cache
                _, req_p, _ = _call_tts("sn-nag-p", dev_a, extra={"_probe": "1"})
                self.assertFalse(req_p.note.get("tts_cached"))
                self.assertEqual(len(local_calls), 3)

                # Bounded LRU eviction check
                h2tts.clear_tts_cache()
                h2tts.TTS_CACHE_MAX_ENTRIES = 2
                for k in range(3):
                    _call_tts(f"sn-ev-{k}", dev_a, tex=f"提醒第{k}項任務")
                stats = h2tts.tts_cache_stats()
                self.assertLessEqual(stats["entries"], 2)
            finally:
                rt.close()
        finally:
            h2tts.TTS_CACHE_MAX_ENTRIES, h2tts.TTS_CACHE_MAX_BYTES = orig_cache_bounds
            h2tts.configure(orig_h2tts[0], policy_resolver=orig_h2tts[1], portal=orig_h2tts[2])
            shutil.rmtree(td, ignore_errors=True)

    def test_playback_headroom_and_prompt_reply_cue(self) -> None:
        td = _scratch_dir("nag-headroom")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("own_hr", "StrongPass!123", role="owner")
                devid = "dev-hr-1"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="21:30", repeat_mask="daily",
                    label="洗澡睡覺", ringtone_type="tts", ringtone_source="駱品希，準備洗澡睡覺囉，書包收拾好沒有？",
                    alarm_mode="nag", nag_interval_s=15, nag_max_attempts=4,
                )
                # Explicit spoken reply cue appended without duplicating punctuation or cue
                self.assertEqual(
                    build_nag_prompt_text(al),
                    "駱品希，準備洗澡睡覺囉，書包收拾好沒有？請說知道了關閉提醒。",
                )
                self.assertEqual(
                    build_nag_prompt_text({"ringtone_type": "tts", "ringtone_source": "喝杯水並确认"}),
                    "喝杯水並確認，請說知道了關閉提醒。",
                )
                self.assertEqual(
                    build_nag_prompt_text({"ringtone_type": "tts", "ringtone_source": "記得吃藥，請說知道了關閉提醒。"}),
                    "記得吃藥，請說知道了關閉提醒。",
                )

                # _estimate_playback_s includes padded text + 0.7s trailing silence + synthesis headroom (30*0.25 + 0.7 + 6.0 = 14.2s)
                est_s = rt.alarm_scheduler._estimate_playback_s(al)
                self.assertGreaterEqual(est_s, 14.0)

                t0 = datetime(2026, 12, 10, 13, 30, 0, tzinfo=timezone.utc)  # 21:30 Taipei
                now_holder = [t0]
                rt.alarm_scheduler._now_fn = lambda: now_holder[0]
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t0)["dispatched"], 1)

                # Even with nag_interval_s=15, t0+18s and t0+25s are STILL within playback+silence+headroom+listen_window (26.2s) -> NOT preempted!
                now_holder[0] = t0 + timedelta(seconds=18)
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=now_holder[0])["dispatched"], 0)
                now_holder[0] = t0 + timedelta(seconds=25)
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=now_holder[0])["dispatched"], 0)
                # Another due alarm during active listen window is deferred with deferred_listen_window=1 (DD-8b)
                rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="21:30", repeat_mask="daily",
                    label="喝水", ringtone_type="tts", ringtone_source="喝杯水", alarm_mode="nag", nag_interval_s=15,
                )
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=now_holder[0])["deferred_listen_window"], 1)

                # Past 26.7s (e.g. t0+28s) -> next nag attempt can dispatch cleanly
                now_holder[0] = t0 + timedelta(seconds=28)
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=now_holder[0])["dispatched"], 1)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_open_mic_text_asr_to_text2audio_appends_700ms_silence_and_isolates_cache(self) -> None:
        orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)

        class _ToneLocal(BaseTtsProvider):
            name = "tone_local"

            def synthesize_pcm(self, text: str, *, voice=None, speed=None, bypass_cache=False) -> TtsResult:
                del text, voice, speed, bypass_cache
                n = 3200  # 200ms at 16 kHz = 10 Opus frames
                samples = [int(round(8000 * math.sin(2.0 * math.pi * 440.0 * i / 16000))) for i in range(n)]
                return TtsResult(ok=True, pcm_s16le_16k=struct.pack(f"<{n}h", *samples), engine="tone_local")

        def _call_tts(sn: str, devid: str, tex: str | None, *, idx: str = "1", aue: str = "2"):
            form = {"sn": sn, "deviceid": devid, "idx": idx}
            if idx == "1" and tex is not None:
                form.update({"tex": tex, "cod": "2", "aue": aue})
            req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, form, b"", "", {})
            return h2tts.text2audio(req), req

        def _trigger_open_mic_asr(text: str, devid: str) -> None:
            h2tts.register_pending_tts_broadcast(text, open_mic=True, devid=devid, source_kind="alarm_nag")
            req_asr = Request(
                "tts", "xb.asr.ainirobot.com", "POST", "/text-asr/v1", {}, {},
                json.dumps({"sid": f"sid-{devid}", "text": text, "deviceid": devid}).encode("utf-8"),
                "application/json", {},
            )
            resp_asr = h2tts.text_asr(req_asr)
            self.assertEqual(resp_asr.status, 200)
            self.assertTrue(req_asr.note.get("open_mic"))

        try:
            h2tts.configure(_ToneLocal(), cold_start_leading_silence_ms=0)
            prompt = "駱品希，準備洗澡睡覺囉，請說知道了關閉提醒。"

            # 1. Baseline normal (non-open_mic) TTS -> unpadded (10 Opus frames = 3200 samples)
            r_norm, req_norm = _call_tts("sn-norm-1", "dev-a", prompt)
            blob_norm = r_norm.body.split(h2tts.SEP)[2]
            frames_norm = parse_kratos_frames(blob_norm)
            pcm_norm, _ = decode_kratos_opus(blob_norm)
            base_frames = len(frames_norm)
            base_samples = len(pcm_norm) // 2
            self.assertIsNone(req_norm.note.get("trailing_silence_ms"))

            # 2. open_mic=True /text-asr/v1 -> /text2audio appends +700ms (+35 frames, +11200 samples) and misses unpadded cache
            _trigger_open_mic_asr(prompt, "dev-a")
            r_om, req_om = _call_tts("sn-om-1", "dev-a", prompt)
            blob_om = r_om.body.split(h2tts.SEP)[2]
            frames_om = parse_kratos_frames(blob_om)
            pcm_om, _ = decode_kratos_opus(blob_om)
            self.assertFalse(req_om.note.get("tts_cached"))
            self.assertEqual(req_om.note.get("trailing_silence_ms"), 700)
            self.assertEqual(len(frames_om), base_frames + 35)
            self.assertEqual(len(pcm_om) // 2, base_samples + 11200)
            # Allow 1-frame (320 samples = 20ms) Opus IMDCT overlap decay; remaining 34 frames (10880 samples) are silent
            tail_samples = struct.unpack(f"<{10880}h", pcm_om[-10880 * 2:])
            self.assertLess(max(abs(s) for s in tail_samples), 50)

            # 3. Normal non-open_mic TTS with same text hits unpadded cache (never padded!)
            r_norm2, req_norm2 = _call_tts("sn-norm-2", "dev-a", prompt)
            blob_norm2 = r_norm2.body.split(h2tts.SEP)[2]
            self.assertTrue(req_norm2.note.get("tts_cached"))
            self.assertEqual(len(parse_kratos_frames(blob_norm2)), base_frames)
            self.assertIsNone(req_norm2.note.get("trailing_silence_ms"))

            # 4. Repeat open_mic=True hits padded cache and retains +35 frames
            _trigger_open_mic_asr(prompt, "dev-a")
            r_om2, req_om2 = _call_tts("sn-om-2", "dev-a", prompt)
            blob_om2 = r_om2.body.split(h2tts.SEP)[2]
            self.assertTrue(req_om2.note.get("tts_cached"))
            self.assertEqual(req_om2.note.get("trailing_silence_ms"), 700)
            self.assertEqual(len(parse_kratos_frames(blob_om2)), base_frames + 35)

            # 5. Device isolation: dev-a open_mic marker does not pad dev-b, and remains intact for dev-a
            prompt_dev = "喝杯水，請說知道了關閉提醒。"
            _trigger_open_mic_asr(prompt_dev, "dev-a")
            r_dev_b, _ = _call_tts("sn-dev-b", "dev-b", prompt_dev)
            self.assertEqual(len(parse_kratos_frames(r_dev_b.body.split(h2tts.SEP)[2])), base_frames)
            r_dev_a, _ = _call_tts("sn-dev-a", "dev-a", prompt_dev)
            self.assertEqual(len(parse_kratos_frames(r_dev_a.body.split(h2tts.SEP)[2])), base_frames + 35)

            # 6. Multi-chunk open_mic: only the last chunk receives +35 frames of trailing silence
            long_prompt = "駱品希，準備洗澡睡覺囉，書包和便當盒都已經收拾好了沒有？請說知道了關閉提醒。"
            self.assertEqual(len(h2tts.split_tts_chunks(long_prompt)), 2)
            _trigger_open_mic_asr(long_prompt, "dev-a")
            rc1, _ = _call_tts("sn-mc-1", "dev-a", long_prompt, idx="1")
            rc2, req_c2 = _call_tts("sn-mc-1", "dev-a", None, idx="2")
            self.assertEqual(len(parse_kratos_frames(rc1.body.split(h2tts.SEP)[2])), base_frames)
            self.assertEqual(len(parse_kratos_frames(rc2.body.split(h2tts.SEP)[2])), base_frames + 35)
            self.assertEqual(req_c2.note.get("trailing_silence_ms"), 700)

            # 7. Raw PCM (aue='0') open_mic appends 11200 zero samples (22400 bytes)
            _trigger_open_mic_asr("該睡覺囉，請說知道了關閉提醒。", "dev-a")
            r_pcm, req_pcm = _call_tts("sn-pcm-1", "dev-a", "該睡覺囉，請說知道了關閉提醒。", aue="0")
            pcm_raw = r_pcm.body.split(h2tts.SEP)[2]
            self.assertEqual(req_pcm.note.get("trailing_silence_ms"), 700)
            self.assertEqual(len(pcm_raw), (base_samples + 11200) * 2)
            self.assertEqual(pcm_raw[-11200 * 2:], b"\x00\x00" * 11200)
        finally:
            h2tts.configure(orig_h2tts[0], policy_resolver=orig_h2tts[1], portal=orig_h2tts[2])


if __name__ == "__main__":
    unittest.main()
