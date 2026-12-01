"""Offline unit tests for baoserver.agent.cmsai_hook (P5.2)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest

from baoserver.agent.cmsai_hook import CmsaiHookAgent, CmsaiHookError
from baoserver.core.turns import TurnRequest, TurnStore


def _write_token(directory: str, name: str, value: str, mode: int = 0o600) -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


class CmsaiHookAgentTest(unittest.TestCase):
    def test_sync_wait_200_roundtrip_with_commands(self):
        with tempfile.TemporaryDirectory() as td:
            tok = _write_token(td, "cmsgw.token", "cmsgw-sync-tok-1")
            calls = []

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                calls.append((method, url, body, headers, timeout_s, max_bytes))
                return 200, json.dumps(
                    {
                        "turn_id": "turn-sync-1",
                        "payload": {
                            "speak_text": "好的，幫你把音量調到五。",
                            "commands": [{"name": "volume_set", "value": 5}],
                            "session": "continue",
                        },
                    }
                ).encode("utf-8")

            agent = CmsaiHookAgent(
                ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                token_file=tok,
                reply_to="http://192.168.50.12:8121/agent/reply",
                sync_wait_ms=2500,
                http_request=fake_http,
            )
            req = TurnRequest.new(
                text="音量調到五",
                device_id="bao-01",
                session_id="sid-1",
                deadline_ms=9000,
                turn_id="turn-sync-1",
            )
            reply = agent.handle(req)
            self.assertEqual(reply.speak_text, "好的，幫你把音量調到五。")
            self.assertEqual(len(reply.commands), 1)
            self.assertEqual(reply.commands[0].name, "volume_set")
            self.assertEqual(reply.commands[0].value, 5)
            self.assertEqual(reply.session, "continue")

            self.assertEqual(len(calls), 1)
            method, url, body, headers, _, _ = calls[0]
            self.assertEqual(method, "POST")
            self.assertEqual(url, "https://cmsgw.local:8443/api/v1/hook/bao/turn?wait=2500")
            self.assertEqual(headers["Authorization"], "Bearer cmsgw-sync-tok-1")
            sent = json.loads(body.decode("utf-8"))
            self.assertEqual(sent["turn_id"], "turn-sync-1")
            self.assertEqual(sent["reply_to"], "http://192.168.50.12:8121/agent/reply")

            rec = agent.store.get("turn-sync-1")
            self.assertIsNotNone(rec)
            self.assertEqual(rec.status, "completed")
            self.assertFalse(rec.late_reply)

    def test_async_202_callback_correlation_idempotent_and_late_arrival(self):
        with tempfile.TemporaryDirectory() as td:
            in_tok = _write_token(td, "cmsgw.token", "ingress-tok-1")
            cb_tok = _write_token(td, "callback.token", "cb-secret-1")
            store = TurnStore()

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                del method, url, body, headers, timeout_s, max_bytes
                return 202, json.dumps({"accepted": True, "turn_id": "turn-async-1"}).encode("utf-8")

            agent = CmsaiHookAgent(
                ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                token_file=in_tok,
                callback_token_file=cb_tok,
                store=store,
                http_request=fake_http,
            )

            req = TurnRequest.new(
                text="幫我查明天的行程",
                device_id="bao-01",
                session_id="sid-async-1",
                deadline_ms=1500,
                turn_id="turn-async-1",
            )

            def _deliver_cb():
                time.sleep(0.05)
                cb = agent.handle_callback(
                    {"Authorization": "Bearer cb-secret-1"},
                    {
                        "turn_id": "turn-async-1",
                        "reply": {
                            "speak_text": "明天早上十點有例會。",
                            "commands": [],
                            "session": "continue",
                        },
                    },
                )
                self.assertEqual(cb.status, 200)
                self.assertFalse(cb.duplicate)
                self.assertFalse(cb.late_reply)

            t = threading.Thread(target=_deliver_cb, daemon=True)
            t.start()
            reply = agent.handle(req)
            t.join(timeout=2.0)
            self.assertEqual(reply.speak_text, "明天早上十點有例會。")

            # Idempotent duplicate callback
            dup = agent.handle_callback(
                {"authorization": "Bearer cb-secret-1"},
                json.dumps(
                    {
                        "turn_id": "turn-async-1",
                        "payload": {
                            "speak_text": "明天早上十點有例會。",
                            "commands": [],
                            "session": "continue",
                        },
                    }
                ),
            )
            self.assertEqual(dup.status, 200)
            self.assertTrue(dup.duplicate)

            # Late callback after deadline_exceeded preserves pending turn and marks late_reply=True
            req_late = TurnRequest.new(
                text="深度研究一下",
                device_id="bao-01",
                session_id="sid-async-2",
                deadline_ms=30,
                turn_id="turn-late-1",
            )

            def fake_http_late(method, url, body, headers, timeout_s, max_bytes):
                del method, url, body, headers, timeout_s, max_bytes
                return 202, json.dumps({"turn_id": "turn-late-1"}).encode("utf-8")

            agent._http_request = fake_http_late
            with self.assertRaises(CmsaiHookError) as ctx_to:
                agent.handle(req_late)
            self.assertEqual(ctx_to.exception.code, "deadline_exceeded")

            rec_to = store.get("turn-late-1")
            self.assertIsNotNone(rec_to)
            self.assertEqual(rec_to.status, "timed_out")

            late_cb = agent.handle_callback(
                {"Authorization": "Bearer cb-secret-1"},
                json.dumps(
                    {
                        "turn_id": "turn-late-1",
                        "payload": {
                            "speak_text": "研究結果整理好了。",
                            "commands": [],
                            "session": "end_session",
                        },
                    }
                ).encode("utf-8"),
            )
            self.assertEqual(late_cb.status, 200)
            self.assertTrue(late_cb.late_reply)
            self.assertFalse(late_cb.duplicate)
            rec_done = store.get("turn-late-1")
            self.assertEqual(rec_done.status, "completed")
            self.assertTrue(rec_done.late_reply)
            self.assertEqual(rec_done.reply.speak_text, "研究結果整理好了。")

    def test_callback_auth_bad_payload_and_unknown_turn_id(self):
        with tempfile.TemporaryDirectory() as td:
            in_tok = _write_token(td, "cmsgw.token", "ingress-tok-2")
            cb_tok = _write_token(td, "callback.token", "cb-secret-2")
            agent = CmsaiHookAgent(
                ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                token_file=in_tok,
                callback_token_file=cb_tok,
            )

            # 401 missing/wrong auth
            r_no_auth = agent.handle_callback({}, {"turn_id": "x"})
            self.assertEqual(r_no_auth.status, 401)
            r_bad_auth = agent.handle_callback({"Authorization": "Bearer wrong"}, {"turn_id": "x"})
            self.assertEqual(r_bad_auth.status, 401)

            # 400 invalid JSON / missing contract fields / missing turn_id
            r_bad_json = agent.handle_callback({"Authorization": "Bearer cb-secret-2"}, b"{not-json")
            self.assertEqual(r_bad_json.status, 400)
            r_bad_contract = agent.handle_callback(
                {"Authorization": "Bearer cb-secret-2"},
                {"turn_id": "t1", "payload": {"speak_text": "hi"}},
            )
            self.assertEqual(r_bad_contract.status, 400)
            r_no_tid = agent.handle_callback(
                {"Authorization": "Bearer cb-secret-2"},
                {"speak_text": "hi", "commands": [], "session": "end_session"},
            )
            self.assertEqual(r_no_tid.status, 400)

            # 404 unknown turn_id
            r_404 = agent.handle_callback(
                {"Authorization": "Bearer cb-secret-2"},
                {
                    "turn_id": "unknown-turn-999",
                    "payload": {"speak_text": "hi", "commands": [], "session": "end_session"},
                },
            )
            self.assertEqual(r_404.status, 404)

    def test_optional_polling_mode_pending_then_completed(self):
        with tempfile.TemporaryDirectory() as td:
            tok = _write_token(td, "cmsgw.token", "poll-tok-1")
            calls = []
            poll_count = {"n": 0}

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                del body, timeout_s, max_bytes
                calls.append((method, url, headers["Authorization"]))
                if method == "POST":
                    return 202, json.dumps({"turn_id": "turn-poll-1"}).encode("utf-8")
                poll_count["n"] += 1
                if poll_count["n"] == 1:
                    return 200, json.dumps({"turn_id": "turn-poll-1", "status": "pending"}).encode("utf-8")
                return 200, json.dumps(
                    {
                        "turn_id": "turn-poll-1",
                        "status": "completed",
                        "payload": {
                            "speak_text": "輪詢成功取得回覆。",
                            "commands": [],
                            "session": "end_session",
                        },
                    }
                ).encode("utf-8")

            agent = CmsaiHookAgent(
                ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                token_file=tok,
                poll_url_template="{base_url}/api/v1/hook/bao/turns/{turn_id}",
                poll_interval_s=0.01,
                http_request=fake_http,
            )
            req = TurnRequest.new(text="測試輪詢", deadline_ms=2000, turn_id="turn-poll-1")
            reply = agent.handle(req)
            self.assertEqual(reply.speak_text, "輪詢成功取得回覆。")
            self.assertEqual(poll_count["n"], 2)
            self.assertEqual(calls[0][0], "POST")
            self.assertEqual(calls[1][0], "GET")
            self.assertEqual(calls[1][1], "https://cmsgw.local:8443/api/v1/hook/bao/turns/turn-poll-1")

    def test_secret_permission_guard_redaction_and_strict_http_errors(self):
        with tempfile.TemporaryDirectory() as td:
            bad_tok = _write_token(td, "bad.token", "secret-hook-tok", mode=0o644)
            agent_bad = CmsaiHookAgent(
                ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                token_file=bad_tok,
            )
            req = TurnRequest.new(text="你好", turn_id="turn-perm-1")
            with self.assertRaises(CmsaiHookError) as ctx_perm:
                agent_bad.handle(req)
            self.assertEqual(ctx_perm.exception.code, "token_permission")

            good_tok = _write_token(td, "good.token", "secret-hook-tok-999", mode=0o600)
            for code in (400, 403, 502):
                def fake_err(method, url, body, headers, timeout_s, max_bytes, st=code):
                    del method, url, body, headers, timeout_s, max_bytes
                    return st, b"gateway rejected bearer secret-hook-tok-999"

                agent_err = CmsaiHookAgent(
                    ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                    token_file=good_tok,
                    http_request=fake_err,
                )
                with self.assertRaises(CmsaiHookError) as ctx_http:
                    agent_err.handle(TurnRequest.new(text="你好", turn_id=f"turn-err-{code}"))
                self.assertEqual(ctx_http.exception.code, f"http_{code}")
                self.assertEqual(ctx_http.exception.http_status, code)
                self.assertNotIn("secret-hook-tok-999", str(ctx_http.exception))
                self.assertIn("<REDACTED>", str(ctx_http.exception))


if __name__ == "__main__":
    unittest.main()
