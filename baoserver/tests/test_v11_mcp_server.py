"""Tests for Streamable HTTP /portal/mcp, strict Web-vs-MCP auth isolation, and scoped MCP tools (W2)."""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import threading
import unittest
from types import SimpleNamespace

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.providers.media.playlist_ingest import PlaylistIngestResult
from baoserver.portal.http_server import serve_portal
from baoserver.portal.mcp_server import McpServer
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-v11-w2-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _FakeMqttBroker:
    def __init__(self, online_devids: set[str]) -> None:
        self.online = set(online_devids)
        self.pushes: list[tuple[str, str, str, dict]] = []

    def is_device_online(self, devid: str) -> bool:
        return devid in self.online

    def is_device_subscribed(self, devid: str) -> bool:
        return devid in self.online

    def is_listening(self) -> bool:
        return True

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        self.pushes.append((devid, domain, intent, dict(data)))
        return {"message_id": f"msg-{len(self.pushes)}", "qos": 1}

    def close(self) -> None:
        pass


class _FakePlaylistIngestor:
    def ingest(self, source: str, *, blocked_check=None, max_items=None):
        del blocked_check, max_items
        tr = MediaTrack(video_id="dQw4w9WgXcQ", title=f"Imported {source}", author="Chan", length_seconds=95)
        return PlaylistIngestResult(source_kind="video", title="Imported Video", tracks=[tr])


class _FakeVoiceBroker:
    def __init__(self) -> None:
        self.acquired: list[tuple[str, str, str]] = []
        self.released_sessions: list[tuple[str, str]] = []
        self.wait_auth_results: list[bool] = []

    def acquire_lease(self, *, agent_ctx, devid: str, session_id: str, force: bool = False) -> dict:
        self.acquired.append((agent_ctx.agent_id, devid, session_id))
        return {"leased": True, "devid": devid, "agent_id": agent_ctx.agent_id, "force": force}

    def release_lease(self, *, agent_ctx, devid: str, session_id: str) -> dict:
        return {"released": True, "devid": devid, "agent_id": agent_ctx.agent_id, "session_id": session_id}

    def wait_turn(self, *, agent_ctx, session_id: str, devid: str | None, timeout_seconds: int, auth_check_fn) -> dict:
        live_ctx = auth_check_fn()
        self.wait_auth_results.append(live_ctx is not None)
        if live_ctx is None:
            return {"status": "revoked", "turn": None}
        return {"status": "turn", "turn": {"turn_id": "turn-123", "devid": devid or agent_ctx.allowed_devids[0], "transcript": "播放音樂"}, "timeout_clamped": timeout_seconds}

    def reply_turn(self, *, agent_ctx, turn_id: str, text: str, play_url=None, action=None) -> dict:
        return {"ok": True, "turn_id": turn_id, "text": text, "play_url": play_url, "action": action, "agent_id": agent_ctx.agent_id}

    def release_for_session(self, *, session_id: str, agent_id: str) -> int:
        self.released_sessions.append((session_id, agent_id))
        return 1


