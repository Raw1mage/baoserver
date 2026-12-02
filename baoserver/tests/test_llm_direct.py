"""Offline unit tests for baoserver.agent.llm_direct and D-2 ConversationManager wiring (P3.1-P3.3)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import tempfile
import threading
import time
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent import AgentError, LlmDirectAgent, build_agent
from baoserver.agent.tools.weather import CwaWeatherTool
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager, DEFAULT_FILLER_TEXT
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import CommandAction, TurnRequest, TurnStore
from baoserver.edge import h2asr, http1, nlu
from baoserver.providers.vertex_transport import PINNED_GCP_PROJECT, VertexGenerateContentClient

TAIPEI_TZ = timezone(timedelta(hours=8))


def _write_secret(directory: str, name: str, value: str, mode: int = 0o600) -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def _write_ed25519_key(directory: str, name: str = "cmsgw-ed25519.key", mode: int = 0o600) -> str:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(pem)
    os.chmod(path, mode)
    return path


def _sample_36h_payload(location: str = "臺北市") -> dict:
    return {
        "success": "true",
        "records": {
            "location": [
                {
                    "locationName": location,
                    "weatherElement": [
                        {
                            "elementName": "Wx",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "多雲時晴"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "晴時多雲"},
                                },
                            ],
                        },
                        {
                            "elementName": "PoP",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "20"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "10"},
                                },
                            ],
                        },
                        {
                            "elementName": "MinT",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "18"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "17"},
                                },
                            ],
                        },
                        {
                            "elementName": "MaxT",
                            "time": [
                                {
                                    "startTime": "2026-12-02 06:00:00",
                                    "endTime": "2026-12-02 18:00:00",
                                    "parameter": {"parameterName": "24"},
                                },
                                {
                                    "startTime": "2026-12-03 06:00:00",
                                    "endTime": "2026-12-03 18:00:00",
                                    "parameter": {"parameterName": "25"},
                                },
                            ],
                        },
                    ],
                }
            ]
        },
    }


class LlmDirectAgentTest(unittest.TestCase):
    def _make_vertex_client(self, td: str, post_fn):
        key_path = _write_ed25519_key(td)
        return VertexGenerateContentClient(
            mode="cmsgw_relay",
            base_url="http://cmsgw.local:1080",
            client_id="baoserver",
            auth_mode="ed25519",
            ed25519_key_file=key_path,
            location="global",
            model="gemini-3-flash-preview",
            http_post=post_fn,
        )

    def test_vertex_freeform_qa_and_forbidden_models_enforced(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                calls.append((url, json.loads(body.decode("utf-8")), headers, timeout_s, max_bytes))
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": "台北明天氣溫大約18到24度，整體舒適。"}],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            client = self._make_vertex_client(td, fake_post)
            agent = LlmDirectAgent(api="vertex", model="gemini-3-flash-preview", vertex_client=client)
            req = TurnRequest.new(text="台灣最高山是哪一座？", session_id="sid-qa", device_id="bao-01")
            reply = agent.handle(req)
            self.assertEqual(reply.speak_text, "台北明天氣溫大約18到24度，整體舒適。")
            self.assertEqual(reply.commands, [])
            self.assertEqual(reply.session, "continue")
            self.assertEqual(reply.domain, FREEFORM_DOMAIN)
            self.assertEqual(reply.intent, FREEFORM_INTENT)

            # Verify Wave 1A envelope + Vertex functionDeclarations sent cleanly
            sent_env = calls[0][1]
            self.assertEqual(sent_env["model"], "gemini-3-flash-preview")
            self.assertEqual(sent_env["location"], "global")
            sent_decls = sent_env["body"]["tools"][0]["functionDeclarations"]
            decl_names = {d["name"] for d in sent_decls}
            self.assertIn("get_weather", decl_names)
            self.assertIn("set_volume", decl_names)
            self.assertIn("adjust_volume", decl_names)
            self.assertIn("bluetooth_control", decl_names)

            # D-13 forbidden models rejected loudly
            for bad_model in ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.5-flash-preview-tts"):
                with self.assertRaises(AgentError) as ctx:
                    LlmDirectAgent(api="vertex", model=bad_model, vertex_client=client)
                self.assertEqual(ctx.exception.code, "forbidden_model")

            # Also verify gemini-3.1-pro-preview is accepted
            agent_pro = LlmDirectAgent(api="vertex", model="gemini-3.1-pro-preview", vertex_client=client)
            self.assertEqual(agent_pro.model, "gemini-3.1-pro-preview")

    def test_vertex_single_round_weather_tool_call_and_followup_history(self):
        with tempfile.TemporaryDirectory() as td:
            cwa_key = _write_secret(td, "weather.key", "cwa-test-key")
            fixed_now = datetime(2026, 12, 2, 10, 0, tzinfo=TAIPEI_TZ)
            cwa_calls = []

            def fake_cwa_get(url, headers, timeout_s):
                cwa_calls.append((url, headers, timeout_s))
                return 200, json.dumps(_sample_36h_payload("臺北市")).encode("utf-8")

            weather_tool = CwaWeatherTool(
                key_file=cwa_key,
                http_get=fake_cwa_get,
                now_dt=lambda: fixed_now,
            )

            vertex_calls = []

            def fake_vertex_post(url, body, headers, timeout_s, max_bytes):
                del url, headers, timeout_s, max_bytes
                payload = json.loads(body.decode("utf-8"))["body"]
                vertex_calls.append(payload)
                idx = len(vertex_calls)
                if idx == 1:
                    return 200, json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [
                                            {
                                                "functionCall": {
                                                    "name": "get_weather",
                                                    "args": {"location": "台北", "day_offset": 1},
                                                }
                                            }
                                        ],
                                    }
                                }
                            ]
                        }
                    ).encode("utf-8")
                if idx == 2:
                    return 200, json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": "台北明天晴時多雲，氣溫17到25度，降雨機率10%。"}],
                                    }
                                }
                            ]
                        }
                    ).encode("utf-8")
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": "台北後天預估同樣涼爽舒適。"}],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            client = self._make_vertex_client(td, fake_vertex_post)
            agent = LlmDirectAgent(api="vertex", vertex_client=client, weather_tool=weather_tool)
            req1 = TurnRequest.new(text="明天台北天氣", session_id="sid-w1", device_id="bao-01")
            rep1 = agent.handle(req1)
            self.assertEqual(len(cwa_calls), 1)
            self.assertEqual(len(vertex_calls), 2)
            self.assertEqual(rep1.speak_text, "台北明天晴時多雲，氣溫17到25度，降雨機率10%。")
            # Confirm functionResponse carried CWA forecast summary back to Gemini
            fn_resp = vertex_calls[1]["contents"][-1]["parts"][0]["functionResponse"]
            self.assertEqual(fn_resp["name"], "get_weather")
            self.assertEqual(fn_resp["response"]["location"], "臺北市")
            self.assertIn("晴時多雲", fn_resp["response"]["summary"])

            # Follow-up turn passes prior history into Vertex contents
            req2 = TurnRequest.new(
                text="那後天呢",
                session_id="sid-w2",
                device_id="bao-01",
                history=[
                    {"role": "user", "text": "明天台北天氣"},
                    {"role": "agent", "text": rep1.speak_text},
                ],
            )
            rep2 = agent.handle(req2)
            self.assertEqual(rep2.speak_text, "台北後天預估同樣涼爽舒適。")
            self.assertEqual(len(vertex_calls[2]["contents"]), 3)
            self.assertEqual(vertex_calls[2]["contents"][0]["role"], "user")
            self.assertEqual(vertex_calls[2]["contents"][1]["role"], "model")
            self.assertEqual(vertex_calls[2]["contents"][2]["parts"][0]["text"], "那後天呢")

    def test_vertex_device_command_tool_calls_map_to_w1a_carriers(self):
        with tempfile.TemporaryDirectory() as td:
            cases = [
                ("set_volume", {"level": 6}, CommandAction("volume_set", 6), "set_command", "6"),
                ("adjust_volume", {"action": "up"}, CommandAction("volume_up", None), "up_command", None),
                ("adjust_volume", {"action": "down", "steps": 2}, CommandAction("volume_down", 2), "down_command", "2"),
                ("set_mute", {"muted": True}, CommandAction("mute", None), "mute", None),
                ("bluetooth_control", {"action": "open"}, CommandAction("bt_open", None), "open_command", None),
                ("media_control", {"action": "pause"}, CommandAction("pause", None), "pause", None),
            ]
            from baoserver.core.mapper import ReplyMapper

            mapper = ReplyMapper()
            for fn_name, fn_args, want_cmd, want_intent, want_val in cases:
                def fake_post(url, body, headers, timeout_s, max_bytes, _n=fn_name, _a=fn_args):
                    del url, body, headers, timeout_s, max_bytes
                    return 200, json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"functionCall": {"name": _n, "args": _a}}],
                                    }
                                }
                            ]
                        }
                    ).encode("utf-8")

                client = self._make_vertex_client(td, fake_post)
                agent = LlmDirectAgent(api="vertex", vertex_client=client)
                rep = agent.handle(TurnRequest.new(text="執行指令", session_id="sid-cmd"))
                self.assertEqual(rep.commands, [want_cmd])
                mapped = mapper.map_with_meta(rep, sid="sid-cmd", transcript="執行指令")
                self.assertEqual(mapped.intent_protocol["domain"], "general_command")
                self.assertEqual(mapped.intent_protocol["intent"], want_intent)
                if want_val is not None:
                    self.assertEqual(
                        mapped.intent_protocol["slots"]["command_value"][0]["value"],
                        want_val,
                    )

    def test_openai_secondary_adapter_and_strict_errors(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = _write_secret(td, "llm.key", "sk-test-openai-001")
            calls = []

            def fake_openai_post(url, body, headers, timeout_s):
                del timeout_s
                payload = json.loads(body.decode("utf-8"))
                calls.append((url, payload, headers))
                return 200, json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "這是透過 OpenAI 相容介面回答的。",
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            agent = LlmDirectAgent(
                api="openai",
                openai_base_url="https://llm.local/v1",
                openai_api_key_file=key_path,
                openai_model="gpt-mock",
                openai_http_post=fake_openai_post,
            )
            rep = agent.handle(
                TurnRequest.new(
                    text="再說一次",
                    session_id="sid-oa",
                    history=[{"role": "user", "text": "嗨"}, {"role": "agent", "text": "你好"}],
                )
            )
            self.assertEqual(rep.speak_text, "這是透過 OpenAI 相容介面回答的。")
            self.assertEqual(calls[0][0], "https://llm.local/v1/chat/completions")
            self.assertEqual(calls[0][2]["Authorization"], "Bearer sk-test-openai-001")
            self.assertEqual(len(calls[0][1]["messages"]), 4)

            # OpenAI HTTP 502 raises AgentError loudly (no fallback)
            def fail_openai_post(url, body, headers, timeout_s):
                del url, body, headers, timeout_s
                return 502, b"bad gateway"

            agent_err = LlmDirectAgent(
                api="openai",
                openai_base_url="https://llm.local",
                openai_api_key_file=key_path,
                openai_model="gpt-mock",
                openai_http_post=fail_openai_post,
            )
            with self.assertRaises(AgentError) as ctx:
                agent_err.handle(TurnRequest.new(text="你好", session_id="sid-oa-err"))
            self.assertEqual(ctx.exception.code, "http_502")

            # Vertex HTTP 429 raises AgentError loudly (no fallback)
            def fail_vertex_post(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 429, b'{"error":"quota exceeded"}'

            bad_vtx_client = self._make_vertex_client(td, fail_vertex_post)
            bad_vtx = LlmDirectAgent(api="vertex", vertex_client=bad_vtx_client)
            with self.assertRaises(AgentError) as ctx_v:
                bad_vtx.handle(TurnRequest.new(text="你好", session_id="sid-v-err"))
            self.assertEqual(ctx_v.exception.code, "http_429")

    def test_openai_tool_calls_and_weather_disabled_when_key_empty_or_missing(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = _write_secret(td, "rainpc-llm.token", "tok-rainpc-001")
            rules_path = os.path.join(td, "rules.json")
            with open(rules_path, "w", encoding="utf-8") as f:
                json.dump({"business": {}, "utterances": [], "asr_default": {"kind": "none"}}, f)

            # Empty or missing weather.api_key_file omits get_weather cleanly and probe() stays green
            for raw_weather_key in ("", os.path.join(td, "missing-weather.key")):
                cfg = BaoConfig()
                cfg.agent.adapter = "llm_direct"
                cfg.agent.rules_file = rules_path
                cfg.weather.api_key_file = raw_weather_key
                cfg.llm_direct.api = "openai"
                cfg.llm_direct.model = "gemma-4-12b-it"
                cfg.llm_direct.openai_base_url = "http://127.0.0.1:8202"
                cfg.llm_direct.openai_api_key_file = key_path
                cfg.llm_direct.fast_path_rules = True

                built = build_agent(cfg)
                self.assertIsInstance(built, LlmDirectAgent)
                self.assertFalse(built.weather_enabled)
                self.assertEqual(built.openai_model, "gemma-4-12b-it")
                self.assertEqual(built.probe(), (True, None))
                tool_names = [t["function"]["name"] for t in built._openai_tool_definitions()]
                self.assertNotIn("get_weather", tool_names)
                self.assertIn("set_volume", tool_names)

            # Verify OpenAI tool_calls -> W1a CommandAction mapping + http://127.0.0.1:8202 URL join
            calls = []

            def fake_tool_post(url, body, headers, timeout_s):
                del timeout_s
                payload = json.loads(body.decode("utf-8"))
                calls.append((url, payload, headers))
                return 200, json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_vol5",
                                            "type": "function",
                                            "function": {
                                                "name": "set_volume",
                                                "arguments": '{"level":5}',
                                            },
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            agent = LlmDirectAgent(
                api="openai",
                model="gemma-4-12b-it",
                openai_base_url="http://127.0.0.1:8202",
                openai_api_key_file=key_path,
                weather_key_file="",
                fast_path_rules=True,
                rules_path=rules_path,
                openai_http_post=fake_tool_post,
            )
            self.assertEqual(agent.probe(), (True, None))
            rep_tool = agent.handle(TurnRequest.new(text="麻煩幫我把聲音調成五格", session_id="sid-oa-tool"))
            self.assertEqual(rep_tool.commands, [CommandAction("volume_set", 5)])
            self.assertEqual(rep_tool.speak_text, "音量調到五")
            self.assertEqual(calls[0][0], "http://127.0.0.1:8202/v1/chat/completions")
            self.assertEqual(calls[0][1]["model"], "gemma-4-12b-it")
            self.assertNotIn("get_weather", [t["function"]["name"] for t in calls[0][1]["tools"]])

            # fast_path_rules handles deterministic W1a utterances without calling OpenAI
            rep_fast = agent.handle(TurnRequest.new(text="音量調到四", session_id="sid-fast"))
            self.assertEqual(rep_fast.commands, [CommandAction("volume_set", 4)])
            self.assertEqual(len(calls), 1)

            # Missing OpenAI key fails probe() cleanly
            bad_agent = LlmDirectAgent(
                api="openai",
                model="gemma-4-12b-it",
                openai_base_url="http://127.0.0.1:8202",
                openai_api_key_file=os.path.join(td, "missing-llm.token"),
                weather_key_file="",
                rules_path=rules_path,
            )
            ok_bad, err_bad = bad_agent.probe()
            self.assertFalse(ok_bad)
            self.assertIn("missing-llm.token", err_bad or "")

    def test_d2_conversation_manager_slow_filler_replay_and_registry(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = _write_ed25519_key(td)
            cwa_path = _write_secret(td, "weather.key", "cwa-test-key")
            rules_path = os.path.join(td, "rules.json")
            with open(rules_path, "w", encoding="utf-8") as f:
                json.dump({"business": {}, "utterances": [], "asr_default": {"kind": "none"}}, f)

            cfg = BaoConfig()
            cfg.agent.adapter = "llm_direct"
            cfg.agent.rules_file = rules_path
            cfg.cmsgw.base_url = "http://cmsgw.local:1080"
            cfg.cmsgw.ed25519_key_file = key_path
            cfg.weather.api_key_file = cwa_path
            cfg.llm_direct.api = "vertex"
            cfg.llm_direct.model = "gemini-3-flash-preview"
            cfg.llm_direct.location = "global"

            built = build_agent(cfg)
            self.assertIsInstance(built, LlmDirectAgent)
            self.assertEqual(built.probe(), (True, None))

            gate = threading.Event()
            seen_histories = []

            def slow_then_fast_post(url, body, headers, timeout_s, max_bytes):
                del url, headers, timeout_s, max_bytes
                payload = json.loads(body.decode("utf-8"))["body"]
                seen_histories.append(payload["contents"])
                if len(seen_histories) == 1:
                    gate.wait(timeout=2.0)
                    txt = "第一題遲到的詳細回答。"
                else:
                    txt = "第二題延續上下文回答。"
                return 200, json.dumps(
                    {"candidates": [{"content": {"role": "model", "parts": [{"text": txt}]}}]}
                ).encode("utf-8")

            client = self._make_vertex_client(td, slow_then_fast_post)
            agent = LlmDirectAgent(api="vertex", vertex_client=client)
            store = TurnStore()
            conv = ConversationManager(
                final_time_out_ms=1000,
                send_margin_ms=1000,
                late_capture_timeout_s=5.0,
                late_ttl_s=600.0,
            )

            old_agent, old_store, old_conv = nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION
            old_hook, old_deadline = nlu.HOOK, nlu.AGENT_DEADLINE_MS
            old_log = http1.LOG
            http1.LOG = http1.JsonlLog(None)
            try:
                nlu.configure(agent=agent, turn_store=store, conversation=conv, deadline_ms=500)

                # Turn 1 exceeds 500 ms deadline -> immediate filler
                ip1, meta1 = nlu.dispatch_turn(sid="sid-d2-1", source="asr", text="請詳細解釋量子力學", deadline_ms=500)
                self.assertEqual(meta1["turn_status"], "timed_out")
                self.assertTrue(meta1["agent_deadline"])
                self.assertEqual(ip1["domain"], FREEFORM_DOMAIN)
                self.assertEqual(ip1["intent"], FREEFORM_INTENT)
                self.assertEqual(ip1["answer"]["text"], DEFAULT_FILLER_TEXT)

                # Release background LLM turn and wait for late capture
                gate.set()
                late = conv.wait_late_capture(meta1["turn_id"], timeout_s=2.0)
                self.assertIsNotNone(late)
                self.assertEqual(late.status, "ready")

                # Turn 2 triggers replay ("剛剛呢") without calling LLM again
                ip2, meta2 = nlu.dispatch_turn(sid="sid-d2-2", source="asr", text="剛剛呢？")
                self.assertTrue(meta2["replayed"])
                self.assertEqual(meta2["turn_status"], "replay")
                self.assertEqual(ip2["answer"]["text"], "第一題遲到的詳細回答。")
                self.assertEqual(len(seen_histories), 1)

                # Turn 3 receives recorded multi-turn history from ConversationManager
                ip3, meta3 = nlu.dispatch_turn(sid="sid-d2-3", source="asr", text="那再補充一點", deadline_ms=2000)
                self.assertEqual(meta3["turn_status"], "completed")
                self.assertEqual(ip3["answer"]["text"], "第二題延續上下文回答。")
                self.assertEqual(len(seen_histories), 2)
                self.assertEqual(seen_histories[1][0]["parts"][0]["text"], "請詳細解釋量子力學")
                self.assertEqual(seen_histories[1][1]["parts"][0]["text"], "第一題遲到的詳細回答。")
                self.assertEqual(seen_histories[1][2]["parts"][0]["text"], "那再補充一點")
            finally:
                nlu.configure(
                    agent=old_agent,
                    turn_store=old_store,
                    conversation=old_conv,
                    hook=old_hook,
                    deadline_ms=old_deadline,
                )
                http1.LOG = old_log

    def test_taipei_clock_injection_antihallucination_thinking_and_time_fastpath(self):
        with tempfile.TemporaryDirectory() as td:
            calls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                del url, headers, timeout_s, max_bytes
                calls.append(json.loads(body.decode("utf-8")))
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": "不好意思，目前不支援設定鬧鐘功能。"}],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            fixed_dt = datetime(2026, 12, 3, 14, 5, tzinfo=TAIPEI_TZ)
            client = self._make_vertex_client(td, fake_post)
            agent = LlmDirectAgent(
                api="vertex",
                model="gemini-3-flash-preview",
                vertex_client=client,
                weather_key_file="",
                fast_path_rules=True,
                now_fn=lambda: fixed_dt,
            )

            # Time/date/weekday queries hit zero-latency fast-path without calling LLM
            for q, expected_sub in [
                ("現在幾點？", "下午2點零5分"),
                ("现在几点了", "下午2點零5分"),
                ("現在時間", "下午2點零5分"),
                ("今天星期幾？", "星期四"),
                ("今天禮拜幾", "星期四"),
                ("今天幾號？", "2026年12月3日星期四"),
            ]:
                rep_t = agent.handle(TurnRequest.new(text=q, session_id="sid-time"))
                self.assertEqual(rep_t.domain, FREEFORM_DOMAIN, q)
                self.assertEqual(rep_t.intent, FREEFORM_INTENT, q)
                self.assertEqual(rep_t.commands, [], q)
                self.assertIn(expected_sub, rep_t.speak_text, q)
            self.assertEqual(len(calls), 0)

            # Non-time LLM prompt gets Taiwan local time, anti-hallucination prompt, and thinkingLevel=MINIMAL
            rep_alarm = agent.handle(TurnRequest.new(text="設定五點的鬧鐘", session_id="sid-alarm"))
            self.assertIn("不支援", rep_alarm.speak_text)
            self.assertEqual(len(calls), 1)
            sent_body = calls[0]["body"]
            sys_txt = sent_body["systemInstruction"]["parts"][0]["text"]
            self.assertIn("現在台灣時間：2026年12月3日（星期四）14:05", sys_txt)
            self.assertIn("嚴禁呼叫 set_volume", sys_txt)
            self.assertIn("嚴禁假裝已執行不支援的裝置操作", sys_txt)
            self.assertEqual(sent_body["generationConfig"], {"thinkingConfig": {"thinkingLevel": "MINIMAL"}})

            # Explicit thinking_level="off" disables thinkingConfig, thinking_budget=0 sends thinkingBudget
            agent_off = LlmDirectAgent(
                api="vertex",
                model="gemini-3-flash-preview",
                vertex_client=client,
                thinking_level="off",
                now_fn=lambda: fixed_dt,
            )
            self.assertIsNone(agent_off._vertex_generation_config())
            agent_b0 = LlmDirectAgent(
                api="vertex",
                model="gemini-3-flash-preview",
                vertex_client=client,
                thinking_budget=0,
                now_fn=lambda: fixed_dt,
            )
            self.assertEqual(agent_b0._vertex_generation_config(), {"thinkingConfig": {"thinkingBudget": 0}})


if __name__ == "__main__":
    unittest.main()
