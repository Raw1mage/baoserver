"""Tests for VoiceBridgePort, VoiceBridgeBroker, LLM dispatch fallback & Deck badge (W3 / TV-6)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import unittest
from types import SimpleNamespace

from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig
from baoserver.core.turns import TurnRequest
from baoserver.core.voice_bridge import VoiceBridgePort
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-v11-w3-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class V11VoiceBridgeTests(unittest.TestCase):
    def _build_env(self, td: str):
        cfg = BaoConfig()
        cfg.portal.enabled = True
        cfg.portal.allow_insecure_http_dev = True
        cfg.portal.db_path = os.path.join(td, "portal.db")
        rt = PortalRuntime(cfg, master_key=b"\x33" * 32)

        alice = rt.auth.create_user("alice", "AlicePass!123", role="owner")
        bob = rt.auth.create_user("bob", "BobPassword!123", role="member")
        rt.registry.bind_device("dev-a1", user_id=alice.user_id)
        rt.registry.bind_device("dev-b1", user_id=bob.user_id)

        raw_sid_a, sess_a = rt.sessions.create_session(alice.user_id)
        rt.agents.require_reauth(sess_a, password="AlicePass!123")
        issued_a1 = rt.agents.create_agent(alice.user_id, display_name="Alice OpenCode", devids=["dev-a1"], device_locked=True)
        issued_a2 = rt.agents.create_agent(alice.user_id, display_name="Alice Claude", devids=["dev-a1"], device_locked=True)

        _raw_b, sess_b = rt.sessions.create_session(bob.user_id)
        rt.agents.require_reauth(sess_b, password="BobPassword!123")
        issued_b1 = rt.agents.create_agent(bob.user_id, display_name="Bob Agent", devids=["dev-b1"], device_locked=True)
        return rt, PortalRouter(rt), alice, raw_sid_a, issued_a1, issued_a2, issued_b1

    def _rpc(self, router: PortalRouter, token: str, method: str, params=None, *, req_id=1, session_id: str | None = None):
        hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        if session_id:
            hdrs["Mcp-Session-Id"] = session_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        resp = router.handle("POST", "/portal/mcp", hdrs, json.dumps(payload).encode("utf-8"))
        return resp, json.loads(resp.body.decode("utf-8"))

    def test_tv6_lease_conflict_preempt_takeover_reply_timeout_fallback_and_playback_badge(self) -> None:
        td = _scratch_dir("tv6-bridge")
        try:
            rt, router, alice, raw_sid_a, issued_a1, issued_a2, _issued_b1 = self._build_env(td)
            try:
                self.assertIsInstance(rt.voice_broker, VoiceBridgePort)

                _, _b1 = self._rpc(router, issued_a1.token, "initialize")
                r_i1, _ = self._rpc(router, issued_a1.token, "initialize")
                sid1 = r_i1.headers["Mcp-Session-Id"]
                r_i2, _ = self._rpc(router, issued_a2.token, "initialize")
                sid2 = r_i2.headers["Mcp-Session-Id"]

                # Acquire exclusive lease for agent 1
                _, acq1 = self._rpc(router, issued_a1.token, "tools/call", {"name": "bao_acquire_voice_lease", "arguments": {"devid": "dev-a1"}}, session_id=sid1)
                self.assertTrue(acq1["result"]["structuredContent"]["leased"])

                # Agent 2 hits -32004 VOICE_LEASE_CONFLICT without force
                _, conflict = self._rpc(router, issued_a2.token, "tools/call", {"name": "bao_acquire_voice_lease", "arguments": {"devid": "dev-a1"}}, session_id=sid2)
                self.assertEqual(conflict["error"]["code"], -32004)

                # Playback snapshot advertises active voice agent name
                pb_resp = router.handle("GET", "/api/portal/devices/dev-a1/playback", {"Cookie": f"bao_sid={raw_sid_a}"})
                self.assertEqual(pb_resp.status, 200)
                pb_json = json.loads(pb_resp.body)["playback"]
                self.assertTrue(pb_json["voice_agent_bound"])
                self.assertEqual(pb_json["voice_agent_name"], "Alice OpenCode")

                # force=true preempts onto Agent 2 cleanly
                _, force_ok = self._rpc(router, issued_a2.token, "tools/call", {"name": "bao_acquire_voice_lease", "arguments": {"devid": "dev-a1", "force": True}}, session_id=sid2)
                self.assertTrue(force_ok["result"]["structuredContent"]["leased"])
                self.assertEqual(rt.voice_broker.get_active_lease("dev-a1")["display_name"], "Alice Claude")

                # Setup LlmDirectAgent with fake OpenAI fallback + VoiceBridgePort
                openai_calls = []

                def _fake_openai(_url, body, _hdrs, _timeout):
                    openai_calls.append(json.loads(body.decode("utf-8")))
                    return 200, json.dumps({"choices": [{"message": {"content": "這是備援雲端回覆"}}]}).encode("utf-8")

                agent = LlmDirectAgent(
                    api="openai",
                    openai_base_url="https://api.example.com/v1",
                    openai_api_key_file="",
                    openai_http_post=_fake_openai,
                    fast_path_rules=True,
                    weather_key_file=None,
                )
                agent.set_voice_bridge(rt.voice_broker)
                agent.voice_bridge_timeout_s = 0.6

                # 1. TV-6 Happy path: MCP agent waits & replies to voice turn -> TurnReply preserves text + audio_url + CommandAction
                turn_errors: list[Exception] = []
                wait_results: list[dict] = []

                def _mcp_worker():
                    try:
                        _, wait_res = self._rpc(router, issued_a2.token, "tools/call", {"name": "bao_wait_voice_turn", "arguments": {"devid": "dev-a1", "timeout_seconds": 5}}, session_id=sid2)
                        wait_results.append(wait_res)
                        turn = wait_res["result"]["structuredContent"]["turn"]
                        self._rpc(
                            router,
                            issued_a2.token,
                            "tools/call",
                            {
                                "name": "bao_reply_voice_turn",
                                "arguments": {
                                    "turn_id": turn["turn_id"],
                                    "text": "好的，客廳燈已打開",
                                    "play_url": "https://media.example.com/chime.m4a",
                                    "action": {"name": "volume_set", "value": 6},
                                },
                            },
                            session_id=sid2,
                        )
                    except Exception as exc:
                        turn_errors.append(exc)

                wt = threading.Thread(target=_mcp_worker, daemon=True)
                wt.start()
                req1 = TurnRequest.new(turn_id="turn-ok-1", device_id="dev-a1", session_id="spk-1", text="幫我開客廳燈")
                req1._runtime_policy = SimpleNamespace(owner_user_id=alice.user_id)  # type: ignore[attr-defined]
                reply1 = agent.handle(req1)
                wt.join(timeout=3)
                self.assertEqual(turn_errors, [])
                self.assertEqual(reply1.speak_text, "好的，客廳燈已打開")
                self.assertEqual(reply1.audio_url, "https://media.example.com/chime.m4a")
                self.assertEqual(reply1.commands[0].name, "volume_set")
                self.assertEqual(reply1.commands[0].value, 6)
                self.assertEqual(len(openai_calls), 0)

                # Verify SSE replay buffer received voice_turn notification
                sess_state = rt.mcp_server.get_session(sid2)
                assert sess_state is not None
                self.assertTrue(any(ev_name == "voice_turn" and "turn-ok-1" in payload for _eid, ev_name, payload in sess_state.replay_buffer))

                # 2. TV-6 Timeout fallback: no MCP agent replies within 0.15s -> falls back cleanly to llm_direct OpenAI AND late reply gets -32005 VOICE_TURN_EXPIRED
                agent.voice_bridge_timeout_s = 0.12
                req2 = TurnRequest.new(turn_id="turn-to-2", device_id="dev-a1", session_id="spk-1", text="今天晚餐吃什麼")
                req2._runtime_policy = SimpleNamespace(owner_user_id=alice.user_id)  # type: ignore[attr-defined]
                req2._llm_execution_target = SimpleNamespace(
                    mode="slot_openai_compat",
                    api_key="dummy-vault-credential",
                    base_url="https://api.example.com/v1",
                    default_model="gpt-4o-mini",
                )  # type: ignore[attr-defined]
                reply2 = agent.handle(req2)
                self.assertEqual(reply2.speak_text, "這是備援雲端回覆")
                self.assertEqual(len(openai_calls), 1)

                _, late_err = self._rpc(router, issued_a2.token, "tools/call", {"name": "bao_reply_voice_turn", "arguments": {"turn_id": "turn-to-2", "text": "遲到了"}}, session_id=sid2)
                self.assertEqual(late_err["error"]["code"], -32005)

                # 3. Zero-AI (mode="none") timeout fallback returns brief spoken notice instead of raising
                req3 = TurnRequest.new(turn_id="turn-zero-3", device_id="dev-a1", session_id="spk-1", text="說個故事")
                req3._runtime_policy = SimpleNamespace(owner_user_id=alice.user_id)  # type: ignore[attr-defined]
                req3._llm_execution_target = SimpleNamespace(mode="none")  # type: ignore[attr-defined]
                reply3 = agent.handle(req3)
                self.assertIn("無回應", reply3.speak_text)

                # 4. DELETE /portal/mcp releases the voice lease automatically
                r_del = router.handle("DELETE", "/portal/mcp", {"Authorization": f"Bearer {issued_a2.token}", "Mcp-Session-Id": sid2})
                self.assertEqual(r_del.status, 200)
                self.assertFalse(rt.voice_broker.has_active_lease("dev-a1"))
                pb_after = json.loads(router.handle("GET", "/api/portal/devices/dev-a1/playback", {"Cookie": f"bao_sid={raw_sid_a}"}).body)["playback"]
                self.assertFalse(pb_after["voice_agent_bound"])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_dock_js_voice_agent_bound_badge_e2e(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node required for JS E2E")
        dock_js = os.path.abspath("baoserver/portal/static/global_playback_dock.js")
        script = f"""
