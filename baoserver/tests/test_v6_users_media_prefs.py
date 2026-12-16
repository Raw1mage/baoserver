"""Unit tests for A2 v6 schema migration, owner /portal/users (D-13), and /portal/media isolation."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.db import PortalDatabase, run_migrations
from baoserver.portal.media_prefs import MAX_CHANNELS_PER_USER
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.rss_channels import ResolvedChannel, RssChannelClient
from baoserver.providers.media.standalone import MediaRouterClient, StandaloneMediaClient
from baoserver.providers.media.ytlite import MediaTrack


def _cookie_kv(resp) -> str:
    return (resp.cookies or [""])[0].split(";", 1)[0]


def _make_runtime(td: str, *, rss_client: RssChannelClient | None = None) -> tuple[PortalRuntime, PortalRouter]:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.ytlite.enabled = True
    cfg.ytlite.engine_mode = "standalone"

    st = StandaloneMediaClient(enabled=True, rss_client=rss_client)
    router_client = MediaRouterClient(engine_mode="standalone", standalone=st, enabled=True)
    rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_client=router_client)
    router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))
    return rt, router


class V6UsersAndMediaPrefsTest(unittest.TestCase):
    def test_v5_to_v6_migration_idempotent_and_preserves_existing_rows(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "upgrade.db")
            db = PortalDatabase(db_path, auto_migrate=False)
            try:
                # Seed schema v1..v5 cleanly, then upgrade to v6.
                with db.transaction():
                    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
                from baoserver.portal.db import _MIGRATION_V1_STATEMENTS, _apply_v2_migration, _apply_v3_migration, _apply_v4_migration, _apply_v5_migration

                with db.transaction():
                    for stmt in _MIGRATION_V1_STATEMENTS:
                        db.execute(stmt)
                    _apply_v2_migration(db)
                    _apply_v3_migration(db)
                    _apply_v4_migration(db)
                    _apply_v5_migration(db)
                    for v in (1, 2, 3, 4, 5):
                        db.execute("INSERT INTO schema_migrations VALUES (?, '2026-12-03T00:00:00Z')", (v,))
                    db.execute(
                        "INSERT INTO users (user_id, username, password_hash, role, host_quota_entitled, created_at) VALUES ('u1', 'legacy_own', 'h', 'owner', 1, '2026-12-03T00:00:00Z')"
                    )
                self.assertEqual(run_migrations(db), 15)
                self.assertEqual(run_migrations(db), 15)
                vers = [r["version"] for r in db.fetchall("SELECT version FROM schema_migrations ORDER BY version")]
                self.assertEqual(vers, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])
                u_row = db.fetchone("SELECT username, ytlite_entitled FROM users WHERE user_id = 'u1'")
                self.assertEqual(u_row["username"], "legacy_own")
                self.assertEqual(u_row["ytlite_entitled"], 1)
                for tbl in ("user_media_channels", "user_media_topics", "user_media_blocks"):
                    cnt = db.scalar(f"SELECT COUNT(*) FROM {tbl}", default=-1)
                    self.assertEqual(cnt, 0)
            finally:
                db.close()

    def test_tv3_tv4_owner_users_rbac_d13_isolation_session_revocation_and_last_owner(self):
        with tempfile.TemporaryDirectory() as td:
            rt, router = _make_runtime(td)
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                member = rt.auth.create_user("alice", "AlicePass!123", role="member", host_quota_entitled=True)

                _, ctx_owner = rt.sessions.create_session(owner.user_id)
                tok_owner = rt.sessions.create_session(owner.user_id)[0]
                tok_mem1, ctx_mem1 = rt.sessions.create_session(member.user_id)
                tok_mem2, _ = rt.sessions.create_session(member.user_id)
                c_owner = f"bao_sid={tok_owner}"
                c_mem1 = f"bao_sid={tok_mem1}"

                # Reload owner session via token to match csrf token cleanly
                ctx_own_real = rt.sessions.validate_session(tok_owner)
                assert ctx_own_real is not None

                # TV-3: Member denied 403 PORTAL_OWNER_REQUIRED on /portal/users, /portal/admin and API; owner gets 302 -> /portal/admin#users
                for adm_path in ("/portal/users", "/portal/admin"):
                    r_m_page = router.handle("GET", adm_path, headers={"Cookie": c_mem1})
                    self.assertEqual(r_m_page.status, 403)
                    self.assertEqual(json.loads(r_m_page.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")
                r_o_redir = router.handle("GET", "/portal/users", headers={"Cookie": c_owner})
                self.assertEqual(r_o_redir.status, 302)
                self.assertEqual(r_o_redir.headers["Location"], "/portal/admin#users")

                r_m_patch = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={"Cookie": c_mem1, "X-CSRF-Token": ctx_mem1.csrf_token, "Content-Type": "application/json"},
                    body=json.dumps({"ytlite_entitled": False}).encode(),
                )
                self.assertEqual(r_m_patch.status, 403)
                self.assertEqual(json.loads(r_m_patch.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                # TV-2 (v7): host_quota_entitled retired with 400 PORTAL_INVALID_INPUT; ytlite_entitled works independently
                r_o_retired = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"host_quota_entitled": True}).encode(),
                )
                self.assertEqual(r_o_retired.status, 400)
                self.assertEqual(json.loads(r_o_retired.body)["error"]["code"], "PORTAL_INVALID_INPUT")

                r_o_patch1 = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"ytlite_entitled": False}).encode(),
                )
                self.assertEqual(r_o_patch1.status, 200)
                u_after1 = json.loads(r_o_patch1.body)["user"]
                self.assertFalse(u_after1["ytlite_entitled"])
                self.assertNotIn("host_quota_entitled", u_after1)

                # Disabling member atomically deletes all active sessions
                self.assertEqual(rt.db.scalar("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (member.user_id,)), 2)
                r_o_patch2 = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"disabled": True}).encode(),
                )
                self.assertEqual(r_o_patch2.status, 200)
                self.assertTrue(json.loads(r_o_patch2.body)["user"]["disabled"])
                self.assertEqual(rt.db.scalar("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (member.user_id,)), 0)
                self.assertIsNone(rt.sessions.validate_session(tok_mem2))

                # Last active owner cannot be disabled (409 PORTAL_LAST_OWNER_PROTECTED)
                r_last = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{owner.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"disabled": True}).encode(),
                )
                self.assertEqual(r_last.status, 409)
                self.assertEqual(json.loads(r_last.body)["error"]["code"], "PORTAL_LAST_OWNER_PROTECTED")
            finally:
                rt.close()

    def test_tv5_media_prefs_tenant_isolation_resolve_rss_preview_and_quotas(self):
        atom_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            b"<title>Taiwan Bar</title>"
            b"<entry><yt:videoId>vidAtom0001</yt:videoId><title>EP 1 History</title>"
            b"<author><name>Taiwan Bar</name></author><yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId></entry>"
            b"</feed>"
        )
        rss = RssChannelClient(
            http_get_fn=lambda _u, _t: atom_xml,
            resolve_fn=lambda _u, _t: ResolvedChannel("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@taiwanbar", "Taiwan Bar"),
        )
        with tempfile.TemporaryDirectory() as td:
            rt, router = _make_runtime(td, rss_client=rss)
            try:
                u_a = rt.auth.create_user("alice", "AlicePass!123", role="member")
                u_b = rt.auth.create_user("bob", "BobPass!!123", role="member")
                tok_a, ctx_a = rt.sessions.create_session(u_a.user_id)
                tok_b, ctx_b = rt.sessions.create_session(u_b.user_id)
                h_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                h_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # Bob resolves @taiwanbar, saves it, and previews Atom RSS
                r_res = router.handle(
                    "POST",
                    "/api/portal/media/channels/resolve",
                    headers=h_b,
                    body=json.dumps({"input": "@taiwanbar", "preview": True, "save": True}).encode(),
                )
                self.assertEqual(r_res.status, 201)
                res_data = json.loads(r_res.body)
                bob_row_id = res_data["channel"]["id"]
                self.assertEqual(res_data["channel"]["channel_id"], "UC_x5XG1OV2P6uZZ5FSM9Ttw")
                self.assertEqual(len(res_data["videos"]), 1)
                self.assertEqual(res_data["videos"][0]["video_id"], "vidAtom0001")

                # TV-5: Alice attempting to delete or preview Bob's channel row gets 404 PORTAL_NOT_FOUND
                r_cross_del = router.handle("DELETE", f"/api/portal/media/channels/{bob_row_id}", headers=h_a)
                self.assertEqual(r_cross_del.status, 404)
                self.assertEqual(json.loads(r_cross_del.body)["error"]["code"], "PORTAL_NOT_FOUND")
                r_cross_prev = router.handle("GET", f"/api/portal/media/channels/{bob_row_id}/preview", headers=h_a)
                self.assertEqual(r_cross_prev.status, 404)
                self.assertEqual(len(rt.media_prefs.list_preferences(u_b.user_id)["channels"]), 1)

                # Invalid channel ID / invalid duration bounds rejected with 400
                r_bad = router.handle(
                    "POST",
                    "/api/portal/media/blocks",
                    headers=h_a,
                    body=json.dumps({"block_type": "channel", "pattern": "not-uc-id"}).encode(),
                )
                self.assertEqual(r_bad.status, 400)

                # Quota enforcement: > 50 channels -> 400 PORTAL_QUOTA_LIMIT
                for i in range(MAX_CHANNELS_PER_USER):
                    cid = f"UC{i:022d}"
                    rt.media_prefs.add_channel(u_a.user_id, channel_id=cid, title=f"Ch {i}")
                r_over = router.handle(
                    "POST",
                    "/api/portal/media/channels",
                    headers=h_a,
                    body=json.dumps({"channel_id": "UC9999999999999999999999", "title": "Overflow"}).encode(),
                )
                self.assertEqual(r_over.status, 400)
                self.assertEqual(json.loads(r_over.body)["error"]["code"], "PORTAL_QUOTA_LIMIT")
            finally:
                rt.close()

    def test_new_static_js_zero_unsafe_dom_sinks(self):
        static_dir = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal", "static")
        )
        unsafe_rx = re.compile(r"(innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\()")
        for fname in (
            "app.js", "agents.js", "sidebar_nav.js", "curl_parser.js", "settings_ctrl.js", "ytlite.js", "users.js",
            "admin_ctrl.js", "alarms_ctrl.js", "info_ctrl.js", "global_playback_dock.js",
            "media_prefs.js", "media_channels.js", "media_topics.js",
            "playback_studio.js", "portal_common.js", "dashboard.js", "credentials.js",
            "box_controls.js", "box_alarms.js", "box_timers.js",
            "settings_dirty.js",
        ):
            p = os.path.join(static_dir, fname)
            self.assertTrue(os.path.isfile(p), fname)
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            self.assertIsNone(unsafe_rx.search(txt), f"unsafe DOM sink in {fname}")

    def test_real_js_apijson_serialization_busy_states_and_portal_router_e2e(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")

        atom_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            b"<title>Taiwan Bar</title>"
            b"<entry><yt:videoId>vidAtom0001</yt:videoId><title>EP 1 History</title>"
            b"<author><name>Taiwan Bar</name></author><yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId></entry>"
            b"</feed>"
        )

        def _fake_resolve(raw: str, _timeout: float) -> ResolvedChannel:
            if "taiwanbar" in raw or raw == "UC_x5XG1OV2P6uZZ5FSM9Ttw":
                return ResolvedChannel("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@taiwanbar", "Taiwan Bar")
            from baoserver.providers.media.ytlite import YtliteError

            raise YtliteError("not_found", f"channel not found: {raw}", http_status=400)

        def _fake_search_channels(_q: str, _limit: int, _timeout: float):
            return [
                {
                    "_type": "url",
                    "ie_key": "YoutubeTab",
                    "id": "UC_x5XG1OV2P6uZZ5FSM9Ttw",
                    "channel_id": "UC_x5XG1OV2P6uZZ5FSM9Ttw",
                    "title": "Taiwan Bar",
                    "channel": "Taiwan Bar",
                    "uploader_id": "@taiwanbar",
                    "channel_follower_count": 1260000,
                },
                {
                    "_type": "url",
                    "ie_key": "YoutubeTab",
                    "id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "title": "理財達人秀 EBCmoneyshow",
                    "channel": "理財達人秀 EBCmoneyshow",
                    "uploader_id": "@EBCmoneyshow",
                    "channel_follower_count": 987000,
                    "thumbnails": [{"url": "//yt3.googleusercontent.com/ytc/ebc=s176"}],
                },
                {
                    "_type": "url",
                    "ie_key": "Youtube",
                    "id": "vidEbc00001",
                    "title": "台股今日亮點",
                    "channel": "理財達人秀 EBCmoneyshow",
                    "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "uploader_id": "@EBCmoneyshow",
                },
            ]

        rss = RssChannelClient(
            http_get_fn=lambda _u, _t: atom_xml,
            resolve_fn=_fake_resolve,
            search_channels_fn=_fake_search_channels,
        )
        static_dir = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal", "static")
        )
        with tempfile.TemporaryDirectory() as td:
            rt, router = _make_runtime(td, rss_client=rss)
            srv = None
            th = None
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                member = rt.auth.create_user("alice", "AlicePass!123", role="member", host_quota_entitled=True)
                tok_owner, ctx_owner = rt.sessions.create_session(owner.user_id)
                tok_mem, ctx_mem = rt.sessions.create_session(member.user_id)

                # Negative control: raw "[object Object]" still rejected 400 PORTAL_INVALID_JSON by _parse_json_body
                r_bad_obj = router.handle(
                    "POST",
                    "/api/portal/media/channels/resolve",
                    headers={
                        "Cookie": f"bao_sid={tok_mem}",
                        "X-CSRF-Token": ctx_mem.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=b"[object Object]",
                )
                self.assertEqual(r_bad_obj.status, 400)
                self.assertEqual(json.loads(r_bad_obj.body)["error"]["code"], "PORTAL_INVALID_JSON")

                class _RouterBridgeHandler(BaseHTTPRequestHandler):
                    def log_message(self, fmt, *args):
                        return

                    def _dispatch(self):
                        clen = int(self.headers.get("Content-Length") or "0")
                        req_body = self.rfile.read(clen) if clen > 0 else b""
                        hdrs = {k: v for k, v in self.headers.items()}
                        resp = router.handle(self.command, self.path, headers=hdrs, body=req_body)
                        self.send_response(resp.status)
                        self.send_header("Content-Type", resp.content_type)
                        self.send_header("Content-Length", str(len(resp.body)))
                        if resp.headers:
                            for hk, hv in resp.headers.items():
                                self.send_header(hk, hv)
                        self.end_headers()
                        if self.command != "HEAD":
                            self.wfile.write(resp.body)

                    do_GET = _dispatch
                    do_POST = _dispatch
                    do_PATCH = _dispatch
                    do_DELETE = _dispatch

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _RouterBridgeHandler)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                port = srv.server_address[1]
                base_url = f"http://127.0.0.1:{port}"

                driver = r"""
