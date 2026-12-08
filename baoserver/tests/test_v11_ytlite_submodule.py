"""Tests for vendor/ytlite ytlite_core submodule, bridge, discovery APIs, curation JS & deploy docs (TV-1..TV-6)."""
from __future__ import annotations

import ast
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from baoserver.core.config import BaoConfig
from baoserver.portal import playlist_helpers
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.range_proxy import StandaloneAudioStream
from baoserver.providers.media.ytlite import YtliteError
from baoserver.providers.media.ytlite_bridge import YtliteCoreBridge

_HAS_HTTPX = importlib.util.find_spec("httpx") is not None


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-v11-ytlite-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _FakeAsyncCoreClient:
    def __init__(self, calls: list[tuple[str, Any]]) -> None:
        self.calls = calls
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        await self.aclose()

    async def aclose(self):
        self.closed = True

    async def search_videos(self, query: str, *, page: int = 1, limit: int = 20):
        self.calls.append(("search", query, page, limit))
        vid1 = "dQw4w9WgXcQ" if page == 1 else f"pg{page}VidOne001"
        vid2 = "9bZkp7q19f0" if page == 1 else f"pg{page}VidTwo002"
        tracks = [
            {"video_id": vid1, "title": f"{query} One p{page}", "author": "Ch1", "author_id": "UC1", "length_seconds": 185},
            {"video_id": vid2, "title": f"{query} Two p{page}", "author": "Ch2", "author_id": "UC2", "length_seconds": 212},
        ]
        return SimpleNamespace(query=query, page=page, limit=limit, has_more=(page == 1), tracks=tracks, source="mock")

    async def get_video_metadata(self, vid: str):
        self.calls.append(("video", vid))
        return {"video_id": vid, "title": f"Video {vid}", "author": "Solo", "author_id": "UC9", "length_seconds": 140, "source": "mock"}

    async def get_channel_details(self, target: str):
        self.calls.append(("channel", target))
        return {
            "channel_id": "UC_DEMO_CH",
            "title": "Demo Channel",
            "handle": target,
            "avatar": "",
            "videos": [{"video_id": "dQw4w9WgXcQ", "title": "Ch Upload 1", "author": "Demo Channel", "length_seconds": 120}],
            "source": "mock",
        }

    async def get_channel_playlists(self, target: str):
        self.calls.append(("channel_pls", target))
        return [{"playlist_id": "PLdemoChan01", "title": "Kids Mix", "video_count": 5, "author": "Demo Channel"}]

    async def search_playlists(self, query: str, *, page: int = 1, limit: int = 10):
        self.calls.append(("search_playlists", query, page, limit))
        pls = [
            {
                "playlist_id": "PLpub01DemoList",
                "title": f"{query} 熱門合輯",
                "thumbnail": "",
                "video_count": 12,
                "author": "KidsOfficial",
                "author_id": "UCkids",
            },
        ]
        return SimpleNamespace(query=query, page=page, limit=limit, has_more=False, playlists=pls[:limit], source="mock")

    async def search_catalog(self, query: str, *, page: int = 1, limit: int = 20, playlist_limit: int = 6):
        self.calls.append(("search_catalog", query, page, limit, playlist_limit))
        vids = await self.search_videos(query, page=page, limit=limit)
        pls = [] if playlist_limit == 0 else (await self.search_playlists(query, page=page, limit=playlist_limit)).playlists
        return SimpleNamespace(
            query=query, page=page, limit=limit, has_more=vids.has_more,
            tracks=vids.tracks, playlists=pls, source="mock",
        )

    async def get_playlist_details(self, pid: str, *, page: int = 1, max_tracks: int | None = None):
        self.calls.append(("playlist", pid, page, max_tracks))
        all_tracks = [
            {"video_id": "dQw4w9WgXcQ", "title": "Song Alpha", "author": "ChA", "length_seconds": 95},
            {"video_id": "9bZkp7q19f0", "title": "Song Beta", "author": "ChB", "length_seconds": 130},
        ]
        if max_tracks is not None:
            all_tracks = all_tracks[:max_tracks]
        return {
            "playlist_id": pid,
            "title": "Kids Favorites",
            "author": "Demo Channel",
            "video_count": 2,
            "tracks": all_tracks,
            "source": "mock",
        }


