"""Stage 1 continuous dialog unit & integration tests (mapper, h2asr, LlmDirectAgent, ConversationManager)."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest
from unittest.mock import patch

from baoserver.agent.base import AgentError, BaseAgent
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.agent.llm_prompts import DEFAULT_SYSTEM_PROMPT
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.mapper import (
    DEFAULT_OPEN_MIC_MIDDLE_RESULT,
    DEFAULT_OPEN_MIC_TIMEOUT_FLAG,
    FREEFORM_DOMAIN,
    FREEFORM_INTENT,
    ReplyMapper,
    apply_open_mic_protocol_flags,
)
from baoserver.core.turns import CommandAction, TurnReply, TurnRequest, TurnStore
from baoserver.edge import h2asr, h2tts, nlu
from baoserver.edge.http1 import Request
from baoserver.portal.runtime import PortalRuntime


class _ScriptedSttBackend:
    def __init__(self, text: str | None, *, recognized: bool = True):
        self.text = text
        self.recognized = recognized

    def recognize_with_meta(self, chunks, hdr):
        del chunks, hdr
        return self.text, {"recognized": self.recognized, "asr_engine": "fake_stt", "asr_ms": 5.0}


def _asr_pkt(sid: str, devid: str = "bao-01", *, ptc: str = "309", audio: bytes | None = None):
    payload = audio if audio is not None else (b"\x01" * 7000)
    return [
        {
            "header": {"sid": sid, "idx": -1, "protocol": ptc, "deviceid": devid},
            "header_err": None,
            "audio_len": len(payload),
            "audio": payload,
        }
    ]


class ContinuousDialogStage1MapperTest(unittest.TestCase):
    def setUp(self) -> None:
        self.mapper = ReplyMapper()

    def test_conversational_type_t_continue_emits_open_mic_flags_and_sanitizes_confirm(self) -> None:
        reply = TurnReply(
            speak_text="今天台北晴時多雲，請确认出門是否帶傘。",
            commands=[],
            session="continue",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
        mapped = self.mapper.map_with_meta(reply, sid="sid-cont", transcript="台北天氣")
        ip = mapped.intent_protocol
        self.assertEqual(mapped.reply_kind, "speak")
        self.assertEqual(ip["answer"]["type"], "T")
        self.assertEqual(ip["is_middle_result"], DEFAULT_OPEN_MIC_MIDDLE_RESULT)
        self.assertEqual(ip["is_timeout"], DEFAULT_OPEN_MIC_TIMEOUT_FLAG)
        self.assertEqual(ip["is_middle_result"], 1)
        self.assertEqual(ip["is_timeout"], 1)
        self.assertNotIn("确认", ip["answer"]["text"])
        self.assertIn("確認", ip["answer"]["text"])

        # Stage 2 timeout value helper hook works without refactoring callers
        ip2 = {"answer": {"type": "T", "text": "還有什麼需要幫忙的嗎？"}}
        self.assertTrue(apply_open_mic_protocol_flags(ip2, session="continue", reply_kind="speak", timeout_flag=60))
        self.assertEqual((ip2["is_middle_result"], ip2["is_timeout"]), (1, 60))

    def test_end_session_omits_open_mic_flags(self) -> None:
        reply = TurnReply(speak_text="好的，掰掰！", commands=[], session="end_session")
        ip = self.mapper.map(reply, sid="sid-bye", transcript="再見")
        self.assertEqual(ip["answer"], {"type": "T", "text": "好的，掰掰！"})
        self.assertNotIn("is_middle_result", ip)
        self.assertNotIn("is_timeout", ip)

    def test_media_a_and_ta_and_control_only_intents_strictly_omit_open_mic_flags(self) -> None:
        cases = [
            TurnReply(
                speak_text="",
                commands=[],
                session="continue",
                audio_url="http://192.168.50.12/ainirobot/m1.mp3",
                domain="music",
                intent="play_audio",
            ),
            TurnReply(
                speak_text="為您播放測試歌曲",
                commands=[],
                session="continue",
                audio_url="http://192.168.50.12/ainirobot/m1.mp3",
                domain="music",
                intent="play_audio",
            ),
            TurnReply(
                speak_text="",
                commands=[CommandAction("volume_up")],
                session="continue",
            ),
            TurnReply(
                speak_text="   \t\n ",
                commands=[CommandAction("volume_up")],
                session="continue",
            ),
            TurnReply(
                speak_text="已暫停播放",
                commands=[CommandAction("pause")],
                session="continue",
            ),
            TurnReply(
                speak_text="晚安",
                commands=[CommandAction("go_to_sleep")],
                session="continue",
            ),
            TurnReply(speak_text="   ", commands=[], session="continue"),
            TurnReply(speak_text="", commands=[], session="continue"),
        ]
        for idx, tr in enumerate(cases):
            ip = self.mapper.map(tr, sid=f"sid-fence-{idx}", transcript="測試")
            self.assertNotIn("is_middle_result", ip, f"case {idx} leaked is_middle_result: {ip}")
            self.assertNotIn("is_timeout", ip, f"case {idx} leaked is_timeout: {ip}")


class ContinuousDialogStage1H2AsrFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.DEVICE_ID)
        self.orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)

    def tearDown(self) -> None:
        nlu.configure(
            agent=self.orig_nlu[0],
            turn_store=self.orig_nlu[1],
            conversation=self.orig_nlu[2],
            hook=self.orig_nlu[3],
            portal=self.orig_nlu[4],
            device_id=self.orig_nlu[5],
        )
        h2tts.configure(self.orig_h2tts[0], policy_resolver=self.orig_h2tts[1], portal=self.orig_h2tts[2])

    def test_h2asr_fences_ghost_filler_empty_low_rms_error_and_injected_media_flags(self) -> None:
        class _BoomAgent(BaseAgent):
            name = "boom"

            def handle(self, request: TurnRequest) -> TurnReply:
                raise AgentError("upstream_down", "boom", adapter=self.name)

        nlu.configure(agent=_BoomAgent(), turn_store=TurnStore(), conversation=ConversationManager(), device_id="bao-01")

        # 1. Wakeup ptc=200
        res_w, summ_w = h2asr.respond_packets(_asr_pkt("s-w", ptc="200", audio=b""), backend=_ScriptedSttBackend("你好"))
        self.assertEqual(res_w["asr_content"]["resource"], "")
        self.assertFalse(summ_w["open_mic"])

        # 2. Ghost filler <= 6000 bytes
        res_f, summ_f = h2asr.respond_packets(
            _asr_pkt("s-f", audio=b"\x01" * 4000),
            backend=_ScriptedSttBackend("嗯。"),
            min_bytes=640,
        )
        self.assertEqual(summ_f["reply_kind"], "filler_filtered")
        self.assertEqual(res_f["asr_content"]["resource"], "")
        self.assertFalse(summ_f["open_mic"])

        # 3. Empty ASR text
        res_u, summ_u = h2asr.respond_packets(
            _asr_pkt("s-u", audio=b"\x01" * 7000),
            backend=_ScriptedSttBackend("", recognized=False),
            min_bytes=640,
        )
        self.assertEqual(summ_u["reply_kind"], "unrecognized")
        self.assertEqual(res_u["asr_content"]["resource"], "")
        self.assertFalse(summ_u["open_mic"])

        # 4. Low-RMS / insufficient audio
        res_low, summ_low = h2asr.respond_packets(
            _asr_pkt("s-low", audio=b"\x01" * 100),
            backend=_ScriptedSttBackend("你好"),
            min_bytes=640,
        )
        self.assertEqual(summ_low["reply_kind"], "insufficient_audio")
        self.assertEqual(res_low["asr_content"]["resource"], "")
        self.assertFalse(summ_low["open_mic"])

        # 5. Agent error fallback
        res_err, summ_err = h2asr.respond_packets(
            _asr_pkt("s-err", audio=b"\x01" * 7000),
            backend=_ScriptedSttBackend("你好"),
            min_bytes=640,
        )
        ip_err = json.loads(res_err["asr_content"]["resource"])
        self.assertEqual(summ_err["reply_kind"], "agent_error")
        self.assertEqual(ip_err["answer"], {"type": "T", "text": nlu.PROVIDER_ERROR_LINE_TEXT})
        self.assertNotIn("is_middle_result", ip_err)
        self.assertNotIn("is_timeout", ip_err)
        self.assertFalse(summ_err["open_mic"])

        # 6. Defensive fence inside h2asr strips stray open_mic flags on non-T replies
        bad_ta = {
            "code": "200",
            "sid": "s-ta",
            "text": "播歌",
            "answer": {"type": "TA", "audio": "http://192.168.50.12/x.m4a", "text": "播放中"},
            "is_middle_result": 1,
            "is_timeout": 1,
        }
        with patch.object(nlu, "dispatch_turn", return_value=(bad_ta, {"reply_kind": "play"})):
            res_ta, summ_ta = h2asr.respond_packets(
                _asr_pkt("s-ta", audio=b"\x01" * 7000),
                backend=_ScriptedSttBackend("播歌"),
                min_bytes=640,
            )
        ip_ta = json.loads(res_ta["asr_content"]["resource"])
        self.assertNotIn("is_middle_result", ip_ta)
        self.assertNotIn("is_timeout", ip_ta)
        self.assertFalse(summ_ta["open_mic"])

    def test_multiturn_h2asr_vertex_and_openai_continue_then_end_conversation_with_history(self) -> None:
        self.assertIn("end_conversation", DEFAULT_SYSTEM_PROMPT)

        with tempfile.TemporaryDirectory() as td:
            key_path = os.path.join(td, "openai.key")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write("sk-test-stage1-key")
            os.chmod(key_path, 0o600)

            seen_openai_messages: list[list[dict]] = []
            turn_counter = {"n": 0}

            def fake_openai_post(url, body, headers, timeout_s):
                del url, headers, timeout_s
                payload = json.loads(body.decode("utf-8"))
                seen_openai_messages.append(payload["messages"])
                turn_counter["n"] += 1
                idx = turn_counter["n"]
                if idx == 1:
                    msg = {"role": "assistant", "content": "明天台北多雲時晴，氣溫二十二度。"}
                elif idx == 2:
                    msg = {"role": "assistant", "content": "後天會有一點短暫陣雨，記得帶傘。"}
                else:
                    msg = {
                        "role": "assistant",
                        "content": "不客氣，有需要再叫我，掰掰！",
                        "tool_calls": [
                            {
                                "id": "call_bye_1",
                                "type": "function",
                                "function": {"name": "end_conversation", "arguments": "{}"},
                            }
                        ],
                    }
                return 200, json.dumps({"choices": [{"message": msg}]}).encode("utf-8")

            agent = LlmDirectAgent(
                api="openai",
                openai_base_url="https://llm.local/v1",
                openai_api_key_file=key_path,
                openai_model="gpt-mock",
                openai_http_post=fake_openai_post,
                fast_path_rules=True,
            )
            conv = ConversationManager(max_history_turns=6, session_idle_s=600.0)
            nlu.configure(agent=agent, turn_store=TurnStore(), conversation=conv, device_id="bao-01")

            # Turn 1 (after wake word)
            res1, summ1 = h2asr.respond_packets(
                _asr_pkt("sid-wake-1", devid="bao-01"),
                backend=_ScriptedSttBackend("明天台北天氣怎樣"),
                min_bytes=640,
            )
            ip1 = json.loads(res1["asr_content"]["resource"])
            self.assertEqual(res1["asr_param"]["end_flag"], 1)
            self.assertEqual(res1["asr_param"]["single_round_end_flag"], 1)
            self.assertEqual(ip1["answer"], {"type": "T", "text": "明天台北多雲時晴，氣溫二十二度。"})
            self.assertEqual((ip1.get("is_middle_result"), ip1.get("is_timeout")), (1, 1))
            self.assertTrue(summ1["open_mic"])

            # Turn 2 (follow-up on a new sid without wake word!)
            res2, summ2 = h2asr.respond_packets(
                _asr_pkt("sid-cont-2", devid="bao-01"),
                backend=_ScriptedSttBackend("那後天呢"),
                min_bytes=640,
            )
            ip2 = json.loads(res2["asr_content"]["resource"])
            self.assertEqual(ip2["answer"], {"type": "T", "text": "後天會有一點短暫陣雨，記得帶傘。"})
            self.assertEqual((ip2.get("is_middle_result"), ip2.get("is_timeout")), (1, 1))
            self.assertTrue(summ2["open_mic"])
            self.assertEqual(
                seen_openai_messages[1][1:],
                [
                    {"role": "user", "content": "明天台北天氣怎樣"},
                    {"role": "assistant", "content": "明天台北多雲時晴，氣溫二十二度。"},
                    {"role": "user", "content": "那後天呢"},
                ],
            )

            # Turn 3 (farewell -> end_conversation -> mic stays closed)
            res3, summ3 = h2asr.respond_packets(
                _asr_pkt("sid-bye-3", devid="bao-01"),
                backend=_ScriptedSttBackend("謝謝再見"),
                min_bytes=640,
            )
            ip3 = json.loads(res3["asr_content"]["resource"])
            self.assertEqual(ip3["answer"], {"type": "T", "text": "不客氣，有需要再叫我，掰掰！"})
            self.assertNotIn("is_middle_result", ip3)
            self.assertNotIn("is_timeout", ip3)
            self.assertFalse(summ3["open_mic"])

            # History is isolated per device (bao-02 sees empty history)
            self.assertEqual(len(conv.get_context_history("bao-01")), 6)
            self.assertEqual(conv.get_context_history("bao-02"), [])

            # Gemini followup command also forces end_session
            def fake_gemini_followup(payload):
                if len(payload["contents"]) == 1:
                    return {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"functionCall": {"name": "get_weather", "args": {"location": "臺北市"}}}],
                                }
                            }
                        ]
                    }
                return {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "台北下雨了，已幫你把音量調小。"},
                                    {"functionCall": {"name": "adjust_volume", "args": {"action": "down"}}},
                                ],
                            }
                        }
                    ]
                }

            class _StubWeather:
                def to_dict(self):
                    return {"location": "臺北市", "summary": "陰有雨"}

            agent._execute_get_weather = lambda args, default_county="": _StubWeather().to_dict()  # type: ignore[method-assign]
            rep_gem_cmd = agent._run_gemini_generate(
                TurnRequest.new(text="查天氣順便小聲一點", session_id="sid-g"),
                generate_fn=fake_gemini_followup,
            )
            self.assertEqual(rep_gem_cmd.session, "end_session")

    def test_tenant_rebind_clears_history_and_h2tts_open_mic_has_zero_regression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.legacy_single_device = False
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                alice = rt.auth.create_user("alice", "AliceStrongPass!1", role="member")
                bob = rt.auth.create_user("bob", "BobStrongPass!1", role="member")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=alice.user_id)

                class _EchoContinueAgent(BaseAgent):
                    name = "echo_cont"

                    def handle(self, request: TurnRequest) -> TurnReply:
                        return TurnReply(
                            speak_text=f"回覆:{request.transcript.text}(hist={len(request.context.history)})",
                            commands=[],
                            session="continue",
                            domain=FREEFORM_DOMAIN,
                            intent=FREEFORM_INTENT,
                        )

                conv = ConversationManager()
                nlu.configure(agent=_EchoContinueAgent(), turn_store=TurnStore(), conversation=conv, device_id=devid, portal=rt)

                # Zero-AI quota_denied reply must NOT open mic
                ip_q, meta_q = nlu.dispatch_turn(sid="sid-q", source="asr", text="你好愛麗絲", device_id=devid)
                self.assertEqual(meta_q["turn_status"], "quota_denied")
                self.assertNotIn("is_middle_result", ip_q)
                self.assertNotIn("is_timeout", ip_q)

                # Grant execution target and verify multi-turn continuity + tenant rebind isolation
                with patch.object(rt, "resolve_llm_execution", return_value=None):
                    ip_a1, _ = nlu.dispatch_turn(sid="sid-a1", source="asr", text="你好愛麗絲", device_id=devid)
                    self.assertEqual(ip_a1["answer"]["text"], "回覆:你好愛麗絲(hist=0)")
                    self.assertEqual((ip_a1.get("is_middle_result"), ip_a1.get("is_timeout")), (1, 1))

                    ip_a2, _ = nlu.dispatch_turn(sid="sid-a2", source="asr", text="第二句", device_id=devid)
                    self.assertEqual(ip_a2["answer"]["text"], "回覆:第二句(hist=2)")
                    self.assertEqual((ip_a2.get("is_middle_result"), ip_a2.get("is_timeout")), (1, 1))

                    # Rebind device to Bob -> Alice's conversation history must not leak to Bob
                    rt.registry.unbind_device(devid, actor_user_id=alice.user_id)
                    rt.registry.bind_device(devid, user_id=bob.user_id)
                    ip_b1, _ = nlu.dispatch_turn(sid="sid-b1", source="asr", text="你好鮑勃", device_id=devid)
                    self.assertEqual(ip_b1["answer"]["text"], "回覆:你好鮑勃(hist=0)")

                # Existing h2tts /text-asr/v1 open_mic=True broadcast path remains intact
                h2tts.configure(None, policy_resolver=rt.resolve_tts_overrides, portal=rt)
                h2tts.register_pending_tts_broadcast("測試廣播請确认", devid=devid, open_mic=True)
                req_tts = Request(
                    "tts",
                    "jp-h2tts.ainirobot.com",
                    "POST",
                    "/text-asr/v1",
                    {},
                    {},
                    json.dumps({"sid": "sid-tts-om", "deviceid": devid, "text": "測試廣播請確認"}).encode("utf-8"),
                    "application/json",
                    {},
                )
                resp_tts = h2tts.text_asr(req_tts)
                body_tts = json.loads(resp_tts.body.decode("utf-8"))
                ip_tts = json.loads(body_tts["asr_content"]["resource"])
                self.assertEqual(ip_tts["answer"]["type"], "T")
                self.assertEqual(ip_tts["answer"]["text"], "測試廣播請確認")
                self.assertEqual((ip_tts.get("is_middle_result"), ip_tts.get("is_timeout")), (1, 1))
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