const fs = require("fs");
const path = require("path");
const baseUrl = process.argv[1];
const staticDir = process.argv[2];
const memberSession = JSON.parse(process.argv[3]);
const ownerSession = JSON.parse(process.argv[4]);

function assert(cond, msg) {
  if (!cond) throw new Error("ASSERT_FAIL: " + msg);
}

class MockClassList {
  constructor(node) { this.node = node; this.set = new Set(); }
  _syncFrom(clsStr) {
    this.set = new Set(String(clsStr || "").split(/\s+/).filter(Boolean));
  }
  _syncTo() { this.node._className = Array.from(this.set).join(" "); }
  add(...items) { items.forEach((c) => c && this.set.add(c)); this._syncTo(); }
  remove(...items) { items.forEach((c) => this.set.delete(c)); this._syncTo(); }
  contains(item) { return this.set.has(item); }
}

class MockEl {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this._attrs = {};
    this._listeners = {};
    this.children = [];
    this.parentNode = null;
    this.classList = new MockClassList(this);
    this._className = "";
    this._textContent = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.type = "";
  }
  get className() { return this._className; }
  set className(v) { this.classList._syncFrom(v); this._className = String(v || ""); }
  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((c) => c.textContent).join(" ");
  }
  set textContent(v) { this._textContent = String(v ?? ""); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(child) {
    if (child && typeof child === "object") {
      child.parentNode = this;
      this.children.push(child);
    }
    return child;
  }
  prepend(child) {
    if (child && typeof child === "object") {
      child.parentNode = this;
      this.children.unshift(child);
    }
    return child;
  }
  remove() {
    if (this.parentNode && Array.isArray(this.parentNode.children)) {
      const idx = this.parentNode.children.indexOf(this);
      if (idx >= 0) this.parentNode.children.splice(idx, 1);
      this.parentNode = null;
    }
  }
  replaceChildren(...nodes) {
    this.children = [];
    this._textContent = "";
    for (const n of nodes) if (n && typeof n === "object") this.children.push(n);
  }
  addEventListener(type, fn) {
    (this._listeners[type] ||= []).push(fn);
  }
  querySelector(sel) {
    if (sel === 'button[type="submit"]') {
      return this.children.find((c) => c.tagName === "BUTTON" && c.type === "submit") || null;
    }
    return null;
  }
  querySelectorAll() { return []; }
  async trigger(type, ev = { preventDefault() {} }) {
    const fns = this._listeners[type] || [];
    for (const fn of fns) { await fn(ev); }
  }
}

