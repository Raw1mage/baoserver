"""Offline unit tests for baoserver.agent.cmsai_hook (cmsgw Wave 1B Mode B)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent.cmsai_hook import (
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    FORBIDDEN_OVERRIDE_FIELDS,
    CmsaiHookAgent,
    CmsaiHookError,
)
from baoserver.core.turns import TurnRequest, TurnStore
from baoserver.providers.vertex_transport import build_ed25519_signing_string


def _write_secret(directory: str, name: str, value: str, mode: int = 0o600) -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def _write_ed25519_key(directory: str, name: str = "cmsgw-ed25519.key", mode: int = 0o600):
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(pem)
    os.chmod(path, mode)
    return path, priv, pub


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _hmac_sig_hex(secret: str, raw_body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


class CmsaiHookWave1BTest(unittest.TestCase):
    def test_wave1b_ed25519_sync_200_canonical_commands_and_wait_ms_body(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, pub = _write_ed25519_key(td, mode=0o600)
            calls = []

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                calls.append((method, url, body, headers, timeout_s, max_bytes))
                return (
                    200,
                    json.dumps(
                        {
                            "speak_text": "好的，音量已調到六並暫停播放。",
                            "commands": [
                                {"kind": "volume", "action": "set", "value": 6},
                                {"kind": "playback", "action": "pause"},
                                {"kind": "bluetooth", "action": "connect"},
                            ],
                            "session": "continue",
                        }
                    ).encode("utf-8"),
                    {},
                )

            agent = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080/",
                ed25519_key_file=key_path,
                wait_ms=2500,
                headers={"X-Trace": "wave1b", "Cookie": "session=forbidden"},
                http_request=fake_http,
                epoch_clock=lambda: 1733112233.9,
                nonce_fn=lambda: "nonce-post-001",
            )
            self.assertEqual(agent.auth_mode, DEFAULT_AUTH_MODE)
            self.assertEqual(agent.client_id, DEFAULT_CLIENT_ID)
            self.assertEqual(agent.probe(), (True, None))

            req = TurnRequest.new(
                text="音量調到六然後暫停",
                device_id="bao-01",
                session_id="sid-w1b-1",
                deadline_ms=9000,
                turn_id="turn-w1b-sync-1",
            )
            reply = agent.handle(req)
            self.assertEqual(reply.speak_text, "好的，音量已調到六並暫停播放。")
            self.assertEqual(reply.session, "continue")
            self.assertEqual(
                [(c.name, c.value) for c in reply.commands],
                [("volume_set", 6), ("pause", None), ("bt_connect", None)],
            )

            self.assertEqual(len(calls), 1)
            method, url, body, headers, _, _ = calls[0]
            self.assertEqual(method, "POST")
            self.assertEqual(url, "https://cmsgw.local:1080/api/v2/ext/baoserver/turns")
            self.assertNotIn("?", url)
            self.assertNotIn("cookie", {k.lower() for k in headers})
            self.assertNotIn("Authorization", headers)
            self.assertEqual(headers["X-Trace"], "wave1b")
            self.assertEqual(headers["X-Ext-Client"], "baoserver")
            self.assertEqual(headers["X-Ext-Ts"], "1733112233")
            self.assertEqual(headers["X-Ext-Nonce"], "nonce-post-001")
            self.assertNotIn("=", headers["X-Ext-Sig"])

            # Verify exact Ed25519 signature over canonical string
            canonical = build_ed25519_signing_string(
                "POST",
                "/api/v2/ext/baoserver/turns",
                "1733112233",
                "nonce-post-001",
                body,
            )
            sig_bytes = _b64url_decode(headers["X-Ext-Sig"])
            self.assertEqual(len(sig_bytes), 64)
            pub.verify(sig_bytes, canonical)

            # Flat JSON body with wait_ms inside body (never query string)
            sent = json.loads(body.decode("utf-8"))
            self.assertEqual(sent["turn_id"], "turn-w1b-sync-1")
            self.assertEqual(sent["device"]["id"], "bao-01")
            self.assertEqual(sent["session"]["id"], "sid-w1b-1")
            self.assertEqual(sent["transcript"]["text"], "音量調到六然後暫停")
            self.assertEqual(sent["wait_ms"], 2500)
            self.assertNotIn("reply_to", sent)

            # Also verify configurable /api/v1/hook/{client_id}/turn alias & wait_ms=None omission
            calls.clear()
            agent_alias = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ingress_path_template="/api/v1/hook/{client_id}/turn",
                client_id="bao",
                ed25519_key_file=key_path,
                http_request=fake_http,
            )
            agent_alias.handle(TurnRequest.new(text="hi", turn_id="turn-alias-1"))
            self.assertEqual(calls[0][1], "https://cmsgw.local:1080/api/v1/hook/bao/turn")
            self.assertNotIn("wait_ms", json.loads(calls[0][2].decode("utf-8")))

            # Invalid command kind is rejected cleanly
            def bad_cmd_http(method, url, body, headers, timeout_s, max_bytes):
                del method, url, body, headers, timeout_s, max_bytes
                return 200, json.dumps(
                    {
                        "speak_text": "bad",
                        "commands": [{"kind": "shell", "action": "exec"}],
                        "session": "end_session",
                    }
                ).encode("utf-8")

            agent._http_request = bad_cmd_http
            with self.assertRaises(CmsaiHookError) as ctx_cmd:
                agent.handle(TurnRequest.new(text="hi", turn_id="turn-bad-cmd"))
            self.assertEqual(ctx_cmd.exception.code, "bad_payload")

    def test_wait_ms_validation_and_forbidden_override_fields_guard(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, _pub = _write_ed25519_key(td, mode=0o600)
            called = {"n": 0}

            def fail_if_called(*args, **kwargs):
                called["n"] += 1
                raise AssertionError("HTTP must not be called when preflight guard rejects")

            for bad_wait in (-1, 15001, True, "3000", 2.5):
                with self.assertRaises(CmsaiHookError) as ctx_w:
                    CmsaiHookAgent(
                        base_url="https://cmsgw.local:1080",
                        ed25519_key_file=key_path,
                        wait_ms=bad_wait,  # type: ignore[arg-type]
                        http_request=fail_if_called,
                    )
                self.assertEqual(ctx_w.exception.code, "invalid_config")

            agent = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=key_path,
                wait_ms=0,
                http_request=fail_if_called,
            )

            for idx, field in enumerate(sorted(FORBIDDEN_OVERRIDE_FIELDS)):
                req = TurnRequest.new(text="test", turn_id=f"turn-forb-{idx}")
                with self.assertRaises(CmsaiHookError) as ctx_f:
                    agent.handle(req, extra_fields={field: "override"})
                self.assertEqual(ctx_f.exception.code, "EXT_FIELD_FORBIDDEN")
                self.assertIn(field, str(ctx_f.exception))
            self.assertEqual(called["n"], 0)

    def test_async_202_hmac_callback_binding_idempotent_and_late_arrival(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, _pub = _write_ed25519_key(td, mode=0o600)
            cb_secret_path = _write_secret(td, "callback.secret", "cb-hmac-secret-1", mode=0o600)
            store = TurnStore()
            sent_bodies = []

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                del method, url, headers, timeout_s, max_bytes
                sent_bodies.append(json.loads(body.decode("utf-8")))
                return 202, json.dumps(
                    {
                        "status": "pending",
                        "turn_id": sent_bodies[-1]["turn_id"],
                        "poll_url": f"/api/v2/ext/baoserver/turns/{sent_bodies[-1]['turn_id']}",
                        "effective_wait_ms": 0,
                    }
                ).encode("utf-8")

            agent = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=key_path,
                callback_secret_file=cb_secret_path,
                wait_ms=0,
                store=store,
                http_request=fake_http,
            )
            self.assertEqual(agent.probe(), (True, None))

            req = TurnRequest.new(
                text="幫我查明天的行程",
                device_id="bao-01",
                session_id="sid-async-1",
                deadline_ms=1500,
                turn_id="turn-async-1",
            )

            def _deliver_events():
                time.sleep(0.03)
                # Binding event must return 200 acknowledged without failing TurnStore
                bind_raw = json.dumps(
                    {"kind": "binding", "client_id": "baoserver", "status": "bound"}
                ).encode("utf-8")
                bind_res = agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-1', bind_raw)}"},
                    bind_raw,
                )
                self.assertEqual(bind_res.status, 200)
                self.assertEqual(bind_res.kind, "binding")
                self.assertTrue(bind_res.body.get("acknowledged"))
                self.assertEqual(store.get("turn-async-1").status, "pending")

                time.sleep(0.02)
                reply_raw = json.dumps(
                    {
                        "kind": "reply",
                        "turn_id": "turn-async-1",
                        "payload": {
                            "speak_text": "明天早上十點有例會。",
                            "commands": [{"kind": "volume", "action": "up", "steps": 1}],
                            "session": "continue",
                        },
                    }
                ).encode("utf-8")
                cb = agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-1', reply_raw)}"},
                    reply_raw,
                )
                self.assertEqual(cb.status, 200)
                self.assertEqual(cb.kind, "reply")
                self.assertFalse(cb.duplicate)
                self.assertFalse(cb.late_reply)

            t = threading.Thread(target=_deliver_events, daemon=True)
            t.start()
            reply = agent.handle(req)
            t.join(timeout=2.0)
            self.assertEqual(sent_bodies[0]["wait_ms"], 0)
            self.assertEqual(reply.speak_text, "明天早上十點有例會。")
            self.assertEqual([(c.name, c.value) for c in reply.commands], [("volume_up", 1)])

            # Idempotent duplicate callback using compat alias X-Hook-Signature + uppercase raw hex
            dup_raw = json.dumps(
                {
                    "kind": "reply",
                    "turn_id": "turn-async-1",
                    "payload": {
                        "speak_text": "明天早上十點有例會。",
                        "commands": [],
                        "session": "continue",
                    },
                }
            ).encode("utf-8")
            dup = agent.handle_callback(
                {"X-Hook-Signature": _hmac_sig_hex("cb-hmac-secret-1", dup_raw).upper()},
                dup_raw,
            )
            self.assertEqual(dup.status, 200)
            self.assertTrue(dup.duplicate)

            # Late callback after deadline_exceeded preserves timed_out turn and sets late_reply=True
            req_late = TurnRequest.new(
                text="深度研究一下",
                device_id="bao-01",
                session_id="sid-async-2",
                deadline_ms=30,
                turn_id="turn-late-1",
            )
            with self.assertRaises(CmsaiHookError) as ctx_to:
                agent.handle(req_late)
            self.assertEqual(ctx_to.exception.code, "deadline_exceeded")
            self.assertEqual(store.get("turn-late-1").status, "timed_out")

            late_raw = json.dumps(
                {
                    "kind": "reply",
                    "turn_id": "turn-late-1",
                    "payload": {
                        "speak_text": "研究結果整理好了。",
                        "commands": [],
                        "session": "end_session",
                    },
                }
            ).encode("utf-8")
            late_cb = agent.handle_callback(
                {"X-Ext-Signature": _hmac_sig_hex("cb-hmac-secret-1", late_raw)},
                late_raw,
            )
            self.assertEqual(late_cb.status, 200)
            self.assertTrue(late_cb.late_reply)
            self.assertFalse(late_cb.duplicate)
            rec_done = store.get("turn-late-1")
            self.assertEqual(rec_done.status, "completed")
            self.assertTrue(rec_done.late_reply)
            self.assertEqual(rec_done.reply.speak_text, "研究結果整理好了。")

    def test_callback_hmac_auth_bad_payload_unknown_turn_and_no_reply(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, _pub = _write_ed25519_key(td, mode=0o600)
            cb_secret_path = _write_secret(td, "callback.secret", "cb-hmac-secret-2", mode=0o600)
            store = TurnStore()
            agent = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=key_path,
                callback_secret_file=cb_secret_path,
                store=store,
            )

            sample = b'{"kind":"reply","turn_id":"x"}'
            # 401 missing, Bearer instead of HMAC, malformed hex, wrong HMAC
            self.assertEqual(agent.handle_callback({}, sample).status, 401)
            self.assertEqual(agent.handle_callback({"Authorization": "Bearer cb-hmac-secret-2"}, sample).status, 401)
            self.assertEqual(agent.handle_callback({"X-Ext-Signature": "sha256=not-hex"}, sample).status, 401)
            self.assertEqual(agent.handle_callback({"X-Ext-Signature": "sha256=" + "0" * 64}, sample).status, 401)

            # 400 invalid JSON / unknown kind / bad contract / missing turn_id
            bad_json = b"{not-json"
            self.assertEqual(
                agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', bad_json)}"},
                    bad_json,
                ).status,
                400,
            )
            bad_kind = b'{"kind":"unknown_evt"}'
            self.assertEqual(
                agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', bad_kind)}"},
                    bad_kind,
                ).status,
                400,
            )
            bad_contract = b'{"kind":"reply","turn_id":"t1","payload":{"speak_text":"hi"}}'
            self.assertEqual(
                agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', bad_contract)}"},
                    bad_contract,
                ).status,
                400,
            )
            no_tid = b'{"kind":"reply","payload":{"speak_text":"hi","commands":[],"session":"end_session"}}'
            self.assertEqual(
                agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', no_tid)}"},
                    no_tid,
                ).status,
                400,
            )

            # 404 unknown turn_id
            unknown_raw = json.dumps(
                {
                    "kind": "reply",
                    "turn_id": "unknown-turn-999",
                    "payload": {"speak_text": "hi", "commands": [], "session": "end_session"},
                }
            ).encode("utf-8")
            self.assertEqual(
                agent.handle_callback(
                    {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', unknown_raw)}"},
                    unknown_raw,
                ).status,
                404,
            )

            # EXT_NO_REPLY callback wakes/fails turn cleanly
            req_nr = TurnRequest.new(text="靜默", turn_id="turn-cb-noreply")
            store.create_pending(req_nr, adapter="cmsai_hook")
            nr_raw = json.dumps({"kind": "reply", "turn_id": "turn-cb-noreply", "status": "EXT_NO_REPLY"}).encode("utf-8")
            nr_res = agent.handle_callback(
                {"X-Ext-Signature": f"sha256={_hmac_sig_hex('cb-hmac-secret-2', nr_raw)}"},
                nr_raw,
            )
            self.assertEqual(nr_res.status, 200)
            self.assertEqual(store.get("turn-cb-noreply").status, "failed")
            self.assertEqual(store.get("turn-cb-noreply").error, "EXT_NO_REPLY")

    def test_signed_get_polling_mode_pending_then_completed_and_errors(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, pub = _write_ed25519_key(td, mode=0o600)
            calls = []
            poll_count = {"n": 0}
            nonce_seq = iter(["n-post-1", "n-get-1", "n-get-2"])

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                del timeout_s, max_bytes
                calls.append((method, url, body, headers))
                if method == "POST":
                    return (
                        202,
                        json.dumps(
                            {
                                "status": "pending",
                                "turn_id": "turn-poll-1",
                                "poll_url": "/api/v2/ext/baoserver/turns/turn-poll-1",
                                "effective_wait_ms": 0,
                            }
                        ).encode("utf-8"),
                        {},
                    )
                poll_count["n"] += 1
                if poll_count["n"] == 1:
                    return 200, json.dumps({"turn_id": "turn-poll-1", "status": "pending"}).encode("utf-8"), {}
                return (
                    200,
                    json.dumps(
                        {
                            "turn_id": "turn-poll-1",
                            "status": "completed",
                            "payload": {
                                "speak_text": "藍牙已開啟。",
                                "commands": [{"kind": "bluetooth", "action": "open"}],
                                "session": "end_session",
                            },
                        }
                    ).encode("utf-8"),
                    {},
                )

            agent = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=key_path,
                wait_ms=0,
                enable_polling=True,
                poll_interval_s=0.005,
                headers={"Cookie": "must-strip=1"},
                http_request=fake_http,
                epoch_clock=lambda: 1733113000.0,
                nonce_fn=lambda: next(nonce_seq),
            )
            req = TurnRequest.new(text="打開藍牙", deadline_ms=2000, turn_id="turn-poll-1")
            reply = agent.handle(req)
            self.assertEqual(reply.speak_text, "藍牙已開啟。")
            self.assertEqual([(c.name, c.value) for c in reply.commands], [("bt_open", None)])
            self.assertEqual(poll_count["n"], 2)

            # Verify GET signature uses SHA-256 of empty bytes b"" and strips Cookie
            self.assertEqual(calls[0][0], "POST")
            self.assertEqual(calls[1][0], "GET")
            self.assertEqual(calls[1][1], "https://cmsgw.local:1080/api/v2/ext/baoserver/turns/turn-poll-1")
            self.assertIsNone(calls[1][2])
            get_hdrs = calls[1][3]
            self.assertNotIn("cookie", {k.lower() for k in get_hdrs})
            self.assertEqual(get_hdrs["X-Ext-Nonce"], "n-get-1")
            get_canonical = build_ed25519_signing_string(
                "GET",
                "/api/v2/ext/baoserver/turns/turn-poll-1",
                "1733113000",
                "n-get-1",
                b"",
            )
            pub.verify(_b64url_decode(get_hdrs["X-Ext-Sig"]), get_canonical)

            # Poll returning 404 EXT_TURN_NOT_FOUND
            def poll_404(method, url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                if method == "POST":
                    return 202, json.dumps({"turn_id": "turn-poll-404"}).encode("utf-8"), {}
                return (
                    404,
                    json.dumps({"error": {"code": "EXT_TURN_NOT_FOUND", "message": "turn expired"}}).encode("utf-8"),
                    {},
                )

            agent_404 = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=key_path,
                enable_polling=True,
                poll_interval_s=0.005,
                http_request=poll_404,
            )
            with self.assertRaises(CmsaiHookError) as ctx_404:
                agent_404.handle(TurnRequest.new(text="hi", deadline_ms=500, turn_id="turn-poll-404"))
            self.assertEqual(ctx_404.exception.code, "EXT_TURN_NOT_FOUND")
            self.assertEqual(ctx_404.exception.http_status, 404)

    def test_typed_error_mapping_and_retry_after_and_permission_guards(self):
        with tempfile.TemporaryDirectory() as td:
            bad_key, _priv, _pub = _write_ed25519_key(td, "bad.key", mode=0o644)
            agent_bad_key = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=bad_key,
            )
            with self.assertRaises(CmsaiHookError) as ctx_perm:
                agent_bad_key.handle(TurnRequest.new(text="hi", turn_id="turn-perm-key"))
            self.assertEqual(ctx_perm.exception.code, "key_permission")
            ok_probe, _ = agent_bad_key.probe()
            self.assertFalse(ok_probe)

            good_key, _priv, _pub = _write_ed25519_key(td, "good.key", mode=0o600)
            bad_cb = _write_secret(td, "bad-cb.secret", "cb-sec", mode=0o644)
            agent_bad_cb = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=good_key,
                callback_secret_file=bad_cb,
            )
            with self.assertRaises(CmsaiHookError) as ctx_cb_perm:
                agent_bad_cb.handle_callback({"X-Ext-Signature": "sha256=" + "a" * 64}, b"{}")
            self.assertEqual(ctx_cb_perm.exception.code, "callback_secret_permission")

            cases = [
                (409, "EXT_REQUEST_IN_FLIGHT", {}, None),
                (409, "EXT_TURN_CONFLICT", {}, None),
                (429, "EXT_QUEUE_FULL", {"Retry-After": "12"}, 12.0),
                (429, "EXT_QUOTA_EXCEEDED", {"Retry-After": "7.5"}, 7.5),
                (404, "EXT_SOURCE_UNBOUND", {}, None),
                (404, "EXT_TURN_NOT_FOUND", {}, None),
                (504, "EXT_AGENT_TIMEOUT", {}, None),
            ]
            for idx, (st, ext_code, resp_hdrs, expected_ra) in enumerate(cases):
                def fake_err(method, url, body, headers, timeout_s, max_bytes, _st=st, _ec=ext_code, _rh=resp_hdrs):
                    del method, url, body, headers, timeout_s, max_bytes
                    return _st, json.dumps({"error": {"code": _ec, "message": f"err {_ec}"}}).encode("utf-8"), _rh

                agent_err = CmsaiHookAgent(
                    base_url="https://cmsgw.local:1080",
                    ed25519_key_file=good_key,
                    http_request=fake_err,
                )
                with self.assertRaises(CmsaiHookError) as ctx:
                    agent_err.handle(TurnRequest.new(text="hi", turn_id=f"turn-ext-{idx}"))
                self.assertEqual(ctx.exception.code, ext_code)
                self.assertEqual(ctx.exception.http_status, st)
                if expected_ra is not None:
                    self.assertEqual(ctx.exception.retry_after, expected_ra)

            # EXT_NO_REPLY turn state on 200
            def fake_no_reply(method, url, body, headers, timeout_s, max_bytes):
                del method, url, body, headers, timeout_s, max_bytes
                return 200, json.dumps({"turn_id": "turn-noreply-200", "status": "EXT_NO_REPLY"}).encode("utf-8"), {}

            agent_nr = CmsaiHookAgent(
                base_url="https://cmsgw.local:1080",
                ed25519_key_file=good_key,
                http_request=fake_no_reply,
            )
            with self.assertRaises(CmsaiHookError) as ctx_nr:
                agent_nr.handle(TurnRequest.new(text="hi", turn_id="turn-noreply-200"))
            self.assertEqual(ctx_nr.exception.code, "EXT_NO_REPLY")

    def test_explicit_legacy_bearer_mode_and_token_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            good_tok = _write_secret(td, "good.token", "secret-hook-tok-999", mode=0o600)
            for code in (400, 403, 502):
                def fake_err(method, url, body, headers, timeout_s, max_bytes, st=code):
                    del method, url, body, timeout_s, max_bytes
                    self.assertEqual(headers["Authorization"], "Bearer secret-hook-tok-999")
                    return st, b"gateway rejected bearer secret-hook-tok-999", {}

                agent_err = CmsaiHookAgent(
                    ingress_url="https://cmsgw.local:8443/api/v1/hook/bao/turn",
                    auth_mode="bearer",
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
