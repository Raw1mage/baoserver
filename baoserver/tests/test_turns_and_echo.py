"""Unit tests for baoserver.core.turns, baoserver.agent registry (rules/echo), and edge wiring (P1.4)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from baoserver.agent import AgentError, BaseAgent, EchoAgent, RulesAgent, build_agent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import BaoConfig
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import (
    CommandAction,
    TurnContractError,
    TurnReply,
    TurnRequest,
    TurnStore,
)
from baoserver.edge import h2asr, http1, nlu
from baoserver.edge.http1 import Request


class TurnContractAndStoreTest(unittest.TestCase):
    def test_turn_request_and_reply_frozen_schema_roundtrip(self):
        req = TurnRequest.new(
            text="今天天氣如何",
            session_id="sid-100",
            device_id="bao-01",
            locale="zh-TW",
            stt_provider="sensevoice_local",
            audio_ms=920,
            deadline_ms=9000,
        )
        raw = req.to_dict()
        self.assertEqual(
            set(raw.keys()),
            {"turn_id", "device", "session", "transcript", "context"},
        )
        restored = TurnRequest.from_dict(raw)
        self.assertEqual(restored.turn_id, req.turn_id)
        self.assertEqual(restored.transcript.text, "今天天氣如何")
        self.assertEqual(restored.context.deadline_ms, 9000)

        reply = TurnReply(
            speak_text="今天晴時多雲",
            commands=[CommandAction("volume_set", 4)],
            session="continue",
        )
        r_dict = reply.to_dict()
        self.assertEqual(set(r_dict.keys()), {"speak_text", "commands", "session"})
        self.assertEqual(TurnReply.from_dict(r_dict).commands[0], CommandAction("volume_set", 4))

    def test_turn_contract_validation_errors(self):
        with self.assertRaises(TurnContractError):
            TurnRequest.from_dict({"turn_id": "t1"})
        with self.assertRaises(TurnContractError):
            CommandAction("unknown_cmd")
        with self.assertRaises(TurnContractError):
            CommandAction("volume_set", 11)
        with self.assertRaises(TurnContractError):
            TurnReply(speak_text="a" * 1501)
        with self.assertRaises(TurnContractError):
            TurnReply(speak_text="ok", session="invalid_policy")

    def test_turn_store_async_lifecycle_timeout_idempotency_and_ttl_eviction(self):
        store = TurnStore(ttl_s=0.05, max_entries=3)
        req1 = TurnRequest.new(text="第一句", turn_id="t-1")
        rec1 = store.create_pending(req1, adapter="echo")
        self.assertEqual(rec1.status, "pending")

        # Duplicate turn_id rejected
        with self.assertRaises(TurnContractError):
            store.create_pending(req1, adapter="echo")

        # Timeout transition + late reply idempotency
        store.mark_timed_out("t-1")
        self.assertEqual(store.get("t-1").status, "timed_out")
        late = TurnReply(speak_text="遲到的答案", commands=[], session="end_session")
        store.complete("t-1", late)
        rec1_done = store.get("t-1")
        self.assertEqual(rec1_done.status, "completed")
        self.assertTrue(rec1_done.late_reply)
        self.assertEqual(rec1_done.reply.speak_text, "遲到的答案")

        # Idempotent duplicate complete ignores second reply
        store.complete("t-1", TurnReply(speak_text="覆寫", commands=[], session="end_session"))
        self.assertEqual(store.get("t-1").reply.speak_text, "遲到的答案")

        # Failure path
        req2 = TurnRequest.new(text="第二句", turn_id="t-2")
        store.create_pending(req2, adapter="echo")
        store.fail("t-2", "boom")
        self.assertEqual(store.get("t-2").status, "failed")
        self.assertEqual(store.get("t-2").error, "boom")

        # TTL eviction
        time.sleep(0.08)
        evicted = store.evict_expired()
        self.assertGreaterEqual(evicted, 2)
        self.assertIsNone(store.get("t-1"))
        self.assertIsNone(store.get("t-2"))


class AgentRegistryAndEdgeWiringTest(unittest.TestCase):
    def setUp(self):
        self._old_agent = nlu.AGENT
        self._old_store = nlu.TURN_STORE
        self._old_hook = nlu.HOOK
        self._old_deadline = nlu.AGENT_DEADLINE_MS
        self._old_log = http1.LOG
        self.log_records = []
        http1.LOG = http1.JsonlLog(None, on_record=self.log_records.append)

    def tearDown(self):
        nlu.configure(
            agent=self._old_agent,
            turn_store=self._old_store,
            hook=self._old_hook,
            deadline_ms=self._old_deadline,
        )
        http1.LOG = self._old_log

    def _make_rules_file(self, td: str) -> str:
        rp = os.path.join(td, "rules.json")
        with open(rp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "business": {
                        "BizSpeaker.longTermPress": {
                            "kind": "play",
                            "audio_url": "@media/m1.mp3",
                            "text": "",
                            "domain": "music",
                            "intent": "play",
                        }
                    },
                    "utterances": [],
                    "asr_default": {"kind": "none"},
                },
                f,
            )
        return rp

    def test_unknown_adapter_fails_loudly_without_fallback(self):
        cfg = BaoConfig()
        cfg.agent.adapter = "nonexistent_adapter"
        with self.assertRaises(AgentError) as ctx:
            build_agent(cfg)
        self.assertEqual(ctx.exception.code, "unknown_adapter")

    def test_rules_and_echo_adapters_with_nlu_invoke(self):
        with tempfile.TemporaryDirectory() as td:
            rp = self._make_rules_file(td)
            cfg = BaoConfig()
            cfg.agent.adapter = "rules"
            cfg.agent.rules_file = rp

            rules_agent = build_agent(cfg, media_base="http://127.0.0.1:8125/ainirobot")
            self.assertIsInstance(rules_agent, RulesAgent)
            store = TurnStore()
            nlu.configure(agent=rules_agent, turn_store=store)

            # In rules mode, free-form utterance returns empty IntentProtocol (asr_default kind=none)
            req_free = Request(
                "front",
                "jp-ovs.ainirobot.com",
                "POST",
                "/intent/invoke",
                {},
                {"text": "今天天氣很好", "intent": "[]", "sid": "sid-r1", "sign": "x"},
                b"",
                "",
                {},
            )
            resp_free = nlu.intent_invoke(req_free)
            body_free = json.loads(resp_free.body.decode("utf-8"))
            self.assertEqual(resp_free.status, 200)
            self.assertNotIn("answer", body_free)
            self.assertEqual(req_free.note["transcript_len"], 6)
            self.assertNotIn("今天天氣很好", json.dumps(req_free.note, ensure_ascii=False))

            # Switch to echo adapter
            cfg.agent.adapter = "echo"
            cfg.agent.echo_prefix = ""
            echo_agent = build_agent(cfg, media_base="http://127.0.0.1:8125/ainirobot")
            self.assertIsInstance(echo_agent, EchoAgent)
            nlu.configure(agent=echo_agent, turn_store=store)

            # Free-form speech returns domain=chat, intent=chat_reply, answer.type=T
            req_echo = Request(
                "front",
                "jp-ovs.ainirobot.com",
                "POST",
                "/intent/invoke",
                {},
                {"text": "今天天氣很好", "intent": "[]", "sid": "sid-e1", "sign": "x"},
                b"",
                "",
                {},
            )
            resp_echo = nlu.intent_invoke(req_echo)
            body_echo = json.loads(resp_echo.body.decode("utf-8"))
            self.assertEqual(resp_echo.status, 200)
            self.assertEqual(body_echo["domain"], FREEFORM_DOMAIN)
            self.assertEqual(body_echo["english_domain"], FREEFORM_DOMAIN)
            self.assertEqual(body_echo["intent"], FREEFORM_INTENT)
            self.assertEqual(body_echo["answer"], {"type": "T", "text": "今天天氣很好"})
            self.assertEqual(req_echo.note["reply_kind"], "speak")
            self.assertEqual(req_echo.note["agent_adapter"], "echo")
            self.assertEqual(req_echo.note["transcript_len"], 6)

            # W1a device commands pass through before echo
            req_cmd = Request(
                "front",
                "jp-ovs.ainirobot.com",
                "POST",
                "/intent/invoke",
                {},
                {"text": "音量調大", "intent": "[]", "sid": "sid-e2", "sign": "x"},
                b"",
                "",
                {},
            )
            resp_cmd = nlu.intent_invoke(req_cmd)
            body_cmd = json.loads(resp_cmd.body.decode("utf-8"))
            self.assertEqual(body_cmd["domain"], "general_command")
            self.assertEqual(body_cmd["intent"], "up_command")
            self.assertEqual(body_cmd["answer"], {"type": "T", "text": "音量已调大"})
            self.assertEqual(req_cmd.note["command_intent"], "up_command")

            # Business intent still works in echo mode
            req_biz = Request(
                "front",
                "jp-ovs.ainirobot.com",
                "POST",
                "/intent/invoke",
                {},
                {"text": "longTermPress", "intent": '[{"domain":"BizSpeaker"}]', "sid": "sid-b1", "sign": "x"},
                b"",
                "",
                {},
            )
            body_biz = json.loads(nlu.intent_invoke(req_biz).body.decode("utf-8"))
            self.assertEqual(body_biz["answer"]["type"], "A")
            self.assertEqual(body_biz["answer"]["audio"], "http://127.0.0.1:8125/ainirobot/m1.mp3")

    def test_echo_agent_with_prefix_and_h2asr_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            rp = self._make_rules_file(td)
            agent = EchoAgent(RuleTableHook(path=rp), echo_prefix="收到：")
            store = TurnStore()
            nlu.configure(agent=agent, turn_store=store)

            class _FakeSttBackend:
                def recognize_with_meta(self, chunks, hdr):
                    del chunks, hdr
                    return "台北明天會下雨嗎", {"recognized": True, "asr_engine": "fake_stt", "asr_ms": 12.5}

            pk = [{"header": {"sid": "sid-h2-1", "idx": -1, "protocol": "309"}, "header_err": None, "audio_len": 800, "audio": b"\x01" * 800}]
            res, summ = h2asr.respond_packets(pk, backend=_FakeSttBackend(), min_bytes=640)
            ip = json.loads(res["asr_content"]["resource"])
            self.assertEqual(ip["domain"], "chat")
            self.assertEqual(ip["intent"], "chat_reply")
            self.assertEqual(ip["text"], "台北明天會下雨嗎")
            self.assertEqual(ip["answer"], {"type": "T", "text": "收到：台北明天會下雨嗎"})
            self.assertEqual(summ["reply_kind"], "speak")
            self.assertEqual(summ["agent_adapter"], "echo")
            self.assertEqual(summ["transcript_len"], len("台北明天會下雨嗎"))
            self.assertNotIn("台北明天會下雨嗎", json.dumps(summ, ensure_ascii=False))

    def test_async_agent_timeout_returns_hold_line_and_failing_agent_fails_loudly(self):
        class _SlowAgent(BaseAgent):
            name = "slow"

            def handle(self, request: TurnRequest) -> TurnReply:
                time.sleep(0.25)
                return TurnReply(speak_text="慢回應", commands=[], session="end_session")

        store = TurnStore()
        nlu.configure(agent=_SlowAgent(), turn_store=store, deadline_ms=50)
        ip, meta = nlu.dispatch_turn(sid="sid-slow", source="asr", text="請幫我查一下")
        self.assertEqual(meta["turn_status"], "timed_out")
        self.assertTrue(meta["agent_deadline"])
        self.assertEqual(ip["domain"], "chat")
        self.assertEqual(ip["intent"], "chat_reply")
        self.assertEqual(ip["answer"]["text"], nlu.HOLD_LINE_TEXT)
        # Wait for background completion and confirm late reply was stored
        rec = store.await_reply(meta["turn_id"], timeout_s=1.0)
        self.assertEqual(rec.status, "completed")
        self.assertTrue(rec.late_reply)
        self.assertEqual(rec.reply.speak_text, "慢回應")

        class _BoomAgent(BaseAgent):
            name = "boom"

            def handle(self, request: TurnRequest) -> TurnReply:
                raise AgentError("upstream_down", "simulated error", adapter=self.name)

        from baoserver.edge.ports import EdgeAgentError

        nlu.configure(agent=_BoomAgent(), turn_store=store, deadline_ms=500)
        with self.assertRaises((AgentError, EdgeAgentError)):
            nlu.dispatch_turn(sid="sid-boom", source="invoke", text="你好")

        # h2asr catches AgentError, logs provider_error, and speaks fixed error line (no fallback)
        class _FakeStt:
            def recognize_with_meta(self, chunks, hdr):
                del chunks, hdr
                return "你好", {"recognized": True, "asr_engine": "fake", "asr_ms": 5.0}

        pk = [{"header": {"sid": "sid-boom-h2", "idx": -1, "protocol": "309"}, "header_err": None, "audio_len": 800, "audio": b"\x01" * 800}]
        res, summ = h2asr.respond_packets(pk, backend=_FakeStt(), min_bytes=640)
        ip_err = json.loads(res["asr_content"]["resource"])
        self.assertEqual(ip_err["answer"], {"type": "T", "text": nlu.PROVIDER_ERROR_LINE_TEXT})
        self.assertEqual(summ["reply_kind"], "agent_error")
        self.assertTrue(any(r.get("kind") == "provider_error" and r.get("role") == "agent" for r in self.log_records))

    def test_post_wakeup_ghost_filler_filtered_but_short_commands_kept(self):
        class _CountingAgent(BaseAgent):
            name = "counting"

            def __init__(self):
                self.seen: list[str] = []

            def handle(self, request: TurnRequest) -> TurnReply:
                self.seen.append(request.transcript.text)
                return TurnReply(speak_text="收到：" + request.transcript.text, commands=[], session="continue")

        class _StaticStt:
            def __init__(self, txt: str):
                self.txt = txt

            def recognize_with_meta(self, chunks, hdr):
                del chunks, hdr
                return self.txt, {"recognized": True, "asr_engine": "fake", "asr_ms": 4.0}

        agent = _CountingAgent()
        store = TurnStore()
        nlu.configure(agent=agent, turn_store=store)

        # Tiny post-wakeup breath tail (4756 B <= 6000 B) recognized as "嗯。" -> filtered, agent NOT invoked
        for filler in ("嗯。", "啊！", "呃", "uh.", "hmm"):
            pk = [{"header": {"sid": "sid-ghost", "idx": -1, "protocol": "309"}, "header_err": None, "audio_len": 4756, "audio": b"\x01" * 4756}]
            res, summ = h2asr.respond_packets(pk, backend=_StaticStt(filler), min_bytes=640)
            self.assertEqual(summ["reply_kind"], "filler_filtered", filler)
            self.assertEqual(res["asr_content"]["nbest"], [], filler)
            self.assertEqual(res["asr_content"]["resource"], "", filler)
            self.assertFalse(summ["recognized"], filler)
        self.assertEqual(agent.seen, [])

        # Same text with larger audio (> 6000 B) or genuine short commands (<= 6000 B) are NOT filtered
        for short_cmd in ("暫停", "停止", "靜音", "幾點"):
            pk = [{"header": {"sid": "sid-cmd", "idx": -1, "protocol": "309"}, "header_err": None, "audio_len": 4756, "audio": b"\x01" * 4756}]
            res, summ = h2asr.respond_packets(pk, backend=_StaticStt(short_cmd), min_bytes=640)
            self.assertNotEqual(summ["reply_kind"], "filler_filtered", short_cmd)
            self.assertEqual(res["asr_content"]["nbest"], [short_cmd], short_cmd)
            self.assertTrue(summ["recognized"], short_cmd)
        self.assertEqual(agent.seen, ["暫停", "停止", "靜音", "幾點"])

        big_len = h2asr.MAX_FILLER_AUDIO_BYTES + 1000
        pk_big = [{"header": {"sid": "sid-big", "idx": -1, "protocol": "309"}, "header_err": None, "audio_len": big_len, "audio": b"\x01" * big_len}]
        res_big, summ_big = h2asr.respond_packets(pk_big, backend=_StaticStt("嗯。"), min_bytes=640)
        self.assertNotEqual(summ_big["reply_kind"], "filler_filtered")
        self.assertEqual(res_big["asr_content"]["nbest"], ["嗯。"])
        self.assertEqual(agent.seen[-1], "嗯。")


if __name__ == "__main__":
    unittest.main()