function findNodes(root, matchFn) {
  const out = [];
  (function walk(node) {
    if (!node || typeof node !== "object") return;
    if (matchFn(node)) out.push(node);
    for (const ch of node.children || []) walk(ch);
  })(root);
  return out;
}

function findButtons(root, matchFn) {
  return findNodes(root, (n) => n.tagName === "BUTTON" && matchFn(n));
}

function findById(root, targetId) {
  return findNodes(root, (n) => n.id === targetId)[0] || null;
}

function setupDoc(idMap, sessionInfo) {
  const body = new MockEl("body");
  const doc = {
    body,
    createElement: (tag) => new MockEl(tag),
    createTextNode: (txt) => {
      const n = new MockEl("#text");
      n.textContent = String(txt ?? "");
      return n;
    },
    getElementById: (id) => idMap[id] || null,
    querySelector: (sel) => {
      if (sel === 'meta[name="csrf-token"]') return { getAttribute: () => sessionInfo.csrf };
      if (sel === "main.container") return idMap["main-container"] || body;
      return null;
    },
    querySelectorAll: () => [],
    addEventListener: () => {},
  };
  globalThis.document = doc;
  globalThis.window = { location: { href: baseUrl + "/portal/" } };
  const realFetch = globalThis.__realFetch || globalThis.fetch;
  globalThis.__realFetch = realFetch;
  let fetchHook = null;
  globalThis.setFetchHook = (fn) => { fetchHook = fn; };
  globalThis.fetch = async (url, opts = {}) => {
    const target = String(url).startsWith("http") ? url : (baseUrl + url);
    if (fetchHook) fetchHook(String(url), opts);
    const mergedHeaders = { ...(opts.headers || {}), Cookie: "bao_sid=" + sessionInfo.token };
    return realFetch(target, { ...opts, headers: mergedHeaders });
  };
}