class V11YtliteSubmoduleTests(unittest.TestCase):
    @unittest.skipUnless(_HAS_HTTPX, "httpx not installed on system stdlib Python")
    def test_tv1_real_ytlite_core_mock_transport_and_zero_side_effects(self) -> None:
        import httpx

        def _handler(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if "/api/v1/search" in u and "type=playlist" in u:
                return httpx.Response(200, json=[
                    {"type": "playlist", "playlistId": "PLpubReal123", "title": "兒歌精選歌單", "author": "Kids", "authorId": "UCkids", "videoCount": 15}
                ])
            if "/api/v1/search" in u:
                return httpx.Response(200, json=[
                    {"type": "video", "videoId": "dQw4w9WgXcQ", "title": "兒歌精選", "author": "Kids", "authorId": "UCkids", "lengthSeconds": 123}
                ])
            if "/api/v1/playlists/PLtest123" in u:
                return httpx.Response(200, json={
                    "playlistId": "PLtest123",
                    "title": "童話歌單",
                    "author": "Kids",
                    "videoCount": 2,
                    "videos": [
                        {"videoId": "9bZkp7q19f0", "title": "小星星", "author": "Kids", "lengthSeconds": 88},
                        {"videoId": "dQw4w9WgXcQ", "title": "晚安曲", "author": "Kids", "lengthSeconds": 99},
                    ],
                })
            return httpx.Response(404, json={"error": "not mocked"})

        bridge = YtliteCoreBridge(
            invidious_url="https://invidious.local",
            transport=httpx.MockTransport(_handler),
            enable_ytdlp_fallback=False,
        )
        try:
            parsed = bridge.parse_youtube_url("https://www.youtube.com/playlist?list=PLtest123")
            self.assertEqual(parsed["kind"], "playlist")
            self.assertEqual(parsed["playlist_id"], "PLtest123")

            cat = bridge.search_catalog(user_id="u1", query="兒歌", page=1, playlist_limit=4)
            self.assertEqual(len(cat["tracks"]), 1)
            self.assertEqual(cat["tracks"][0].video_id, "dQw4w9WgXcQ")
            self.assertEqual(cat["playlists"][0]["playlist_id"], "PLpubReal123")

            bounded = bridge.get_playlist_details(user_id="u1", playlist_id="PLtest123", page=1, max_tracks=1)
            self.assertEqual(len(bounded["tracks"]), 1)
            self.assertEqual(bounded["video_count"], 2)

            res = bridge.resolve_url(user_id="u1", url="https://www.youtube.com/playlist?list=PLtest123")
            self.assertEqual(res["kind"], "playlist")
            self.assertEqual(res["tracks"][0].video_id, "9bZkp7q19f0")
            self.assertEqual(res["tracks"][0].length_seconds, 88)
        finally:
            bridge.close()

    def test_tv1_unavailable_without_runtime_deps_and_tv2_tenant_cache_and_zero_upward_imports(self) -> None:
        # Verify zero upward imports in ytlite_bridge.py AST
        bridge_src = pathlib.Path("baoserver/providers/media/ytlite_bridge.py").read_text(encoding="utf-8")
        tree = ast.parse(bridge_src)
        for node in ast.walk(tree):
            mods = [node.module] if isinstance(node, ast.ImportFrom) and node.module else ([a.name for a in node.names] if isinstance(node, ast.Import) else [])
            for m in mods:
                self.assertFalse(m.startswith(("baoserver.agent", "baoserver.portal", "baoserver.edge")), f"upward import {m}")

        if not _HAS_HTTPX:
            raw_bridge = YtliteCoreBridge()
            try:
                with self.assertRaises(YtliteError) as ctx_err:
                    raw_bridge.search_videos(user_id="u1", query="童話故事")
                self.assertEqual(ctx_err.exception.code, "YTLITE_CORE_UNAVAILABLE")
            finally:
                raw_bridge.close()

        # TV-2: DI client_factory proves tenant-isolated cache keys (no cross-user cache leakage)
        calls: list[tuple[str, Any]] = []
        bridge = YtliteCoreBridge(client_factory=lambda: _FakeAsyncCoreClient(calls), cache_ttl_s=60.0)
        try:
            r1 = bridge.search_videos(user_id="user_a", query="童話故事", page=1)
            r2 = bridge.search_videos(user_id="user_a", query="童話故事", page=1)
            r3 = bridge.search_videos(user_id="user_b", query="童話故事", page=1)
            self.assertEqual(len(r1["tracks"]), 2)
            self.assertEqual(len(r2["tracks"]), 2)
            self.assertEqual(len(r3["tracks"]), 2)
            self.assertEqual(len(calls), 2, "user_a repeat hits cache; user_b must miss and fetch isolated")

            c_a = bridge.search_catalog(user_id="user_a", query="睡前故事", page=1, playlist_limit=3)
            c_a2 = bridge.search_catalog(user_id="user_a", query="睡前故事", page=1, playlist_limit=3)
            c_b = bridge.search_catalog(user_id="user_b", query="睡前故事", page=1, playlist_limit=3)
            self.assertEqual(c_a["playlists"][0]["playlist_id"], "PLpub01DemoList")
            self.assertEqual(c_a2["playlists"][0]["playlist_id"], "PLpub01DemoList")
            self.assertEqual(c_b["playlists"][0]["playlist_id"], "PLpub01DemoList")
            p_lim1 = bridge.get_playlist_details(user_id="user_a", playlist_id="PLdemo", page=1, max_tracks=1)
            p_lim2 = bridge.get_playlist_details(user_id="user_a", playlist_id="PLdemo", page=1, max_tracks=2)
            self.assertEqual(len(p_lim1["tracks"]), 1)
            self.assertEqual(len(p_lim2["tracks"]), 2)
        finally:
            bridge.close()

    def test_tv3_tv4_discovery_routes_playlist_curation_and_mcp_tools(self) -> None:
        td = _scratch_dir("tv3-tv4")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            calls: list[tuple[str, Any]] = []
            bridge = YtliteCoreBridge(client_factory=lambda: _FakeAsyncCoreClient(calls))
            rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_bridge=bridge)
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", ytlite_entitled=True)
                member = rt.auth.create_user("xixi_mom", "MemberPass!123", role="member", ytlite_entitled=True)
                restricted = rt.auth.create_user("no_yt", "NoYtPass!123", role="member", ytlite_entitled=False)

                raw_m, ctx_m = rt.sessions.create_session(member.user_id)
                raw_o, _ = rt.sessions.create_session(owner.user_id)
                raw_r, _ = rt.sessions.create_session(restricted.user_id)
                router = PortalRouter(rt)

                # Non-owner entitled member can search/browse/curate but is blocked from /api/portal/admin/ytlite/*
                r_adm = router.handle("GET", "/api/portal/admin/ytlite/config", {"Cookie": f"bao_sid={raw_m}"})
                self.assertEqual(r_adm.status, 403)
                r_no_yt = router.handle("GET", "/api/portal/ytlite/search?q=兒歌", {"Cookie": f"bao_sid={raw_r}"})
                self.assertEqual(r_no_yt.status, 403)

                # TV-4: Member creates 希希歌單 & batch adds 2 tracks
                r_pl = router.handle(
                    "POST", "/api/portal/playlists",
                    {"Cookie": f"bao_sid={raw_m}", "X-CSRF-Token": ctx_m.csrf_token, "Content-Type": "application/json"},
                    json.dumps({"name": "希希歌單"}).encode("utf-8"),
                )
                self.assertEqual(r_pl.status, 201)
                pid = json.loads(r_pl.body)["playlist"]["playlist_id"]

                # Owner cannot add/read member's private playlist (404)
                r_other = router.handle("GET", f"/api/portal/playlists/{pid}", {"Cookie": f"bao_sid={raw_o}"})
                self.assertEqual(r_other.status, 404)

                # TV-3: Search page=2, playlist resolve, channel browse (mocked parse_youtube_url only if httpx absent)
                if not _HAS_HTTPX:
                    bridge.parse_youtube_url = lambda u: {"kind": "playlist", "playlist_id": "PLtest123", "raw": u}  # type: ignore[method-assign]

                r_s2 = router.handle("GET", f"/api/portal/ytlite/search?q=%E5%85%92%E6%AD%8C&page=1&include_playlists=1&playlist_id={pid}", {"Cookie": f"bao_sid={raw_m}"})
                self.assertEqual(r_s2.status, 200)
                s2_json = json.loads(r_s2.body)
                self.assertTrue(s2_json["has_more"])
                self.assertTrue(all(isinstance(t["length_seconds"], int) and not t["already_in_playlist"] for t in s2_json["tracks"]))
                self.assertEqual(s2_json["playlists"][0]["playlist_id"], "PLpub01DemoList")

                r_pl_lim = router.handle("GET", "/api/portal/ytlite/playlist/PLpub01DemoList?page=1&max_tracks=1", {"Cookie": f"bao_sid={raw_m}"})
                self.assertEqual(r_pl_lim.status, 200)
                pl_lim_json = json.loads(r_pl_lim.body)
                self.assertEqual(len(pl_lim_json["tracks"]), 1)
                self.assertEqual(pl_lim_json["video_count"], 2)

                # TV-4: /api/portal/media/import omitting create_playlist_name defaults to native resolved title
                if _HAS_HTTPX:
                    r_imp_native = router.handle(
                        "POST", "/api/portal/media/import",
                        {"Cookie": f"bao_sid={raw_m}", "X-CSRF-Token": ctx_m.csrf_token, "Content-Type": "application/json"},
                        json.dumps({"source": "https://www.youtube.com/playlist?list=PLpub01DemoList"}).encode("utf-8"),
                    )
                    self.assertEqual(r_imp_native.status, 200)
                    imp_native_json = json.loads(r_imp_native.body)
                    self.assertEqual(imp_native_json["playlist"]["name"], "Kids Favorites")
                    self.assertEqual(imp_native_json["added_count"], 2)

                # Batch add 2 tracks -> already_in_playlist flips true
                r_add = router.handle(
                    "POST", f"/api/portal/playlists/{pid}/items",
                    {"Cookie": f"bao_sid={raw_m}", "X-CSRF-Token": ctx_m.csrf_token, "Content-Type": "application/json"},
                    json.dumps({"items": s2_json["tracks"]}).encode("utf-8"),
                )
                self.assertEqual(r_add.status, 201)
                add_json = json.loads(r_add.body)
                self.assertEqual(add_json["added_count"], 2)
                self.assertEqual(set(add_json["existing_video_ids"]), {"dQw4w9WgXcQ", "9bZkp7q19f0"})

                r_s_after = router.handle("GET", f"/api/portal/ytlite/search?q=%E5%85%92%E6%AD%8C&page=1&playlist_id={pid}", {"Cookie": f"bao_sid={raw_m}"})
                self.assertTrue(all(t["already_in_playlist"] for t in json.loads(r_s_after.body)["tracks"]))

                r_res = router.handle(
                    "POST", "/api/portal/ytlite/resolve",
                    {"Cookie": f"bao_sid={raw_m}", "X-CSRF-Token": ctx_m.csrf_token, "Content-Type": "application/json"},
                    json.dumps({"url": "https://www.youtube.com/playlist?list=PLtest123", "playlist_id": pid}).encode("utf-8"),
                )
                self.assertEqual(r_res.status, 200)
                self.assertEqual(json.loads(r_res.body)["kind"], "playlist")

                r_ch = router.handle("GET", "/api/portal/ytlite/channel/@demo", {"Cookie": f"bao_sid={raw_m}"})
                self.assertEqual(r_ch.status, 200)
                self.assertEqual(json.loads(r_ch.body)["playlists"][0]["playlist_id"], "PLdemoChan01")

                # T5 MCP tools: bao_search_youtube + bao_add_playlist_track under media scope
                rt.registry.bind_device("dev-m1", user_id=member.user_id)
                rt.agents.require_reauth(ctx_m, password="MemberPass!123")
                ag = rt.agents.create_agent(member.user_id, display_name="Curator", devids=["dev-m1"], scopes=["media"])
                r_init = router.handle("POST", "/portal/mcp", {"Authorization": f"Bearer {ag.token}", "Content-Type": "application/json"}, b'{"jsonrpc":"2.0","id":1,"method":"initialize"}')
                msid = r_init.headers["Mcp-Session-Id"]
                r_ms = router.handle(
                    "POST", "/portal/mcp",
                    {"Authorization": f"Bearer {ag.token}", "Mcp-Session-Id": msid, "Content-Type": "application/json"},
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "bao_search_youtube", "arguments": {"query": "童話", "playlist_id": pid}}}).encode("utf-8"),
                )
                self.assertEqual(r_ms.status, 200)
                self.assertEqual(len(json.loads(r_ms.body)["result"]["structuredContent"]["tracks"]), 2)

                r_ma = router.handle(
                    "POST", "/portal/mcp",
                    {"Authorization": f"Bearer {ag.token}", "Mcp-Session-Id": msid, "Content-Type": "application/json"},
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bao_add_playlist_track", "arguments": {"playlist_id": pid, "video_id": "abc123XYZ00", "title": "New Song", "length_seconds": 99}}}).encode("utf-8"),
                )
                self.assertEqual(json.loads(r_ma.body)["result"]["structuredContent"]["added_count"], 1)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv5_tv6_curation_js_dual_mount_e2e_and_deploy_docs(self) -> None:
        # TV-6: verify submodule SHA + deploy/lxc/README.md packaging guide
        sub_sha = subprocess.check_output(["git", "-C", "vendor/ytlite", "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(sub_sha, "249e9c3edc912fa7242488c0f00170c98eb446bd")
        readme = pathlib.Path("deploy/lxc/README.md").read_text(encoding="utf-8")
        for token in ("vendor/ytlite/ytlite_core", "git archive", "httpx>=0.25", "yt-dlp>=2026.11.23", "deno", "ffmpeg"):
            self.assertIn(token, readme)

        node = shutil.which("node")
        if node is None:
            self.skipTest("node required for TV-5 JS E2E")
        td = _scratch_dir("tv5-e2e")
        srv = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            calls: list[tuple[str, Any]] = []
            bridge = YtliteCoreBridge(client_factory=lambda: _FakeAsyncCoreClient(calls))
            rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_bridge=bridge)
            try:
                owner = rt.auth.create_user("cur_owner", "OwnerPass!123", role="owner", ytlite_entitled=True)
                rt.registry.bind_device("dev-cur-1", user_id=owner.user_id)
                tok, ctx = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt)

                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, *args): pass
                    def _handle(self, m: str) -> None:
                        n = int(self.headers.get("Content-Length") or "0")
                        b = self.rfile.read(n) if n > 0 else b""
                        r = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                        self.send_response(r.status); self.send_header("Content-Type", r.content_type)
                        self.send_header("Content-Length", str(len(r.body))); self.end_headers()
                        if r.body: self.wfile.write(r.body)
                    def do_GET(self): self._handle("GET")
                    def do_POST(self): self._handle("POST")

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_address[1]}"
                static_dir = os.path.abspath("baoserver/portal/static")
                auth_json = json.dumps({"token": tok, "csrf": ctx.csrf_token, "devid": "dev-cur-1"})

                driver = r"""
const fs = require('fs');
const path = require('path');
const [baseUrl, staticDir, authRaw] = process.argv.slice(1);
const auth = JSON.parse(authRaw);
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => rf(String(u).startsWith('http') ? u : baseUrl + u, {
  ...opts, headers: { ...(opts.headers || {}), Cookie: 'bao_sid=' + auth.token },
});
class El {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = []; this._l = {}; this._attrs = {};
    this._text = ''; this.value = ''; this.checked = false; this.disabled = false; this.hidden = false; this.className = '';
  }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(' ') : this._text; }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  appendChild(c) { if (c && typeof c === 'object') this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
globalThis.Option = function(l, v) { const o = new El('option'); o.textContent = l; o.value = v; return o; };
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const nodes = {
  'media-status': new El('div', 'media-status'),
  'studio-playlists-root': new El('div', 'studio-playlists-root'),
  'studio-discover-root': new El('div', 'studio-discover-root'),
  'studio-history-root': new El('div', 'studio-history-root'),
  'ytlite-curation-root': new El('div', 'ytlite-curation-root'),
  'global-playback-dock': new El('div', 'global-playback-dock'),
};
globalThis.document = {
  body: new El('body'),
  createElement: (t) => new El(t),
  createElementNS: (_ns, t) => new El(t),
  getElementById: (id) => nodes[id] || findAll(nodes['studio-playlists-root'], (x) => x.id === id)[0] || findAll(nodes['studio-discover-root'], (x) => x.id === id)[0] || findAll(nodes['ytlite-curation-root'], (x) => x.id === id)[0] || null,
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};
async function run() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'ytlite_curation_preview.js', 'ytlite_curation.js', 'playback_studio.js']) {
    new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  }
  const c = globalThis.BaoPortalCommon;
  globalThis.BaoStickyPlayer = { playBrowserTrack: () => {} };
  globalThis.initPlaybackStudio({ statusEl: nodes['media-status'], apiJson: c.apiJson, setBanner: c.setBanner, confirmModal: async () => true, withButtonBusy: c.withButtonBusy, getActiveDevid: () => auth.devid });
  await new Promise((r) => setTimeout(r, 40));

  // Quick-create 希希歌單 inline
  const newInp = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-new-pl-name')[0];
  const newBtn = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-new-pl-btn')[0];
  newInp.value = '希希歌單';
  await newBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));

  // Verify #studio-playlists-root does NOT duplicate omni-search or 📌 cache-pin; guides to #discover
  assert(!findAll(nodes['studio-playlists-root'], (n) => n.id === 'studio-omni-query').length, 'playlists page has no duplicate omni search');
  assert(!nodes['studio-playlists-root'].textContent.includes('📌'), 'playlists page has no shared cache pin button');
  assert(findAll(nodes['studio-playlists-root'], (n) => n.tagName === 'A' && (n.href === '#discover' || n.getAttribute('href') === '#discover')).length === 1, 'playlists renders CTA link to #discover');

  // Search via #disc-search-query + #disc-search-btn -> renders public playlists + tracks, expand & 1-click import, then add track
  const qInp = findAll(nodes['studio-discover-root'], (n) => n.id === 'disc-search-query')[0];
  const sForm = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'FORM')[0];
  qInp.value = '兒歌';
  await sForm.trigger('submit');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['studio-discover-root'].textContent.includes('兒歌 熱門合輯'), 'rendered public playlists');
  assert(nodes['studio-discover-root'].textContent.includes('兒歌 One p1'), 'rendered search results');

  // Verify in-browser preview button directly on track row (icon-only with tooltip) + toggle stop without speaker side-effects
  const prevBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && (n.getAttribute('data-tooltip') || '').includes('網頁試聽'))[0];
  assert(Boolean(prevBtn) && prevBtn.textContent.trim() === '' && String(prevBtn.className || '').split(/\s+/).includes('btn-icon-only'), 'rendered icon-only 網頁試聽 button on track row');
  await prevBtn.trigger('click');
  const prevAudio = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'AUDIO')[0];
  assert(Boolean(prevAudio && String(prevAudio.src || '').includes('/api/portal/ytlite/preview/')), 'persistent inline <audio> wired to /api/portal/ytlite/preview/');
  const activeStopRowBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.getAttribute('data-tooltip') === '停止試聽')[0];
  assert(Boolean(activeStopRowBtn) && activeStopRowBtn.textContent.trim() === '', 'toggle shows icon-only stop tooltip while previewing');
  const stopBtn = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-preview-stop')[0];
  assert(Boolean(stopBtn), 'rendered persistent #cur-preview-stop');
  await stopBtn.trigger('click');
  assert(!prevAudio.src, 'stopping preview clears audio src cleanly');

  const expBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.textContent.includes('展開曲目'))[0];
  assert(Boolean(expBtn), 'rendered expand playlist button');
  await expBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['studio-discover-root'].textContent.includes('Song Alpha'), 'rendered expanded playlist tracks');

  // Verify choosing __new__ without a name refuses silent auto-creation and preserves playlist count
  const discSel = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-target-playlist')[0];
  assert(Boolean(discSel) && discSel.children.some((o) => o.value === '__new__'), 'discovery selector includes __new__ option');
  const beforePls = await c.apiJson('/api/portal/playlists');
  discSel.value = '__new__';
  await discSel.trigger('change');
  const addNewEmpty = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.getAttribute('data-tooltip') === '建立並加到新播放清單')[0];
  assert(Boolean(addNewEmpty) && addNewEmpty.textContent.trim() === '', 'selecting __new__ shows icon-only 建立並加到新播放清單 button');
  await addNewEmpty.trigger('click');
  const afterPls = await c.apiJson('/api/portal/playlists');
  assert(afterPls.playlists.length === beforePls.playlists.length, 'must not auto-create playlist when __new__ name is blank');
  assert(nodes['media-status'].textContent.includes('請先輸入新播放清單名稱'), 'empty __new__ warns user cleanly');

  const xixiOpt = discSel.children.find((o) => o.textContent.includes('希希歌單'));
  assert(Boolean(xixiOpt), 'target playlist option 希希歌單 exists');
  discSel.value = xixiOpt.value;
  await discSel.trigger('change');
  const addBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.getAttribute('data-tooltip') === '加到《希希歌單》')[0];
  assert(Boolean(addBtn) && addBtn.textContent.trim() === '', 'rendered icon-only + button with tooltip 加到《希希歌單》');
  await addBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['studio-discover-root'].textContent.includes('已加入'), 'rendered 已加入 badge');

  // Verify Load More appends page 2 cleanly on single discovery mount
  const moreBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.textContent.includes('載入更多'))[0];
  assert(Boolean(moreBtn), 'rendered Load More button');
  await moreBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['studio-discover-root'].textContent.includes('兒歌 One p2'), 'appended page 2');
  console.log('TV5_CURATION_DUAL_MOUNT_OK');
}
run().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run([node, "-e", driver, base_url, static_dir, auth_json], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertIn("TV5_CURATION_DUAL_MOUNT_OK", proc.stdout)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv7_ytlite_preview_stream_auth_range_and_ssrf_guard(self) -> None:
        td = _scratch_dir("tv7-preview")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            calls: list[tuple[str, Any]] = []
            mock_stream_url = ["https://redirector.googlevideo.com/videoplayback?id=secretToken99"]

            class _StreamCoreClient(_FakeAsyncCoreClient):
                async def resolve_audio_stream(self, vid: str):
                    self.calls.append(("resolve_audio_stream", vid))
                    return {"video_id": vid, "url": mock_stream_url[0], "mime_type": "audio/mp4"}

            bridge = YtliteCoreBridge(client_factory=lambda: _StreamCoreClient(calls))
            rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_bridge=bridge)
            try:
                owner = rt.auth.create_user("prev_owner", "OwnerPass!123", role="owner", ytlite_entitled=True)
                rt.registry.bind_device("dev-prev-1", user_id=owner.user_id)
                member = rt.auth.create_user("prev_mem", "MemberPass!123", role="member", ytlite_entitled=False)
                tok_o, _ = rt.sessions.create_session(owner.user_id)
                tok_m, _ = rt.sessions.create_session(member.user_id)
                router = PortalRouter(rt)

                self.assertEqual(router.handle("GET", "/api/portal/ytlite/preview/dQw4w9WgXcQ", {}, b"").status, 401)
                self.assertEqual(
                    router.handle("GET", "/api/portal/ytlite/preview/dQw4w9WgXcQ", {"Cookie": f"bao_sid={tok_m}"}, b"").status,
                    403,
                )
                self.assertEqual(
                    router.handle("GET", "/api/portal/ytlite/preview/bad$id", {"Cookie": f"bao_sid={tok_o}"}, b"").status,
                    400,
                )

                mock_stream_url[0] = "http://169.254.169.254/latest/meta-data"
                r_ssrf = router.handle("GET", "/api/portal/ytlite/preview/dQw4w9WgXcQ", {"Cookie": f"bao_sid={tok_o}"}, b"")
                self.assertEqual(r_ssrf.status, 502)

                mock_stream_url[0] = "https://redirector.googlevideo.com/videoplayback?id=secretToken99"
                seen_reqs: list[tuple[str, str]] = []

                class _FakeUpstreamResp:
                    def __init__(self, method: str) -> None:
                        self.status = 206
                        self.headers = {
                            "Content-Type": "audio/mp4",
                            "Content-Range": "bytes 0-15/1024",
                            "Content-Length": "16",
                        }
                        self._body = b"" if method == "HEAD" else b"0123456789ABCDEF"

                    def read(self, n: int = -1) -> bytes:
                        return self._body[:n] if n >= 0 else self._body

                    def __enter__(self):
                        return self

                    def __exit__(self, *_a):
                        return False

                def _fake_open(req, timeout=10.0):
                    seen_reqs.append((req.get_method(), req.get_header("Range") or ""))
                    return _FakeUpstreamResp(req.get_method())

                with mock.patch.object(playlist_helpers._PREVIEW_OPENER, "open", side_effect=_fake_open):
                    r_ok = router.handle(
                        "GET",
                        "/api/portal/ytlite/preview/dQw4w9WgXcQ",
                        {"Cookie": f"bao_sid={tok_o}", "Range": "bytes=0-15"},
                        b"",
                    )
                    r_head = router.handle(
                        "HEAD",
                        "/api/portal/ytlite/preview/dQw4w9WgXcQ",
                        {"Cookie": f"bao_sid={tok_o}", "Range": "bytes=0-15"},
                        b"",
                    )
                self.assertEqual(r_ok.status, 206)
                self.assertEqual(r_ok.content_type, "audio/mp4")
                self.assertEqual(r_ok.body, b"0123456789ABCDEF")
                self.assertEqual(r_ok.headers.get("Accept-Ranges"), "bytes")
                self.assertEqual(r_ok.headers.get("Cache-Control"), "no-store")
                self.assertEqual(r_ok.headers.get("Content-Range"), "bytes 0-15/1024")
                self.assertNotIn("Content-Length", r_ok.headers)
                self.assertNotIn("secretToken99", json.dumps(r_ok.headers))
                self.assertEqual(r_head.status, 206)
                self.assertEqual(r_head.body, b"")
                self.assertNotIn("Content-Length", r_head.headers)
                self.assertEqual(seen_reqs, [("GET", "bytes=0-15"), ("HEAD", "bytes=0-15")])
                self.assertIsNone(rt.playlists.get_playback_state("dev-prev-1"))

                # Open-ended Range: bytes=0- against >2MiB upstream must clamp upstream Range to bytes=0-2097151,
                # return len(body) <= 2097152, normalize Content-Range, and emit NO mismatched Content-Length header.
                big_total = 3 * 1024 * 1024
                big_payload = b"X" * big_total
                seen_big_reqs: list[tuple[str, str]] = []

                class _BigUpstreamResp:
                    def __init__(self) -> None:
                        self.status = 206
                        self.headers = {
                            "Content-Type": "audio/mp4",
                            "Content-Range": f"bytes 0-{big_total - 1}/{big_total}",
                            "Content-Length": str(big_total),
                        }

                    def read(self, n: int = -1) -> bytes:
                        return big_payload[:n] if n >= 0 else big_payload

                    def __enter__(self):
                        return self

                    def __exit__(self, *_a):
                        return False

                def _fake_big_open(req, timeout=10.0):
                    seen_big_reqs.append((req.get_method(), req.get_header("Range") or ""))
                    return _BigUpstreamResp()

                with mock.patch.object(playlist_helpers._PREVIEW_OPENER, "open", side_effect=_fake_big_open):
                    r_open = router.handle(
                        "GET",
                        "/api/portal/ytlite/preview/dQw4w9WgXcQ",
                        {"Cookie": f"bao_sid={tok_o}", "Range": "bytes=0-"},
                        b"",
                    )
                self.assertEqual(seen_big_reqs, [("GET", "bytes=0-2097151")])
                self.assertEqual(r_open.status, 206)
                self.assertLessEqual(len(r_open.body), 2097152)
                self.assertEqual(len(r_open.body), 2097152)
                self.assertEqual(r_open.headers.get("Content-Range"), f"bytes 0-2097151/{big_total}")
                self.assertNotIn("Content-Length", r_open.headers)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv8_search_dedup_canonical_edge_cases_and_tenant_isolation(self) -> None:
        calls: list[tuple[str, Any]] = []

        class _DupCoreClient(_FakeAsyncCoreClient):
            async def search_videos(self, query: str, *, page: int = 1, limit: int = 20):
                self.calls.append(("dup_search", query, page, limit))
                tracks = [
                    {"video_id": "vid_main_01", "title": "孤勇者 (Official Video)", "author": "Eason Chan", "length_seconds": 273},
                    {"video_id": "vid_main_01", "title": "孤勇者 Exact ID Dup", "author": "Eason Chan", "length_seconds": 273},
                    {"video_id": "vid_mv___02", "title": "孤勇者 [MV]", "author": "Eason Chan - Topic", "length_seconds": 273},
                    {"video_id": "vid_pure_03", "title": "孤勇者 【純享版】", "author": "Another Uploader", "length_seconds": 271},
                    {"video_id": "vid_full_04", "title": "孤勇者 （Lyrics）", "author": "LyricCh", "length_seconds": 275},
                    {"video_id": "vid_live_05", "title": "孤勇者 (Live)", "author": "Eason Chan", "length_seconds": 340},
                    {"video_id": "vid_part_06", "title": "晴天 (Part 1)", "author": "Jay", "length_seconds": 240},
                    {"video_id": "vid_part_07", "title": "晴天 (Part 2)", "author": "Jay", "length_seconds": 240},
                    {"video_id": "vid_cov__08", "title": "晴天", "author": "Artist A", "length_seconds": 240},
                    {"video_id": "vid_cov__09", "title": "晴天", "author": "Artist B", "length_seconds": 310},
                    {"video_id": "vid_pun__10", "title": "!!!", "author": "NoiseCh1", "length_seconds": 120},
                    {"video_id": "vid_pun__11", "title": "???", "author": "NoiseCh2", "length_seconds": 120},
                    {"video_id": "vid_noi__12", "title": "(Official Video)", "author": "NoiseCh3", "length_seconds": 150},
                    {"video_id": "vid_noi__13", "title": "[MV]", "author": "NoiseCh4", "length_seconds": 150},
                ]
                return SimpleNamespace(query=query, page=page, limit=limit, has_more=False, tracks=tracks[:limit], source="mock")

            async def search_playlists(self, query: str, *, page: int = 1, limit: int = 10):
                self.calls.append(("dup_pls", query, page, limit))
                pls = [
                    {"playlist_id": "PL_01", "title": "周杰倫精選 (Official)", "author": "UserA", "video_count": 20},
                    {"playlist_id": "PL_01", "title": "周杰倫精選 Exact Dup", "author": "UserA", "video_count": 20},
                    {"playlist_id": "PL_02", "title": "周杰倫精選【純享版】", "author": "UserA - Topic", "video_count": 20},
                    {"playlist_id": "PL_03", "title": "周杰倫精選", "author": "UserB", "video_count": 60},
                ]
                return SimpleNamespace(query=query, page=page, limit=limit, has_more=False, playlists=pls[:limit], source="mock")

        bridge = YtliteCoreBridge(client_factory=lambda: _DupCoreClient(calls), cache_ttl_s=60.0)
        try:
            # Verify dedup happens before truncating to limit=8
            cat = bridge.search_catalog(user_id="u_alpha", query="孤勇者", page=1, limit=8, playlist_limit=4)
            vids = [t.video_id for t in cat["tracks"]]
            self.assertEqual(
                vids,
                [
                    "vid_main_01",
                    "vid_part_06",
                    "vid_part_07",
                    "vid_cov__08",
                    "vid_cov__09",
                    "vid_pun__10",
                    "vid_pun__11",
                    "vid_noi__12",
                ],
            )
            self.assertTrue(cat["has_more"], "over-fetch discovered 9 unique tracks > limit=8")
            self.assertEqual([p["playlist_id"] for p in cat["playlists"]], ["PL_01", "PL_03"])

            # Verify search_videos keeps all 9 unique tracks in exact ranking order at limit=20
            sv = bridge.search_videos(user_id="u_alpha", query="孤勇者", page=1, limit=20)
            self.assertEqual(
                [t.video_id for t in sv["tracks"]],
                [
                    "vid_main_01",
                    "vid_part_06",
                    "vid_part_07",
                    "vid_cov__08",
                    "vid_cov__09",
                    "vid_pun__10",
                    "vid_pun__11",
                    "vid_noi__12",
                    "vid_noi__13",
                ],
            )

            # Tenant isolation: second user must miss cache & fetch separately
            calls_before = len(calls)
            bridge.search_catalog(user_id="u_alpha", query="孤勇者", page=1, limit=8, playlist_limit=4)
            self.assertEqual(len(calls), calls_before)
            bridge.search_catalog(user_id="u_beta", query="孤勇者", page=1, limit=8, playlist_limit=4)
            self.assertGreater(len(calls), calls_before)
        finally:
            bridge.close()

    def test_standalone_audio_stream_preview_returns_bytes_not_206_empty(self) -> None:
        td = _scratch_dir("standalone-preview-stream")
        try:
            class _StandaloneClient:
                enabled = True
                empty_mode = False

                def configure_runtime(self, **_kw) -> None:
                    pass

                def open_audio_stream(self, video_id: str, *, method: str = "GET", range_header: str | None = None):
                    del video_id, range_header
                    if self.empty_mode:
                        return StandaloneAudioStream(
                            status=206,
                            content_type="audio/mp4",
                            content_length=1024,
                            content_range="bytes 0-15/1024",
                            method=method,
                            chunk_iter_fn=lambda _sz: iter(()),
                        )
                    return StandaloneAudioStream(
                        status=206,
                        content_type="audio/mp4",
                        content_length=19,
                        content_range="bytes 0-18/1024",
                        method=method,
                        chunk_iter_fn=lambda _sz: iter((b"CHUNK1-", b"CHUNK2-AUDIO")),
                    )

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            client = _StandaloneClient()
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=client)
            try:
                owner = rt.auth.create_user("prev_sa", "StrongPass!123", role="owner", ytlite_entitled=True)
                tok, _ = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt)
                hdrs = {"Cookie": f"bao_sid={tok}", "Range": "bytes=0-"}

                r_media = router.handle("GET", "/api/portal/media/preview/zOnn4ZwSkVI.m4a", hdrs, b"")
                self.assertEqual(r_media.status, 206)
                self.assertEqual(r_media.content_type, "audio/mp4")
                self.assertEqual(r_media.body, b"CHUNK1-CHUNK2-AUDIO")
                self.assertEqual(r_media.headers.get("Accept-Ranges"), "bytes")
                self.assertEqual(r_media.headers.get("Content-Range"), "bytes 0-18/1024")

                r_yt = router.handle("GET", "/api/portal/ytlite/preview/zOnn4ZwSkVI", hdrs, b"")
                self.assertEqual(r_yt.status, 206)
                self.assertEqual(r_yt.body, b"CHUNK1-CHUNK2-AUDIO")

                r_head = router.handle("HEAD", "/api/portal/media/preview/zOnn4ZwSkVI.m4a", hdrs, b"")
                self.assertEqual(r_head.status, 206)
                self.assertEqual(r_head.body, b"")

                client.empty_mode = True
                r_empty = router.handle("GET", "/api/portal/media/preview/zOnn4ZwSkVI.m4a", hdrs, b"")
                self.assertEqual(r_empty.status, 502)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)