class V11McpServerTests(unittest.TestCase):
    def _build_env(self, td: str):
        cfg = BaoConfig()
        cfg.portal.enabled = True
        cfg.portal.allow_insecure_http_dev = True
        cfg.portal.db_path = os.path.join(td, "portal.db")
        rt = PortalRuntime(cfg, master_key=b"\x22" * 32)
        rt.set_mqtt_broker(_FakeMqttBroker({"dev-a1", "dev-a2"}))
        rt.playlist_ingestor = _FakePlaylistIngestor()  # type: ignore[attr-defined]
        rt.mcp_server = McpServer(rt, keepalive_s=0.04, max_keepalive_ticks=2)

        alice = rt.auth.create_user("alice", "AlicePass!123", role="owner")
        bob = rt.auth.create_user("bob", "BobPassword!123", role="member")

        rt.registry.bind_device("dev-a1", user_id=alice.user_id)
        rt.registry.bind_device("dev-a2", user_id=alice.user_id)
        rt.registry.bind_device("dev-b1", user_id=bob.user_id)

        raw_sid, sess = rt.sessions.create_session(alice.user_id)
        rt.agents.require_reauth(sess, password="AlicePass!123")

        issued_locked = rt.agents.create_agent(
            alice.user_id,
            display_name="Alice OpenCode",
            devids=["dev-a1"],
            device_locked=True,
            scopes=["read", "control", "media", "alarms", "voice_takeover"],
        )
        issued_readonly = rt.agents.create_agent(
            alice.user_id,
            display_name="Alice ReadOnly",
            devids=["dev-a1", "dev-a2"],
            device_locked=True,
            scopes=["read"],
        )
        _raw_bob_sid, bob_sess = rt.sessions.create_session(bob.user_id)
        rt.agents.require_reauth(bob_sess, password="BobPassword!123")
        issued_bob = rt.agents.create_agent(bob.user_id, display_name="Bob Agent", devids=["dev-b1"], device_locked=True)

        return rt, PortalRouter(rt), alice, bob, raw_sid, issued_locked, issued_readonly, issued_bob

    def _rpc(self, router: PortalRouter, token: str, method: str, params=None, *, req_id=1, session_id: str | None = None):
        hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        if session_id:
            hdrs["Mcp-Session-Id"] = session_id
        payload = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params is not None:
            payload["params"] = params
        resp = router.handle("POST", "/portal/mcp", hdrs, json.dumps(payload).encode("utf-8"))
        body = json.loads(resp.body.decode("utf-8")) if resp.body else None
        return resp, body

    def test_tv3_web_vs_mcp_auth_isolation_and_tv4_tokenless_skill(self) -> None:
        td = _scratch_dir("tv3-tv4")
        try:
            rt, router, _alice, _bob, raw_sid, issued_a1, _ro, _ibob = self._build_env(td)
            try:
                # TV-3: /portal/mcp rejects Cookie, ?token=, missing/bad Bearer with 401 MCP_AUTH_BEARER_REQUIRED
                r_no = router.handle("POST", "/portal/mcp", {}, b"{}")
                self.assertEqual(r_no.status, 401)
                self.assertEqual(json.loads(r_no.body)["error"]["code"], "MCP_AUTH_BEARER_REQUIRED")

                r_cookie = router.handle(
                    "POST",
                    "/portal/mcp",
                    {"Authorization": f"Bearer {issued_a1.token}", "Cookie": f"bao_sid={raw_sid}"},
                    b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                )
                self.assertEqual(r_cookie.status, 401)
                self.assertEqual(json.loads(r_cookie.body)["error"]["code"], "MCP_AUTH_BEARER_REQUIRED")

                r_query = router.handle(
                    "POST",
                    f"/portal/mcp?token={issued_a1.token}",
                    {"Authorization": f"Bearer {issued_a1.token}"},
                    b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                )
                self.assertEqual(r_query.status, 401)
                self.assertEqual(json.loads(r_query.body)["error"]["code"], "MCP_AUTH_BEARER_REQUIRED")

                # TV-3: Web UI & API routes reject Authorization: Bearer with 401 WEB_AUTH_BEARER_FORBIDDEN
                r_web_ui = router.handle(
                    "GET",
                    "/portal/",
                    {"Authorization": f"Bearer {issued_a1.token}", "Cookie": f"bao_sid={raw_sid}"},
                )
                self.assertEqual(r_web_ui.status, 401)
                self.assertEqual(json.loads(r_web_ui.body)["error"]["code"], "WEB_AUTH_BEARER_FORBIDDEN")

                r_web_api = router.handle(
                    "GET",
                    "/api/portal/devices",
                    {"Authorization": f"Bearer {issued_a1.token}"},
                )
                self.assertEqual(r_web_api.status, 401)
                self.assertEqual(json.loads(r_web_api.body)["error"]["code"], "WEB_AUTH_BEARER_FORBIDDEN")

                # TV-4: Public unauthenticated /portal/mcp/skill/onboarding returns 200 without real tokens
                r_skill = router.handle("GET", "/portal/mcp/skill/onboarding", {"Host": "box.example.com"})
                self.assertEqual(r_skill.status, 200)
                skill_md = r_skill.body.decode("utf-8")
                self.assertIn("<YOUR_PORTAL_ISSUED_TOKEN>", skill_md)
                self.assertIn("https://box.example.com/portal/mcp", skill_md)
                self.assertIsNone(re.search(r"Bearer\s+bao_|\bbao_[A-Za-z0-9_-]{32,}", skill_md))
                self.assertNotIn(issued_a1.token, skill_md)

                # TV-4: MCP resource baoserver://skill/onboarding
                r_init, init_body = self._rpc(router, issued_a1.token, "initialize", {"protocolVersion": "2025-03-26"})
                self.assertEqual(r_init.status, 200)
                sid = r_init.headers["Mcp-Session-Id"]
                self.assertEqual(init_body["result"]["protocolVersion"], "2025-03-26")

                r_res_list, res_list = self._rpc(router, issued_a1.token, "resources/list", session_id=sid)
                self.assertEqual(r_res_list.status, 200)
                self.assertEqual(res_list["result"]["resources"][0]["uri"], "baoserver://skill/onboarding")

                r_res_read, res_read = self._rpc(router, issued_a1.token, "resources/read", {"uri": "baoserver://skill/onboarding"}, session_id=sid)
                self.assertEqual(r_res_read.status, 200)
                res_text = res_read["result"]["contents"][0]["text"]
                self.assertIn("<YOUR_PORTAL_ISSUED_TOKEN>", res_text)
                self.assertIsNone(re.search(r"Bearer\s+bao_|\bbao_[A-Za-z0-9_-]{32,}", res_text))
                self.assertNotIn(issued_a1.token, res_text)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv5_scope_device_lock_tools_crud_and_voice_broker_hooks(self) -> None:
        td = _scratch_dir("tv5-tools")
        try:
            rt, router, _alice, _bob, _sid_cookie, issued_a1, issued_ro, issued_bob = self._build_env(td)
            try:
                r_init, _ = self._rpc(router, issued_a1.token, "initialize", {"protocolVersion": "2025-03-26"})
                sid_a1 = r_init.headers["Mcp-Session-Id"]
                r_notif, _ = self._rpc(router, issued_a1.token, "notifications/initialized", req_id=None, session_id=sid_a1)
                self.assertEqual(r_notif.status, 202)

                r_ro_init, _ = self._rpc(router, issued_ro.token, "initialize")
                sid_ro = r_ro_init.headers["Mcp-Session-Id"]

                # Session tenant isolation: Bob cannot reuse Alice's Mcp-Session-Id
                r_bob_init, _ = self._rpc(router, issued_bob.token, "initialize")
                self.assertEqual(r_bob_init.status, 200)
                r_hijack, _ = self._rpc(router, issued_bob.token, "ping", session_id=sid_a1)
                self.assertEqual(r_hijack.status, 403)

                # bao_list_devices respects device_locked=True -> only dev-a1
                _, dev_list = self._rpc(router, issued_a1.token, "tools/call", {"name": "bao_list_devices", "arguments": {}}, session_id=sid_a1)
                self.assertEqual([d["devid"] for d in dev_list["result"]["structuredContent"]["devices"]], ["dev-a1"])

                # TV-5: locked agent targeting dev-a2 or cross-tenant dev-b1 -> -32003
                _, locked_err = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_update_device_settings", "arguments": {"devid": "dev-a2", "updates": {"nickname": "Nope"}}},
                    session_id=sid_a1,
                )
                self.assertEqual(locked_err["error"]["code"], -32003)

                _, xtenant_err = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_get_device_settings", "arguments": {"devid": "dev-b1"}},
                    session_id=sid_a1,
                )
                self.assertEqual(xtenant_err["error"]["code"], -32003)

                # Read-only agent cannot mutate or broadcast -> -32003
                _, ro_err = self._rpc(
                    router,
                    issued_ro.token,
                    "tools/call",
                    {"name": "bao_tts_broadcast", "arguments": {"devid": "dev-a1", "text": "Hello"}},
                    session_id=sid_ro,
                )
                self.assertEqual(ro_err["error"]["code"], -32003)

                # bao_update_device_settings + dnd_config MQTT push
                _, upd = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_update_device_settings", "arguments": {"devid": "dev-a1", "updates": {"nickname": "MCP客廳", "dnd_config": {"enabled": True, "start": "23:00", "end": "07:00"}}}},
                    session_id=sid_a1,
                )
                self.assertEqual(upd["result"]["structuredContent"]["settings"]["nickname"], "MCP客廳")
                self.assertTrue(upd["result"]["structuredContent"]["mqtt_push"]["pushed"])

                # bao_manage_playlists CRUD + import_url + bao_control_playback
                _, pl_c = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_manage_playlists", "arguments": {"action": "create", "name": "睡前故事"}},
                    session_id=sid_a1,
                )
                pid = pl_c["result"]["structuredContent"]["playlist"]["playlist_id"]
                _, pl_imp = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_manage_playlists", "arguments": {"action": "import_url", "playlist_id": pid, "source": "https://youtu.be/dQw4w9WgXcQ"}},
                    session_id=sid_a1,
                )
                self.assertEqual(pl_imp["result"]["structuredContent"]["added_count"], 1)

                _, pb_play = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_control_playback", "arguments": {"devid": "dev-a1", "action": "play_playlist", "playlist_id": pid}},
                    session_id=sid_a1,
                )
                self.assertTrue(pb_play["result"]["structuredContent"]["mqtt_push"]["pushed"])
                _, pb_mode = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_control_playback", "arguments": {"devid": "dev-a1", "action": "play_mode", "play_mode": "repeat_one"}},
                    session_id=sid_a1,
                )
                self.assertEqual(pb_mode["result"]["structuredContent"]["playback"]["play_mode"], "repeat_one")

                # bao_manage_alarms + bao_tts_broadcast
                _, al_c = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_manage_alarms", "arguments": {"devid": "dev-a1", "action": "create", "time_hhmm": "07:30", "label": "起床"}},
                    session_id=sid_a1,
                )
                aid = al_c["result"]["structuredContent"]["alarm"]["alarm_id"]
                _, al_d = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_manage_alarms", "arguments": {"devid": "dev-a1", "action": "delete", "alarm_id": aid}},
                    session_id=sid_a1,
                )
                self.assertTrue(al_d["result"]["structuredContent"]["deleted"])

                _, tts_r = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_tts_broadcast", "arguments": {"devid": "dev-a1", "text": "MCP 測試廣播"}},
                    session_id=sid_a1,
                )
                self.assertTrue(tts_r["result"]["structuredContent"]["delivery"]["message_id"].startswith("msg-"))

                # When voice_broker is detached, voice tools fail deterministically (-32006)
                rt.voice_broker = None
                _, no_vb = self._rpc(
                    router,
                    issued_a1.token,
                    "tools/call",
                    {"name": "bao_acquire_voice_lease", "arguments": {"devid": "dev-a1"}},
                    session_id=sid_a1,
                )
                self.assertEqual(no_vb["error"]["code"], -32006)

                # Attach fake Wave-3 voice_broker hook and verify acquire, wait auth re-check, reply, and DELETE teardown
                rt.voice_broker = _FakeVoiceBroker()
                _, acq = self._rpc(router, issued_a1.token, "tools/call", {"name": "bao_acquire_voice_lease", "arguments": {"devid": "dev-a1"}}, session_id=sid_a1)
                self.assertTrue(acq["result"]["structuredContent"]["leased"])

                _, wait_ok = self._rpc(router, issued_a1.token, "tools/call", {"name": "bao_wait_voice_turn", "arguments": {"timeout_seconds": 999}}, session_id=sid_a1)
                self.assertEqual(wait_ok["result"]["structuredContent"]["timeout_clamped"], 55)
                self.assertEqual(rt.voice_broker.wait_auth_results[-1], True)

                _, rep = self._rpc(router, issued_a1.token, "tools/call", {"name": "bao_reply_voice_turn", "arguments": {"turn_id": "turn-123", "text": "收到"}}, session_id=sid_a1)
                self.assertEqual(rep["result"]["structuredContent"]["text"], "收到")

                r_del = router.handle("DELETE", "/portal/mcp", {"Authorization": f"Bearer {issued_a1.token}", "Mcp-Session-Id": sid_a1})
                self.assertEqual(r_del.status, 200)
                self.assertIn((sid_a1, issued_a1.agent["agent_id"]), rt.voice_broker.released_sessions)

                # Terminated session returns 404
                r_after, _ = self._rpc(router, issued_a1.token, "ping", session_id=sid_a1)
                self.assertEqual(r_after.status, 404)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_live_http_sse_keepalive_last_event_id_replay_and_web_isolation(self) -> None:
        td = _scratch_dir("http-sse")
        try:
            rt, _router, _alice, _bob, raw_sid, issued_a1, _ro, _ibob = self._build_env(td)
            srv = serve_portal("127.0.0.1", 0, rt)
            port = srv.server_address[1]
            try:
                # 1. Live HTTP Web-vs-MCP Bearer rejection on http_server
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/portal/", headers={"Authorization": f"Bearer {issued_a1.token}", "Cookie": f"bao_sid={raw_sid}"})
                resp_web = conn.getresponse()
                raw_web = resp_web.read()
                self.assertEqual(resp_web.status, 401)
                self.assertEqual(json.loads(raw_web)["error"]["code"], "WEB_AUTH_BEARER_FORBIDDEN")
                conn.close()

                # 2. Initialize MCP session over real HTTP
                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn2.request(
                    "POST",
                    "/portal/mcp",
                    body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                    headers={"Authorization": f"Bearer {issued_a1.token}", "Content-Type": "application/json"},
                )
                resp_init = conn2.getresponse()
                _ = resp_init.read()
                self.assertEqual(resp_init.status, 200)
                sid = resp_init.getheader("Mcp-Session-Id")
                self.assertTrue(sid)
                conn2.close()

                # 3. Push 2 events then GET /portal/mcp with Last-Event-ID: 1 -> replays id=2 + keepalives over HTTP SSE
                rt.mcp_server.push_session_event(sid, "voice_turn", {"seq": 1})
                rt.mcp_server.push_session_event(sid, "voice_turn", {"seq": 2})

                conn3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn3.request(
                    "GET",
                    "/portal/mcp",
                    headers={"Authorization": f"Bearer {issued_a1.token}", "Mcp-Session-Id": sid, "Last-Event-ID": "1"},
                )
                resp_sse = conn3.getresponse()
                self.assertEqual(resp_sse.status, 200)
                self.assertTrue(resp_sse.getheader("Content-Type", "").startswith("text/event-stream"))
                self.assertEqual(resp_sse.getheader("X-Accel-Buffering"), "no")
                sse_text = resp_sse.read().decode("utf-8")
                conn3.close()

                self.assertNotIn('"seq": 1', sse_text)
                self.assertIn("id: 2\nevent: voice_turn", sse_text)
                self.assertIn('"seq": 2', sse_text)
                self.assertIn(": keepalive", sse_text)
            finally:
                srv.shutdown()
                srv.server_close()
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)