async function main() {
  const portalCommonSrc = fs.readFileSync(path.join(staticDir, "portal_common.js"), "utf8");
  const mediaChannelsSrc = fs.readFileSync(path.join(staticDir, "media_channels.js"), "utf8");
  const mediaTopicsSrc = fs.readFileSync(path.join(staticDir, "media_topics.js"), "utf8");
  const mediaPrefsSrc = fs.readFileSync(path.join(staticDir, "media_prefs.js"), "utf8");
  const usersSrc = fs.readFileSync(path.join(staticDir, "users.js"), "utf8");
  const appSrc = fs.readFileSync(path.join(staticDir, "app.js"), "utf8");

  // 1) Test BaoPortalCommon.apiJson raw-vs-object serialization behavior directly
  setupDoc({}, memberSession);
  new Function(portalCommonSrc)();
  assert(typeof globalThis.BaoPortalCommon.apiJson === "function", "BaoPortalCommon.apiJson missing");
  assert(typeof globalThis.BaoPortalCommon.withButtonBusy === "function", "BaoPortalCommon.withButtonBusy missing");

  // Verify non-string raw payloads (URLSearchParams, Uint8Array, ArrayBuffer) are NOT JSON.stringified
  let capturedBodies = [];
  const origFetch = globalThis.fetch;
  globalThis.fetch = async (_u, opts) => {
    capturedBodies.push({ body: opts.body, ctype: (opts.headers || {})["Content-Type"] });
    return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
  };
  const usp = new URLSearchParams({ k: "v" });
  const bytes = new Uint8Array([1, 2, 3]);
  const ab = new ArrayBuffer(4);
  await globalThis.BaoPortalCommon.apiJson("/x", { method: "POST", body: usp });
  await globalThis.BaoPortalCommon.apiJson("/x", { method: "POST", body: bytes });
  await globalThis.BaoPortalCommon.apiJson("/x", { method: "POST", body: ab });
  await globalThis.BaoPortalCommon.apiJson("/x", { method: "POST", body: { hello: "world" } });
  assert(capturedBodies[0].body instanceof URLSearchParams && !capturedBodies[0].ctype, "URLSearchParams preserved");
  assert(ArrayBuffer.isView(capturedBodies[1].body) && !capturedBodies[1].ctype, "TypedArray preserved");
  assert(capturedBodies[2].body instanceof ArrayBuffer && !capturedBodies[2].ctype, "ArrayBuffer preserved");
  assert(capturedBodies[3].body === '{"hello":"world"}' && capturedBodies[3].ctype === "application/json", "Plain object JSON-stringified");
  globalThis.fetch = async (url, _opts) => new Response("<html><body>502 Bad Gateway</body></html>", { status: 502, headers: { "Content-Type": "text/html" } });
  let gwErr = null;
  try { await globalThis.BaoPortalCommon.apiJson("/api/portal/devices"); } catch (e) { gwErr = e; }
  assert(gwErr && gwErr.code === "PORTAL_GATEWAY_HTML", "apiJson detects 502 HTML gateway response");
  const gwBanner = findById(document.body, "portal-api-guard-banner");
  assert(gwBanner && gwBanner.textContent.includes("重試"), "gateway error surfaces retry banner");

  globalThis.fetch = async (_url, _opts) => new Response("<html><form id=\"login-form\"></form></html>", { status: 200, headers: { "Content-Type": "text/html" } });
  let authErr = null;
  try { await globalThis.BaoPortalCommon.apiJson("/api/portal/devices"); } catch (e) { authErr = e; }
  assert(authErr && authErr.code === "PORTAL_AUTH_EXPIRED", "apiJson detects HTML login redirect response");
  const authBanner = findById(document.body, "portal-api-guard-banner");
  assert(authBanner && authBanner.textContent.includes("重新登入"), "auth expired surfaces re-login action");
  globalThis.fetch = origFetch;

  // 2) Real media_prefs.js + apiJson against live PortalRouter (member session)
  const mediaNodes = {
    "media-status": new MockEl("div", "media-status"),
    "mc-inline-status": new MockEl("div", "mc-inline-status"),
    "media-channel-form": new MockEl("form", "media-channel-form"),
    "mc-input": new MockEl("input", "mc-input"),
    "mc-alias": new MockEl("input", "mc-alias"),
    "mc-pinned": new MockEl("input", "mc-pinned"),
    "mc-preview-btn": new MockEl("button", "mc-preview-btn"),
    "mc-add-btn": new MockEl("button", "mc-add-btn"),
    "mc-open-search-btn": new MockEl("button", "mc-open-search-btn"),
    "media-channels-list": new MockEl("div", "media-channels-list"),
    "media-preview-box": new MockEl("div", "media-preview-box"),
    "media-topic-form": new MockEl("form", "media-topic-form"),
    "mt-name": new MockEl("input", "mt-name"),
    "mt-query": new MockEl("input", "mt-query"),
    "mt-min-dur": new MockEl("input", "mt-min-dur"),
    "mt-max-dur": new MockEl("input", "mt-max-dur"),
    "mt-skip-live": new MockEl("input", "mt-skip-live"),
    "mt-pinned": new MockEl("input", "mt-pinned"),
    "media-topics-list": new MockEl("div", "media-topics-list"),
    "media-block-form": new MockEl("form", "media-block-form"),
    "mb-type": new MockEl("select", "mb-type"),
    "mb-pattern": new MockEl("input", "mb-pattern"),
    "mb-label": new MockEl("input", "mb-label"),
    "media-blocks-list": new MockEl("div", "media-blocks-list"),
  };
  mediaNodes["mc-preview-btn"].textContent = "檢查頻道";
  mediaNodes["mc-add-btn"].type = "submit";
  mediaNodes["mc-add-btn"].textContent = "加入常聽頻道";
  mediaNodes["media-preview-box"].className = "section-gap-sm hidden";
  mediaNodes["mc-inline-status"].className = "status-banner hidden";
  const tpBtn = new MockEl("button"); tpBtn.type = "submit"; tpBtn.textContent = "新增主題";
  mediaNodes["media-topic-form"].appendChild(tpBtn);
  const blBtn = new MockEl("button"); blBtn.type = "submit"; blBtn.textContent = "新增過濾規則";
  mediaNodes["media-block-form"].appendChild(blBtn);

  setupDoc(mediaNodes, memberSession);
  new Function(portalCommonSrc)();
  new Function(mediaChannelsSrc)();
  new Function(mediaTopicsSrc)();
  new Function(mediaPrefsSrc)();

  globalThis.initMediaPage({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await new Promise((r) => setTimeout(r, 30));

  // 2a) Positive control: mc-preview-btn sends real JSON, toggles busy -> restored, renders preview & inline feedback
  mediaNodes["mc-input"].value = "@taiwanbar";
  let sawPreviewBusy = false;
  let sentPreviewBody = "";
  globalThis.setFetchHook((url, opts) => {
    if (url.includes("/channels/resolve")) {
      sentPreviewBody = opts.body;
      assert(mediaNodes["mc-preview-btn"].disabled === true, "previewBtn disabled while resolving");
      assert(mediaNodes["mc-preview-btn"].getAttribute("aria-busy") === "true", "previewBtn aria-busy while resolving");
      assert(mediaNodes["mc-preview-btn"].textContent === "正在查找頻道…", "previewBtn label while resolving");
      sawPreviewBusy = true;
    }
  });
  await mediaNodes["mc-preview-btn"].trigger("click");
  globalThis.setFetchHook(null);
  assert(sawPreviewBusy, "expected preview fetch hook");
  assert(sentPreviewBody === '{"input":"@taiwanbar","preview":true,"save":false}', "sent serialized resolve payload");
  assert(mediaNodes["mc-preview-btn"].disabled === false, "previewBtn re-enabled in finally");
  assert(mediaNodes["mc-preview-btn"].getAttribute("aria-busy") === null, "previewBtn aria-busy cleared");
  assert(mediaNodes["mc-preview-btn"].textContent === "檢查頻道", "previewBtn label restored");
  assert(!mediaNodes["media-preview-box"].classList.contains("hidden"), "preview box visible");
  assert(mediaNodes["media-preview-box"].textContent.includes("vidAtom0001"), "preview video rendered");
  assert(mediaNodes["mc-inline-status"].classList.contains("ok"), "inline status ok shown");

  // 2b) Error re-parse clears stale preview and restores button
  mediaNodes["mc-input"].value = "@nonexistent_xyz";
  await mediaNodes["mc-preview-btn"].trigger("click");
  assert(mediaNodes["mc-preview-btn"].disabled === false, "previewBtn restored on error");
  assert(mediaNodes["media-preview-box"].classList.contains("hidden"), "stale preview cleared on error");
  assert(mediaNodes["mc-inline-status"].classList.contains("err"), "inline error shown beside button");

  // 2c) Add channel, pin channel, add topic, add block
  mediaNodes["mc-input"].value = "@taiwanbar";
  mediaNodes["mc-alias"].value = "台灣吧";
  mediaNodes["mc-pinned"].checked = false;
  await mediaNodes["media-channel-form"].trigger("submit");
  assert(mediaNodes["media-channels-list"].textContent.includes("Taiwan Bar"), "added channel rendered");

  const pinBtns = findButtons(mediaNodes["media-channels-list"], (b) => b.textContent === "設為最愛");
  assert(pinBtns.length === 1, "pin button rendered");
  let sawPinBusy = false;
  globalThis.setFetchHook((url, opts) => {
    if (opts.method === "PATCH" && url.includes("/api/portal/media/channels/")) {
      assert(typeof opts.body === "string" && JSON.parse(opts.body).pinned === true, "pin body JSON serialized");
      assert(pinBtns[0].disabled === true && pinBtns[0].getAttribute("aria-busy") === "true", "pinBtn busy state");
      sawPinBusy = true;
    }
  });
  await pinBtns[0].trigger("click");
  globalThis.setFetchHook(null);
  assert(sawPinBusy, "pin PATCH executed");
  assert(pinBtns[0].disabled === false && pinBtns[0].getAttribute("aria-busy") === null, "pinBtn restored");
  assert(mediaNodes["media-channels-list"].textContent.includes("已設最愛"), "channel flipped to pinned");

  // 2d) Floating YouTube Channel Search Card: open -> search -> preview -> subscribe -> close
  await mediaNodes["mc-open-search-btn"].trigger("click");
  const sModal = findById(document.body, "mc-search-modal");
  assert(sModal !== null, "floating search modal opened");
  const sForm = findById(sModal, "mc-search-form");
  const sQuery = findById(sModal, "mc-search-query");
  const sSubmit = findById(sModal, "mc-search-submit-btn");
  const sResults = findById(sModal, "mc-search-results");
  const sAlias = findById(sModal, "mc-search-alias");
  const sPinned = findById(sModal, "mc-search-pinned");
  const sClose = findById(sModal, "mc-search-close-btn");
  assert(sForm && sQuery && sSubmit && sResults && sAlias && sPinned && sClose, "modal controls built");

  sQuery.value = "理財";
  let sawSearchBusy = false;
  let sentSearchBody = "";
  globalThis.setFetchHook((url, opts) => {
    if (url.includes("/api/portal/media/channels/search")) {
      sentSearchBody = opts.body;
      assert(sSubmit.disabled === true && sSubmit.getAttribute("aria-busy") === "true", "search btn busy");
      sawSearchBusy = true;
    }
  });
  await sForm.trigger("submit");
  globalThis.setFetchHook(null);
  assert(sawSearchBusy, "channel search POST executed");
  assert(sentSearchBody === '{"query":"理財","limit":6}', "search payload serialized");
  assert(sSubmit.disabled === false && sSubmit.getAttribute("aria-busy") === null, "search btn restored");
  assert(sResults.textContent.includes("理財達人秀 EBCmoneyshow"), "search result rendered");
  assert(sResults.textContent.includes("台股今日亮點"), "sample video rendered");

  // Already-subscribed Taiwan Bar shows disabled "已加入"; new EBC shows "加入常聽頻道"
  const alreadyBtns = findButtons(sResults, (b) => b.textContent === "已加入");
  const joinBtns = findButtons(sResults, (b) => b.textContent === "加入常聽頻道");
  assert(alreadyBtns.length === 1 && alreadyBtns[0].disabled === true, "existing channel marked 已加入");
  assert(joinBtns.length === 1 && joinBtns[0].disabled === false, "new channel ready to subscribe");

  // Preview videos inside modal row
  const modalPreviewBtns = findButtons(sResults, (b) => b.textContent === "預覽近期影片");
  assert(modalPreviewBtns.length === 2, "preview buttons rendered");
  await modalPreviewBtns[1].trigger("click");
  assert(sResults.textContent.includes("vidAtom0001"), "preview videos rendered inline inside search card");

  // Subscribe with optional alias & pinned -> fast-path POST + button remains disabled "已加入" after withButtonBusy
  sAlias.value = "達人秀";
  sPinned.checked = true;
  let sentSubBody = "";
  globalThis.setFetchHook((url, opts) => {
    if (url === "/api/portal/media/channels" && opts.method === "POST") {
      sentSubBody = opts.body;
    }
  });
  await joinBtns[0].trigger("click");
  globalThis.setFetchHook(null);
  const subObj = JSON.parse(sentSubBody);
  assert(subObj.channel_id === "UCQvsuaih5lE0n_Ne54nNezg", "canonical channel_id fast-path posted");
  assert(subObj.alias === "達人秀" && subObj.pinned === true, "optional alias & pinned passed");
  assert(joinBtns[0].textContent === "已加入" && joinBtns[0].disabled === true, "subscribed button stays disabled after withButtonBusy");
  assert(mediaNodes["media-channels-list"].textContent.includes("理財達人秀 EBCmoneyshow"), "main channels list refreshed");

  // Close modal removes it cleanly from document.body
  await sClose.trigger("click");
  assert(findById(document.body, "mc-search-modal") === null, "modal removed cleanly on close");

  mediaNodes["mt-name"].value = "財經新聞";
  mediaNodes["mt-query"].value = "台股 盤後";
  mediaNodes["mt-min-dur"].value = "60";
  mediaNodes["mt-max-dur"].value = "1800";
  mediaNodes["mt-skip-live"].checked = true;
  mediaNodes["mt-pinned"].checked = true;
  await mediaNodes["media-topic-form"].trigger("submit");
  const topicNames = findNodes(mediaNodes["media-topics-list"], (n) => n.classList && n.classList.contains("topic-cell-name"));
  assert(topicNames.some((inp) => inp.value === "財經新聞"), "topic Excel row rendered after submit");

  mediaNodes["mb-type"].value = "keyword";
  mediaNodes["mb-pattern"].value = "業配";
  mediaNodes["mb-label"].value = "廣告";
  await mediaNodes["media-block-form"].trigger("submit");
  assert(mediaNodes["media-blocks-list"].textContent.includes("業配"), "block rendered after submit");

  // 3) Real users.js + apiJson against live PortalRouter (owner session)
  const userNodes = {
    "users-status": new MockEl("div", "users-status"),
    "users-list": new MockEl("div", "users-list"),
    "users-invites-list": new MockEl("div", "users-invites-list"),
    "users-new-invite-box": new MockEl("div", "users-new-invite-box"),
    "users-refresh-btn": new MockEl("button", "users-refresh-btn"),
    "users-create-invite-btn": new MockEl("button", "users-create-invite-btn"),
  };
  userNodes["users-new-invite-box"].className = "callout hidden";
  userNodes["users-create-invite-btn"].textContent = "產生新邀請碼";
  userNodes["users-refresh-btn"].textContent = "重新整理";

  setupDoc(userNodes, ownerSession);
  new Function(portalCommonSrc)();
  new Function(usersSrc)();
  globalThis.initUsersPage({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await new Promise((r) => setTimeout(r, 40));

  // Toggle alice ytlite_entitled (true -> false)
  const ytBtns = findButtons(userNodes["users-list"], (b) => b.textContent.startsWith("可使用 YouTube 播放：開啟"));
  assert(ytBtns.length >= 2, "expected owner & alice ytlite buttons");
  const aliceYtBtn = ytBtns[1];
  let sawYtBusy = false;
  globalThis.setFetchHook((url, opts) => {
    if (opts.method === "PATCH" && url.includes("/api/portal/admin/users/")) {
      assert(typeof opts.body === "string" && JSON.parse(opts.body).ytlite_entitled === false, "patch ytlite body JSON serialized");
      assert(aliceYtBtn.disabled === true && aliceYtBtn.getAttribute("aria-busy") === "true", "ytBtn busy during PATCH");
      sawYtBusy = true;
    }
  });
  await aliceYtBtn.trigger("click");
  globalThis.setFetchHook(null);
  assert(sawYtBusy, "alice PATCH executed");
  assert(aliceYtBtn.disabled === false && aliceYtBtn.getAttribute("aria-busy") === null, "ytBtn restored in finally");
  assert(userNodes["users-list"].textContent.includes("可使用 YouTube 播放：關閉"), "alice entitlement updated in UI");

  // Disable last owner (returns 409) -> busy state MUST still be cleaned up in finally + error banner shown
  const ownerDisableBtns = findButtons(userNodes["users-list"], (b) => b.textContent === "停用帳號");
  assert(ownerDisableBtns.length >= 1, "owner disable button present");
  await ownerDisableBtns[0].trigger("click");
  assert(ownerDisableBtns[0].disabled === false, "disableBtn re-enabled after 409 error");
  assert(ownerDisableBtns[0].getAttribute("aria-busy") === null, "disableBtn aria-busy cleared after error");
  assert(ownerDisableBtns[0].textContent === "停用帳號", "disableBtn text restored after error");
  assert(userNodes["users-status"].classList.contains("err"), "error banner shown for last owner guard");

  // Generate invite button busy state & JSON POST
  let sawInviteBusy = false;
  globalThis.setFetchHook((url, opts) => {
    if (opts.method === "POST" && url.includes("/api/portal/admin/invites")) {
      assert(typeof opts.body === "string" && Number(JSON.parse(opts.body).ttl_s) === 7 * 86400, "invite body JSON serialized");
      assert(userNodes["users-create-invite-btn"].disabled === true && userNodes["users-create-invite-btn"].getAttribute("aria-busy") === "true", "invite btn busy");
      sawInviteBusy = true;
    }
  });
  await userNodes["users-create-invite-btn"].trigger("click");
  globalThis.setFetchHook(null);
  assert(sawInviteBusy, "invite POST executed");
  assert(userNodes["users-create-invite-btn"].disabled === false, "invite btn restored");
  assert(userNodes["users-create-invite-btn"].textContent === "產生新邀請碼", "invite btn label restored");
  assert(!userNodes["users-new-invite-box"].classList.contains("hidden"), "invite code box revealed");
  assert(userNodes["users-new-invite-box"].textContent.includes("BAO-"), "invite code rendered");

  // 4) Verify app.js dynamic import error surfacing helper
  const mediaBanner = new MockEl("div", "media-status");
  mediaBanner.className = "status-banner hidden";
  setupDoc({ "media-status": mediaBanner }, memberSession);
  new Function(portalCommonSrc)();
  const errFnStart = appSrc.indexOf("function surfaceImportError");
  const errFnEnd = appSrc.indexOf('document.addEventListener("DOMContentLoaded"');
  const surfaceImportError = new Function(appSrc.slice(errFnStart, errFnEnd) + "; return surfaceImportError;")();
  surfaceImportError(["media-status", "mc-inline-status"], "media_prefs.js", new Error("network timeout"));
  assert(mediaBanner.classList.contains("err") && mediaBanner.textContent.includes("media_prefs.js"), "import error surfaced");

  console.log("JS_TO_ROUTER_E2E_OK");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
                res = subprocess.run(
                    [
                        node,
                        "-e",
                        driver,
                        base_url,
                        static_dir,
                        json.dumps({"token": tok_mem, "csrf": ctx_mem.csrf_token}),
                        json.dumps({"token": tok_owner, "csrf": ctx_owner.csrf_token}),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertIn("JS_TO_ROUTER_E2E_OK", res.stdout)

                # Confirm persisted SQLite state from real JS interactions
                prefs = rt.media_prefs.list_preferences(member.user_id)
                self.assertEqual(len(prefs["channels"]), 2)
                by_cid = {c["channel_id"]: c for c in prefs["channels"]}
                self.assertTrue(by_cid["UC_x5XG1OV2P6uZZ5FSM9Ttw"]["pinned"])
                self.assertEqual(by_cid["UC_x5XG1OV2P6uZZ5FSM9Ttw"]["alias"], "台灣吧")
                self.assertTrue(by_cid["UCQvsuaih5lE0n_Ne54nNezg"]["pinned"])
                self.assertEqual(by_cid["UCQvsuaih5lE0n_Ne54nNezg"]["alias"], "達人秀")
                self.assertEqual(len(prefs["topics"]), 1)
                self.assertEqual(prefs["topics"][0]["topic_name"], "財經新聞")
                self.assertEqual(len(prefs["blocks"]), 1)
                self.assertEqual(prefs["blocks"][0]["pattern"], "業配")

                users_after = {u["username"]: u for u in rt.auth.list_users(actor_user_id=owner.user_id)}
                self.assertFalse(users_after["alice"]["ytlite_entitled"])
                invites = rt.auth.list_invites(actor_user_id=owner.user_id)
                self.assertGreaterEqual(len(invites), 1)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