const fs = require("fs");
class El {{
  constructor(tag) {{
    this.tagName = tag.toUpperCase(); this.children = []; this.className = ""; this.textContent = ""; this.hidden = false; this.disabled = false; this.attrs = {{}}; this.listeners = {{}}; this.id = ""; this.value = "";
    this.classList = {{ _s: this, add: (c) => {{ if (!this.contains(c)) this._s.className += " " + c; }}, remove: (c) => {{ this._s.className = this._s.className.replace(c, ""); }}, toggle: (c, f) => {{}}, contains: (c) => this._s.className.split(/\\s+/).includes(c) }};
  }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }}
  appendChild(c) {{ this.children.push(c); (this.options ||= []).push(c); return c; }}
  replaceChildren(...items) {{ this.children = []; this.options = []; items.forEach((x) => this.appendChild(x)); }}
  addEventListener(t, fn) {{ (this.listeners[t] ||= []).push(fn); }}
}}
const dockHost = new El("section");
dockHost.attrs["data-ytlite-entitled"] = "1";
globalThis.document = {{
  createElement: (tag) => new El(tag),
  createElementNS: (_ns, tag) => new El(tag),
  getElementById: (id) => (id === "global-playback-dock" ? dockHost : null),
}};
globalThis.Option = function(t, v) {{ const o = new El("option"); o.textContent = t; o.value = v; return o; }};
const code = fs.readFileSync({json.dumps(dock_js)}, "utf8");
new Function(code)();
const dock = globalThis.initGlobalPlaybackDock({{ apiJson: async () => ({{ devices: [] }}), setBanner: () => {{}} }});
function findById(node, id) {{
  if (node.id === id) return node;
  for (const c of node.children || []) {{ const r = findById(c, id); if (r) return r; }}
  return null;
}}
const badge = findById(dockHost, "dock-voice-agent-badge");
if (!badge || badge.hidden !== true) throw new Error("expected hidden voice badge initially");
dock.renderSnapshot({{ play_state: "stopped", play_mode: "sequential", tracks: [], voice_agent_bound: true, voice_agent_name: "Alice OpenCode" }});
if (badge.hidden !== false || !badge.textContent.includes("Alice OpenCode")) throw new Error("expected visible voice badge with agent name: " + badge.textContent);
dock.renderSnapshot({{ play_state: "stopped", play_mode: "sequential", tracks: [], voice_agent_bound: false, voice_agent_name: "" }});
if (badge.hidden !== true || badge.textContent !== "") throw new Error("expected hidden badge when unbound");
console.log("DOCK_VOICE_BADGE_OK");
"""
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("DOCK_VOICE_BADGE_OK", proc.stdout)
