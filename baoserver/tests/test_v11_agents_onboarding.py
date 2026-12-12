"""Tests for SQLite v11 migration, AgentStore HMAC lifecycle/reauth/cascade, and /api/portal/agents/* (W1)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.agents import AgentStore, REAUTH_WINDOW_SECONDS
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalForbiddenError,
    PortalNotFoundError,
    run_migrations,
)
from baoserver.portal.migrations import apply_v10_migration, apply_v11_migration
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-v11-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class V11AgentsOnboardingTests(unittest.TestCase):
    def test_v11_migration_fresh_and_v10_upgrade_idempotent(self) -> None:
        td = _scratch_dir("mig-v11")
        try:
            fresh_db = PortalDatabase(os.path.join(td, "fresh.db"))
            try:
                self.assertEqual(run_migrations(fresh_db), 14)
                apply_v11_migration(fresh_db)
                tables = {r["name"] for r in fresh_db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")}
                self.assertTrue(
                    {"portal_agents", "agent_credentials", "agent_device_bindings", "agent_voice_leases"}.issubset(tables)
                )
                sess_cols = {r["name"] for r in fresh_db.fetchall("PRAGMA table_info(sessions)")}
                self.assertIn("reauth_at", sess_cols)
            finally:
                fresh_db.close()

            up_path = os.path.join(td, "upgrade-v10.db")
            conn = sqlite3.connect(up_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                    CREATE TABLE users (user_id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'owner', host_quota_entitled INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, disabled_at TEXT NULL, ytlite_entitled INTEGER NOT NULL DEFAULT 1);
                    CREATE TABLE sessions (session_id_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, csrf_token TEXT NOT NULL, expires_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, created_ip TEXT NOT NULL DEFAULT '', revoked_at TEXT NULL);
                    CREATE TABLE devices (devid TEXT PRIMARY KEY, owner_user_id TEXT NULL, nickname TEXT NOT NULL DEFAULT '', companion_token_hash TEXT NULL, legacy_mode INTEGER NOT NULL DEFAULT 0, last_seen_at TEXT NULL, last_turn_at TEXT NULL, companion_online INTEGER NOT NULL DEFAULT 0, bound_at TEXT NULL, transfer_allowed_until TEXT NULL, transfer_authorized_by TEXT NULL);
                    """
                )
                for v in range(1, 11):
                    conn.execute("INSERT INTO schema_migrations VALUES (?, '2026-12-05T00:00:00Z')", (v,))
                conn.commit()
            finally:
                conn.close()

            up_db = PortalDatabase(up_path)
            try:
                apply_v10_migration(up_db)
                self.assertEqual(run_migrations(up_db), 14)
                self.assertEqual(run_migrations(up_db), 14)
                sess_cols = {r["name"] for r in up_db.fetchall("PRAGMA table_info(sessions)")}
                self.assertIn("reauth_at", sess_cols)
                bind_cols = {r["name"] for r in up_db.fetchall("PRAGMA table_info(agent_device_bindings)")}
                self.assertTrue({"binding_id", "agent_id", "devid", "device_locked", "scopes_json"}.issubset(bind_cols))
            finally:
                up_db.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv1_tv2_hmac_token_reauth_rotation_and_cascade_revocation(self) -> None:
        td = _scratch_dir("agent-store-sec")
        try:
            db_path = os.path.join(td, "portal.db")
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = db_path
            cfg.portal.allow_insecure_http_dev = True

            clock_now = [datetime(2026, 12, 5, 4, 0, 0, tzinfo=timezone.utc)]
            rt = PortalRuntime(cfg, db_path=db_path, master_key=secrets.token_bytes(32))
            rt.sessions._now_fn = lambda: clock_now[0]
            try:
                alice = rt.auth.create_user("alice_ag", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob_ag", "BobPass!123", role="member")
                dev_a = "000000000000001"
                dev_b = "062201830009999"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                rt.registry.bind_device(dev_b, user_id=bob.user_id)

                _raw_sid, ctx_a = rt.sessions.create_session(alice.user_id)
                with self.assertRaises(PortalForbiddenError) as e_reauth:
                    rt.agents.require_reauth(ctx_a)
                self.assertEqual(e_reauth.exception.code, "PORTAL_REAUTH_REQUIRED")

                with self.assertRaises(PortalForbiddenError):
                    rt.agents.require_reauth(ctx_a, password="WrongPassword!99")

                rem = rt.agents.require_reauth(ctx_a, password="AlicePass!123")
                self.assertEqual(rem, REAUTH_WINDOW_SECONDS)
                self.assertGreater(rt.agents.require_reauth(ctx_a), 0)

                issued = rt.agents.create_agent(
                    alice.user_id,
                    display_name="My OpenCode",
                    devids=[dev_a],
                    device_locked=True,
                )
                tok1 = issued.token
                self.assertTrue(tok1.startswith("bao_"))
                self.assertGreater(len(tok1), 32)

                # Plaintext bao_ token must never appear in SQLite DB or credential rows
                with open(db_path, "rb") as db_f:
                    raw_db_bytes = db_f.read()
                self.assertNotIn(tok1.encode("utf-8"), raw_db_bytes)

                verified = rt.agents.verify_token(tok1)
                self.assertIsNotNone(verified)
                assert verified is not None
                self.assertEqual(verified.user_id, alice.user_id)
                self.assertEqual(verified.allowed_devids, (dev_a,))
                self.assertTrue(verified.device_locked)

                # Reauth expires cleanly after 301s
                clock_now[0] = clock_now[0] + timedelta(seconds=301)
                with self.assertRaises(PortalForbiddenError) as e_exp:
                    rt.agents.require_reauth(ctx_a)
                self.assertEqual(e_exp.exception.code, "PORTAL_REAUTH_REQUIRED")

                # Re-verify & rotate token atomically
                rt.agents.require_reauth(ctx_a, password="AlicePass!123")
                rot = rt.agents.rotate_token(alice.user_id, issued.agent["agent_id"])
                tok2 = rot.token
                self.assertNotEqual(tok1, tok2)
                self.assertIsNone(rt.agents.verify_token(tok1))
                self.assertIsNotNone(rt.agents.verify_token(tok2))

                # Disable blocks verification and clears active voice lease; cannot rotate while disabled
                rt.db.execute(
                    """
                    INSERT INTO agent_voice_leases (devid, agent_id, user_id, session_id, status, last_heartbeat_at, expires_at)
                    VALUES (?, ?, ?, 'mcp-s1', 'active', '2026-12-05T04:00:00Z', '2026-12-05T04:10:00Z')
                    """,
                    (dev_a, issued.agent["agent_id"], alice.user_id),
                )
                rt.agents.update_agent(alice.user_id, issued.agent["agent_id"], status="disabled")
                self.assertIsNone(rt.agents.verify_token(tok2))
                self.assertIsNone(rt.db.fetchone("SELECT devid FROM agent_voice_leases WHERE devid = ?", (dev_a,)))
                with self.assertRaises(PortalConflictError):
                    rt.agents.rotate_token(alice.user_id, issued.agent["agent_id"])

                # Re-enable, add lease, then device unbind cascade-revokes credential & lease
                rt.agents.update_agent(alice.user_id, issued.agent["agent_id"], status="active")
                self.assertIsNotNone(rt.agents.verify_token(tok2))
                rt.db.execute(
                    """
                    INSERT INTO agent_voice_leases (devid, agent_id, user_id, session_id, status, last_heartbeat_at, expires_at)
                    VALUES (?, ?, ?, 'mcp-s2', 'active', '2026-12-05T04:00:00Z', '2026-12-05T04:10:00Z')
                    """,
                    (dev_a, issued.agent["agent_id"], alice.user_id),
                )
                rt.registry.unbind_device(dev_a, actor_user_id=alice.user_id)
                self.assertIsNone(rt.agents.verify_token(tok2))
                self.assertIsNone(rt.db.fetchone("SELECT devid FROM agent_voice_leases WHERE devid = ?", (dev_a,)))

                # Transfer cascade test (bind back to alice, issue tok3, open transfer window, bob claims)
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                issued_tr = rt.agents.create_agent(alice.user_id, display_name="Transfer Agent", devids=[dev_a])
                tok3 = issued_tr.token
                self.assertIsNotNone(rt.agents.verify_token(tok3))
                rt.db.execute(
                    """
                    INSERT INTO agent_voice_leases (devid, agent_id, user_id, session_id, status, last_heartbeat_at, expires_at)
                    VALUES (?, ?, ?, 'mcp-s3', 'active', '2026-12-05T04:00:00Z', '2026-12-05T04:10:00Z')
                    """,
                    (dev_a, issued_tr.agent["agent_id"], alice.user_id),
                )
                win = rt.registry.open_transfer_window(dev_a, actor_user_id=alice.user_id)
                tr_code = rt.pairing.issue_transfer_code(dev_a, actor_user_id=alice.user_id, expires_at=win.transfer_allowed_until)
                rt.pairing.claim_device_code(user_id=bob.user_id, code=tr_code.code or "", client_ip="127.0.0.1")
                self.assertIsNone(rt.agents.verify_token(tok3))
                self.assertIsNone(rt.db.fetchone("SELECT devid FROM agent_voice_leases WHERE devid = ?", (dev_a,)))

                # Disable user cascades to Bob's agent credentials & leases
                issued_bob = rt.agents.create_agent(bob.user_id, display_name="Bob Agent", devids=[dev_a])
                self.assertIsNotNone(rt.agents.verify_token(issued_bob.token))
                rt.auth.disable_user(actor_user_id=alice.user_id, target_user_id=bob.user_id)
                self.assertIsNone(rt.agents.verify_token(issued_bob.token))
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_agent_http_api_ssr_no_store_and_tenant_isolation(self) -> None:
        td = _scratch_dir("agent-http")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.public_origin = "https://baoserver.example.com"
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                alice = rt.auth.create_user("alice_http", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob_http", "BobPass!123", role="member")
                dev_a = "000000000000001"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)

                tok_a, ctx_a = rt.sessions.create_session(alice.user_id)
                tok_b, ctx_b = rt.sessions.create_session(bob.user_id)
                hdr_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                hdr_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # Unauthenticated /portal/agents redirects to login
                r_unauth = router.handle("GET", "/portal/agents")
                self.assertEqual(r_unauth.status, 302)

                # Authenticated /portal/agents redirects 302 -> /portal/settings?section=agents which renders 200 with mounts
                r_redir = router.handle("GET", "/portal/agents", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_redir.status, 302)
                self.assertEqual(r_redir.headers["Location"], "/portal/settings?section=agents")
                r_page = router.handle("GET", "/portal/settings?section=agents", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_page.status, 200)
                html = r_page.body.decode("utf-8")
                self.assertIn('id="agents-wizard-mount"', html)
                self.assertIn('id="agents-list-mount"', html)

                # Unauthenticated /api/portal/agents fails closed (401); missing CSRF fails closed (403)
                r_unauth_api = router.handle(
                    "POST",
                    "/api/portal/agents",
                    {"Content-Type": "application/json"},
                    json.dumps({"display_name": "Anon", "devids": [dev_a]}).encode("utf-8"),
                )
                self.assertEqual(r_unauth_api.status, 401)
                r_no_csrf = router.handle(
                    "POST",
                    "/api/portal/agents",
                    {"Cookie": f"bao_sid={tok_a}", "Content-Type": "application/json"},
                    json.dumps({"display_name": "NoCsrf", "devids": [dev_a]}).encode("utf-8"),
                )
                self.assertEqual(r_no_csrf.status, 403)

                # Explicit reauth helper endpoint remains non-blocking & backward-compatible
                r_reauth_check = router.handle(
                    "POST",
                    "/api/portal/agents/reauth",
                    hdr_a,
                    json.dumps({"password": "AlicePass!123"}).encode("utf-8"),
                )
                self.assertEqual(r_reauth_check.status, 200)
                self.assertTrue(json.loads(r_reauth_check.body)["reauth_fresh"])

                # Fresh logged-in user (even without prior /reauth) creates agent without password field
                tok_fresh, ctx_fresh = rt.sessions.create_session(alice.user_id)
                hdr_fresh = {"Cookie": f"bao_sid={tok_fresh}", "X-CSRF-Token": ctx_fresh.csrf_token, "Content-Type": "application/json"}
                self.assertTrue(json.loads(router.handle("GET", "/api/portal/agents", {"Cookie": f"bao_sid={tok_fresh}"}).body)["reauth_fresh"])

                # Create succeeds in 1 click without password, with Cache-Control: no-store & prompt/JSON bundle
                r_create = router.handle(
                    "POST",
                    "/api/portal/agents",
                    hdr_fresh,
                    json.dumps({"display_name": "Claude Code", "devids": [dev_a], "device_locked": True}).encode("utf-8"),
                )
                self.assertEqual(r_create.status, 201)
                self.assertEqual((r_create.headers or {}).get("Cache-Control"), "no-store")
                created = json.loads(r_create.body)
                self.assertTrue(created["token"].startswith("bao_"))
                self.assertIn("mcp_config_json", created)
                self.assertIn("https://baoserver.example.com/portal/mcp", created["prompt_text"])
                self.assertIn("https://baoserver.example.com/portal/mcp/skill/onboarding", created["prompt_text"])
                self.assertEqual(
                    created["mcp_config"]["mcpServers"]["baoserver"]["headers"]["Authorization"],
                    f"Bearer {created['token']}",
                )
                agent_id = created["agent"]["agent_id"]

                # GET /api/portal/agents never returns full token or HMAC digest
                r_list = router.handle("GET", "/api/portal/agents", {"Cookie": f"bao_sid={tok_fresh}"})
                self.assertEqual(r_list.status, 200)
                list_txt = r_list.body.decode("utf-8")
                self.assertNotIn(created["token"], list_txt)
                self.assertNotIn("token_hmac_sha256", list_txt)
                list_data = json.loads(list_txt)
                self.assertEqual(len(list_data["agents"]), 1)
                self.assertEqual(list_data["agents"][0]["credential"]["token_prefix"], created["token_prefix"])

                # Tenant isolation: Bob cannot bind Alice's device or rotate/delete Alice's agent
                r_bob_bind = router.handle(
                    "POST",
                    "/api/portal/agents",
                    hdr_b,
                    json.dumps({"display_name": "Bob Evil", "devids": [dev_a]}).encode("utf-8"),
                )
                self.assertEqual(r_bob_bind.status, 403)
                r_bob_rot = router.handle("POST", f"/api/portal/agents/{agent_id}/rotate", hdr_b, b"{}")
                self.assertEqual(r_bob_rot.status, 404)
                r_bob_del = router.handle("DELETE", f"/api/portal/agents/{agent_id}", hdr_b, b"{}")
                self.assertEqual(r_bob_del.status, 404)

                # Rotate succeeds without password, with no-store & revokes old token immediately
                r_rot = router.handle("POST", f"/api/portal/agents/{agent_id}/rotate", hdr_fresh, b"{}")
                self.assertEqual(r_rot.status, 200)
                self.assertEqual((r_rot.headers or {}).get("Cache-Control"), "no-store")
                rot_data = json.loads(r_rot.body)
                self.assertNotEqual(rot_data["token"], created["token"])
                self.assertIsNone(rt.agents.verify_token(created["token"]))
                self.assertIsNotNone(rt.agents.verify_token(rot_data["token"]))

                # Rename + scope PUT + delete cleanly without password
                r_patch = router.handle(
                    "PATCH",
                    f"/api/portal/agents/{agent_id}",
                    hdr_fresh,
                    json.dumps({"display_name": "My OpenCode", "scopes": ["read", "control"]}).encode("utf-8"),
                )
                self.assertEqual(r_patch.status, 200)
                self.assertEqual(json.loads(r_patch.body)["agent"]["display_name"], "My OpenCode")

                r_bind_patch = router.handle(
                    "PATCH",
                    f"/api/portal/agents/{agent_id}",
                    hdr_fresh,
                    json.dumps({"devids": [dev_a], "device_locked": True}).encode("utf-8"),
                )
                self.assertEqual(r_bind_patch.status, 200)

                r_del = router.handle("DELETE", f"/api/portal/agents/{agent_id}", hdr_fresh, b"{}")
                self.assertEqual(r_del.status, 200)
                self.assertIsNone(rt.agents.verify_token(rot_data["token"]))
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv7_tv8_tv9_sidebar_single_view_channel_preview_and_agents_js_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("ui-e2e-w1")
        srv = None
        th = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.public_origin = "https://baoserver.example.com"
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)

            try:
                owner = rt.auth.create_user("owner_ui", "OwnerPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                pl = rt.playlists.create_playlist(owner.user_id, name="晨間收藏")
                tok, ctx = rt.sessions.create_session(owner.user_id)
                hdr = {"Cookie": f"bao_sid={tok}"}

                # TV-7 SSR checks across /, /portal/settings, /portal/settings?section=ai, /portal/settings?section=agents, /portal/media?section=prefs
                r_dash = router.handle("GET", "/portal/", hdr)
                dash_html = r_dash.body.decode("utf-8")
                self.assertNotIn("nav-group-title", dash_html)
                for sec_hdr in ("日常使用", "設定與系統", "nav-audience-group"):
                    self.assertIn(sec_hdr, dash_html)
                self.assertIn("音箱與 AI 設定", dash_html)
                self.assertIn('id="global-playback-dock"', dash_html)
                self.assertIn('id="sidebar-toggle-btn"', dash_html)
                self.assertIn('id="portal-sidebar"', dash_html)
                self.assertIn('id="sidebar-pin-btn"', dash_html)
                self.assertIn('id="portal-sidebar-backdrop"', dash_html)
                self.assertIn('id="onboarding-details" class="onboarding-details">', dash_html)
                self.assertIn("portal-asset-manifest", dash_html)
                self.assertNotIn("?v=33", dash_html)

                r_box = router.handle("GET", "/portal/settings", hdr)
                box_html = r_box.body.decode("utf-8")
                self.assertIn('<div id="settings-section-box">', box_html)
                self.assertIn('<div id="settings-section-ai" class="hidden" hidden>', box_html)

                r_ai = router.handle("GET", "/portal/settings?section=ai", hdr)
                ai_html = r_ai.body.decode("utf-8")
                self.assertIn('<div id="settings-section-box" class="hidden" hidden>', ai_html)
                self.assertIn('<div id="settings-section-ai">', ai_html)
                self.assertIn("使用 MCP 代理連線（推薦）", ai_html)
                self.assertIn('href="/portal/settings?section=agents"', ai_html)
                self.assertIn('<details id="legacy-manual-api-details" class="legacy-details">', ai_html)

                r_prefs = router.handle("GET", "/portal/media?section=prefs", hdr)
                prefs_html = r_prefs.body.decode("utf-8")
                self.assertIn('<section id="playlists" class="card card-compact hidden" hidden>', prefs_html)
                self.assertIn('<div id="prefs">', prefs_html)

                base_css = router.handle("GET", "/portal/static/style_base.css").body.decode("utf-8")
                self.assertNotIn(".nav-group-title", base_css)
                self.assertIn(".nav-audience-group", base_css)
                self.assertIn("transform: translateX(-100%)", base_css)
                self.assertIn("@media (min-width: 768px)", base_css)

                # Start real HTTP bridge for JS DOM E2E (TV-8, TV-9, agents.js)
                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, *args):
                        pass

                    def _handle(self, m: str) -> None:
                        n = int(self.headers.get("Content-Length") or "0")
                        b = self.rfile.read(n) if n > 0 else b""
                        r = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                        self.send_response(r.status)
                        self.send_header("Content-Type", r.content_type)
                        if r.headers:
                            for hk, hv in r.headers.items():
                                self.send_header(hk, hv)
                        self.send_header("Content-Length", str(len(r.body)))
                        self.end_headers()
                        if r.body:
                            self.wfile.write(r.body)

                    def do_GET(self): self._handle("GET")
                    def do_POST(self): self._handle("POST")
                    def do_PATCH(self): self._handle("PATCH")
                    def do_DELETE(self): self._handle("DELETE")

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_address[1]}"
                static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
                cfg_json = json.dumps({"token": tok, "csrf": ctx.csrf_token, "devid": devid, "pl_id": pl["playlist_id"]})

                driver = r"""
(async () => {
const fs = require('fs');
const path = require('path');
const [baseUrl, staticDir, cfgRaw] = process.argv.slice(1);
const cfg = JSON.parse(cfgRaw);
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => rf(String(u).startsWith('http') ? u : baseUrl + u, {
  ...opts,
  headers: { ...(opts.headers || {}), Cookie: 'bao_sid=' + cfg.token },
});

class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = '';
    this.value = ''; this.checked = false; this.disabled = false; this.hidden = false;
    this.scrolled = 0; this.focused = 0;
    this._cls = new Set();
    this.classList = {
      add: (...xs) => xs.forEach((x) => x && this._cls.add(x)),
      remove: (...xs) => xs.forEach((x) => this._cls.delete(x)),
      contains: (x) => this._cls.has(x),
      toggle: (x, f) => (f === undefined ? !this._cls.has(x) : f) ? this._cls.add(x) : this._cls.delete(x),
    };
  }
  get className() { return Array.from(this._cls).join(' '); }
  set className(v) { this._cls.clear(); String(v || '').split(/\s+/).filter(Boolean).forEach((x) => this._cls.add(x)); }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(' ') : this._text; }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(c) { if (c && typeof c === 'object') { c.parentNode = this; this.children.push(c); } return c; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((x) => x !== this); }
  contains(t) { if (t === this) return true; return this.children.some((c) => typeof c.contains === 'function' && c.contains(t)); }
  scrollIntoView() { this.scrolled++; }
  focus() { this.focused++; }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  querySelector(sel) {
    if (sel.startsWith('.')) { const cls = sel.slice(1); return this.querySelectorAll(sel)[0] || null; }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const cls = sel.includes('.') ? sel.split('.').pop() : '';
    const walk = (n) => {
      if (!n || typeof n !== 'object') return;
      if (!cls || (n.classList && n.classList.contains(cls))) out.push(n);
      (n.children || []).forEach(walk);
    };
    (this.children || []).forEach(walk);
    return out;
  }
  async trigger(t, ev = { preventDefault() {}, target: this }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}

const byId = {};
const reg = (tag, id) => { const n = new MockNode(tag, id); byId[id] = n; return n; };
const body = new MockNode('body');
body.setAttribute('data-page', 'agents');
const metaCsrf = new MockNode('meta'); metaCsrf.setAttribute('name', 'csrf-token'); metaCsrf.setAttribute('content', cfg.csrf);
const winListeners = {};
const store = {};
globalThis.window = {
  innerWidth: 1280,
  location: { pathname: '/portal/media', search: '', hash: '#prefs' },
  localStorage: { getItem: (k) => store[k] || null, setItem: (k, v) => { store[k] = String(v); } },
  addEventListener: (t, fn) => { (winListeners[t] ||= []).push(fn); },
};
globalThis.navigator = { clipboard: { writeText: async () => {} } };
globalThis.document = {
  body,
  activeElement: null,
  createElement: (tag) => new MockNode(tag),
  createTextNode: (t) => ({ textContent: String(t || '') }),
  getElementById: (id) => {
    if (byId[id]) return byId[id];
    const search = (root) => {
      if (!root || typeof root !== 'object') return null;
      if (root.id === id) return root;
      for (const c of (root.children || [])) { const hit = search(c); if (hit) return hit; }
      return null;
    };
    return search(byId['agents-wizard-mount']) || search(byId['agents-reveal-mount']) || search(byId['agents-list-mount']) || search(body) || null;
  },
  querySelector: (sel) => {
    if (sel === 'meta[name="csrf-token"]') return metaCsrf;
    if (sel === '.portal-topbar .brand') return brandLink;
    if (sel === '.portal-main') return mainRegion;
    return null;
  },
  querySelectorAll: (sel) => {
    if (sel === '.sidebar-nav .nav-leaf') return navLeaves;
    return [];
  },
  addEventListener: () => {},
  removeEventListener: () => {},
};

// Setup TV-9 sidebar DOM
const brandLink = reg('a', 'brand-link');
const toggleBtn = reg('button', 'sidebar-toggle-btn');
const pinBtn = reg('button', 'sidebar-pin-btn');
const sidebar = reg('aside', 'portal-sidebar');
const backdrop = reg('div', 'portal-sidebar-backdrop'); backdrop.className = 'sidebar-backdrop hidden';
const mainRegion = reg('div', 'portal-main-region');
const leafMedia = new MockNode('a'); leafMedia.className = 'nav-leaf'; leafMedia.setAttribute('data-nav-key', 'media');
const navLeaves = [leafMedia];
sidebar.appendChild(leafMedia);

new Function(fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8'))();
new Function(fs.readFileSync(path.join(staticDir, 'sidebar_nav.js'), 'utf8'))();

// TV-9 assertions: initial collapsed (0px), auto-close on leaf click, desktop pin persistence, zero auto-focus
const sbCtrl = globalThis.initCollapsibleSidebar({ page: 'media' });
assert(sbCtrl.getState().opened === false && sbCtrl.getState().pinned === false, 'default collapsed unpinned');
assert(!body.classList.contains('sidebar-open'), 'body not sidebar-open by default');
assert(leafMedia.classList.contains('active'), 'active nav matches /portal/media#prefs');
await toggleBtn.trigger('click');
assert(sbCtrl.getState().opened === true && body.classList.contains('sidebar-open'), 'toggle opens drawer');
await leafMedia.trigger('click');
assert(sbCtrl.getState().opened === false, 'nav-leaf click auto-closes unpinned drawer');
await toggleBtn.trigger('click');
await pinBtn.trigger('click');
assert(sbCtrl.getState().pinned === true && body.classList.contains('sidebar-pinned'), 'desktop pin activates push flex');
assert(JSON.parse(store['baoserver.portal.sidebar.v1']).pinned === true, 'localStorage persisted pin');
assert(toggleBtn.focused === 0 && pinBtn.focused === 0 && leafMedia.focused === 0, 'never calls .focus()');

// TV-7 media hash sync check
['playlists', 'discover', 'play-history', 'prefs'].forEach((id) => reg('section', id));
reg('select', 'studio-device-select').value = cfg.devid;
reg('div', 'media-status'); reg('div', 'media-blocks-list');
reg('div', 'mc-inline-status'); reg('form', 'media-channel-form');
reg('input', 'mc-input'); reg('input', 'mc-alias'); reg('input', 'mc-pinned');
reg('button', 'mc-preview-btn'); reg('button', 'mc-add-btn'); reg('button', 'mc-open-search-btn');
reg('div', 'media-channels-list');
const previewBox = reg('div', 'media-preview-box'); previewBox.className = 'hidden';

let playlistMutatedCount = 0;
globalThis.initPlaybackStudio = () => ({ reloadPlaylists: async () => { playlistMutatedCount++; } });
new Function(fs.readFileSync(path.join(staticDir, 'media_channels.js'), 'utf8'))();
new Function(fs.readFileSync(path.join(staticDir, 'media_topics.js'), 'utf8'))();
new Function(fs.readFileSync(path.join(staticDir, 'media_prefs.js'), 'utf8'))();

globalThis.initMediaPage({
  apiJson: globalThis.BaoPortalCommon.apiJson,
  setBanner: globalThis.BaoPortalCommon.setBanner,
  confirmModal: async () => true,
  withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
});
assert(!byId['prefs'].classList.contains('hidden') && byId['playlists'].classList.contains('hidden'), 'only #prefs shown on #prefs');
globalThis.window.location.hash = '#discover';
globalThis.syncMediaHashSection();
assert(!byId['discover'].classList.contains('hidden') && byId['prefs'].classList.contains('hidden'), 'only #discover shown on #discover');

// TV-8: render preview directly open with batch/single playlist add & scrollIntoView
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
let playedTrack = null;
globalThis.BaoStickyPlayer = { playBrowserTrack: (tr) => { playedTrack = tr; } };
const chCtrl = globalThis.initMediaChannels({
  statusEl: byId['media-status'],
  apiJson: globalThis.BaoPortalCommon.apiJson,
  setBanner: globalThis.BaoPortalCommon.setBanner,
  confirmModal: async () => true,
  withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  getActiveDevid: () => cfg.devid,
  onPlaylistMutated: async () => { playlistMutatedCount++; },
  onReload: async () => {},
});
await chCtrl.renderPreview(
  { channel_id: 'UCdemo1234', title: 'Demo Channel' },
  [{ video_id: 'dQw4w9WgXcQ', title: 'Recent Video A', published: '2026-12-05T00:00:00Z' }]
);
assert(!previewBox.classList.contains('hidden') && previewBox.scrolled >= 1, 'preview box open & scrolled into view');
assert(findAll(previewBox, (n) => n.tagName === 'DETAILS').length === 0, 'no collapsed details wrapper in preview');
const prevPlay = findAll(previewBox, (n) => n.tagName === 'BUTTON' && (n.getAttribute('data-tooltip') || '').includes('網頁試聽'))[0];
assert(Boolean(prevPlay) && prevPlay.textContent.trim() === '', 'preview audio button is icon-only');
await prevPlay.trigger('click');
assert(playedTrack && playedTrack.video_id === 'dQw4w9WgXcQ', 'preview audio button works');
const addOne = findAll(previewBox, (n) => n.tagName === 'BUTTON' && (n.getAttribute('data-tooltip') || '').includes('加入選擇的播放清單'))[0];
assert(Boolean(addOne) && addOne.textContent.trim() === '', 'channel preview add-one button is icon-only');
await addOne.trigger('click');
assert(playlistMutatedCount >= 1, 'onPlaylistMutated triggered after adding video to playlist');

// agents.js Step 1->2->3 pure-DOM E2E + memory reveal wipe on close/pagehide
reg('div', 'agents-status'); reg('section', 'agents-wizard-mount');
const revealMount = reg('div', 'agents-reveal-mount');
reg('div', 'agents-list-mount'); reg('button', 'agents-refresh-btn');
new Function(fs.readFileSync(path.join(staticDir, 'agents.js'), 'utf8'))();
globalThis.initAgentsPage({
  apiJson: globalThis.BaoPortalCommon.apiJson,
  setBanner: globalThis.BaoPortalCommon.setBanner,
  confirmModal: async () => true,
  withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
});
await new Promise((r) => setTimeout(r, 40));
assert(document.getElementById('agent-reauth-password') === null, 'no password re-entry field rendered');
assert(!byId['agents-wizard-mount'].textContent.includes('步驟 1 需確認密碼'), 'no step-up password badge rendered');
document.getElementById('agent-display-name').value = 'Node E2E Agent';
await document.getElementById('agent-step1-next-btn').trigger('click');
assert(document.getElementById('agent-create-submit-btn'), 'advanced directly to step 2 without password');
await document.getElementById('agent-create-submit-btn').trigger('click');
assert(!revealMount.classList.contains('hidden'), 'step 3 reveal shown');
assert(document.getElementById('agent-reveal-prompt').textContent.includes('bao_'), 'prompt contains bao_ token');
assert(document.getElementById('agent-reveal-json').textContent.includes('mcpServers'), 'json tab contains mcpServers');
assert(byId['agents-list-mount'].textContent.includes('Node E2E Agent'), 'agent listed in management table');
const renameBtn = findAll(byId['agents-list-mount'], (n) => n.tagName === 'BUTTON' && n.textContent.trim() === '更名')[0];
assert(Boolean(renameBtn), 'rename button present in agent list');
await renameBtn.trigger('click');
const renameInp = document.getElementById('agent-rename-input');
const renameForm = renameInp && renameInp.parentNode ? renameInp.parentNode.parentNode : null;
assert(Boolean(renameInp && renameForm), 'non-blocking inline rename modal opens without window.prompt');
renameInp.value = 'Renamed E2E Agent';
await renameForm.trigger('submit', { preventDefault() {} });
await new Promise((r) => setTimeout(r, 40));
assert(byId['agents-list-mount'].textContent.includes('Renamed E2E Agent'), 'renamed agent persisted in table');
await document.getElementById('agent-reveal-close-btn').trigger('click');
assert(revealMount.classList.contains('hidden') && revealMount.children.length === 0, 'one-time reveal wiped on close');
console.log('UI_E2E_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run([node, "-e", driver, base_url, static_dir, cfg_json], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
                self.assertIn("UI_E2E_OK", proc.stdout)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2)
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

