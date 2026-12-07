"""Real JS/DOM E2E tests for Wave 5b Playback Studio, Sticky Mini-Player & Box Remote Deck."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
from types import SimpleNamespace
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.playlist_ingest import PlaylistIngestor


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-wave5b-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _MockClient:
    enabled = True

    def configure_runtime(self, **kwargs: object) -> None:
        del kwargs

    def search(self, query: str, limit: int = 10) -> list[MediaTrack]:
        return [
            MediaTrack(
                video_id="dQw4w9WgXcQ",
                title=f"{query} Hit",
                author="DemoCh",
                author_id="UCdemo1234567890123456",
                length_seconds=190,
                thumbnail="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            )
        ][:limit]


class Wave5bPlaybackStudioJsE2ETest(unittest.TestCase):
    def test_all_18_static_js_assets_served_syntax_ok_and_zero_xss(self) -> None:
        td = _scratch_dir("assets-check")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            node = shutil.which("node")
            xss_rx = re.compile(r"(innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new\s+Function)")
            expected_js = (
                "app.js", "agents.js", "sidebar_nav.js", "theme_preload.js", "portal_icons.js", "portal_toast.js",
                "curl_parser.js", "settings_ctrl.js", "portal_common.js", "dashboard.js",
                "credentials.js", "settings_dirty.js", "box_controls.js", "box_alarms_nag_ui.js", "box_alarms.js", "box_timers.js",
                "global_playback_dock.js", "alarms_ctrl.js", "admin_ctrl.js", "info_ctrl.js",
                "media_prefs.js", "media_channels.js", "media_topics.js",
                "playback_studio.js", "users.js", "ytlite.js", "ytlite_curation_preview.js", "ytlite_curation.js",
            )
            static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
            try:
                for js_name in expected_js:
                    resp = router.handle("GET", f"/portal/static/{js_name}")
                    self.assertEqual(resp.status, 200, f"missing static JS {js_name}")
                    txt = resp.body.decode("utf-8")
                    self.assertIsNone(xss_rx.search(txt), f"XSS sink found in {js_name}")
                    if node:
                        chk = subprocess.run([node, "--check", os.path.join(static_dir, js_name)], capture_output=True, text=True, check=False)
                        self.assertEqual(chk.returncode, 0, f"syntax error in {js_name}: {chk.stderr}")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_playback_studio_player_and_box_deck_real_dom_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("studio-e2e")
        srv = None
        th = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=_MockClient())
            rt.playlist_ingestor = PlaylistIngestor(
                playlist_extractor_fn=lambda url, lim: {
                    "title": "Focus Beats",
                    "entries": [
                        {"id": "dQw4w9WgXcQ", "title": "Track One", "uploader": "ChA", "duration": 180},
                        {"id": "jNQXAC9IVRw", "title": "Track Two", "uploader": "ChB", "duration": 120},
                    ],
                }
            )
            owner = rt.auth.create_user("studio_owner", "OwnerPass!123", role="owner")
            devid = "box-studio-01"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            tok, ctx = rt.sessions.create_session(owner.user_id)
            router = PortalRouter(rt)

            class _Bridge(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def _handle(self, m: str) -> None:
                    n = int(self.headers.get("Content-Length") or "0")
                    b = self.rfile.read(n) if n > 0 else b""
                    r = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                    self.send_response(r.status)
                    self.send_header("Content-Type", r.content_type)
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
            auth_json = json.dumps({"token": tok, "csrf": ctx.csrf_token, "devid": devid})

            driver = r"""
const fs = require('fs');
const path = require('path');
const [baseUrl, staticDir, authRaw] = process.argv.slice(1);
const auth = JSON.parse(authRaw);
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => rf(String(u).startsWith('http') ? u : baseUrl + u, {
  ...opts,
  headers: { ...(opts.headers || {}), Cookie: 'bao_sid=' + auth.token },
});

class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = '';
    this.value = ''; this.checked = false; this.disabled = false; this.hidden = false; this.src = '';
    this._cls = new Set();
    this.classList = {
      add: (...xs) => xs.forEach((x) => x && this._cls.add(x)),
      remove: (...xs) => xs.forEach((x) => this._cls.delete(x)),
      contains: (x) => this._cls.has(x),
      toggle: (x, f) => (f === undefined ? !this._cls.has(x) : f) ? this._cls.add(x) : this._cls.delete(x),
    };
    this.options = [];
  }
  get className() { return Array.from(this._cls).join(' '); }
  set className(v) { this._cls.clear(); String(v || '').split(/\s+/).filter(Boolean).forEach((x) => this._cls.add(x)); }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(' ') : this._text; }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(c) { if (c && typeof c === 'object') this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  focus() {}
  play() { return Promise.resolve(); }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
globalThis.Option = function(lbl, val) { const o = new MockNode('option'); o.textContent = lbl; o.value = val; return o; };
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const nodes = {};
for (const [id, tag] of [
  ['media-status', 'div'], ['studio-device-select', 'select'], ['studio-playlists-root', 'div'],
  ['studio-discover-root', 'div'], ['studio-history-root', 'div'], ['global-playback-dock', 'section'],
  ['mqtt-remote-status', 'div'], ['box-controls-status', 'div'],
  ['box-alarms-panel', 'div'], ['box-timers-panel', 'div'],
]) nodes[id] = new MockNode(tag, id);
nodes['studio-device-select'].value = auth.devid;
nodes['global-playback-dock'].setAttribute('data-ytlite-entitled', '1');
globalThis.Option = function(t, v) { const o = new MockNode('option'); o.textContent = t; o.value = v; return o; };
globalThis.document = {
  body: new MockNode('body'),
  activeElement: null,
  createElement: (t) => new MockNode(t),
  createElementNS: (_ns, t) => new MockNode(t),
  createTextNode: (t) => { const n = new MockNode('#text'); n.textContent = t; return n; },
  getElementById: (id) => nodes[id] || Object.values(nodes).map((n) => findAll(n, (x) => x.id === id)[0]).find(Boolean) || null,
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};

async function main() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'global_playback_dock.js', 'playback_studio.js']) {
    new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  }
  const common = globalThis.BaoPortalCommon;
  const dock = globalThis.initGlobalPlaybackDock({ apiJson: common.apiJson, setBanner: common.setBanner, withButtonBusy: common.withButtonBusy });
  const studio = globalThis.initPlaybackStudio({
    statusEl: nodes['media-status'], apiJson: common.apiJson, setBanner: common.setBanner,
    confirmModal: async () => true, withButtonBusy: common.withButtonBusy, getActiveDevid: () => auth.devid,
  });
  await new Promise((r) => setTimeout(r, 40));

  // Create & import playlist in Studio, select row via multi-select, bind alarm
  nodes['pl-create-name'] = findAll(nodes['studio-playlists-root'], (n) => n.id === 'pl-create-name')[0];
  const plForm = findAll(nodes['studio-playlists-root'], (n) => n.id === 'pl-create-form')[0] || findAll(nodes['studio-playlists-root'], (n) => n.tagName === 'FORM')[0];
  nodes['pl-create-name'].value = 'Focus';
  await plForm.trigger('submit');
  await new Promise((r) => setTimeout(r, 30));

  const impInp = findAll(nodes['studio-playlists-root'], (n) => n.id === 'pl-import-source')[0];
  const impForm = findAll(nodes['studio-playlists-root'], (n) => n.id === 'pl-import-form')[0] || findAll(nodes['studio-playlists-root'], (n) => n.tagName === 'FORM')[1];
  impInp.value = 'https://www.youtube.com/playlist?list=PLdemo123456';
  await impForm.trigger('submit');
  await new Promise((r) => setTimeout(r, 40));

  // Verify importing without an active playlist uses native title 'Focus Beats' (no hardcoded 匯入清單)
  const nativeImpRes = await common.apiJson('/api/portal/media/import', {
    method: 'POST', body: JSON.stringify({ source: 'https://www.youtube.com/playlist?list=PLdemo123456' }),
  });
  assert(nativeImpRes.playlist && nativeImpRes.playlist.name === 'Focus Beats', 'omitted create_playlist_name uses native title');

  let rows = findAll(nodes['studio-playlists-root'], (n) => n.classList.contains('track-row'));
  assert(rows.length === 2, 'imported 2 tracks in studio');
  const cb0 = findAll(rows[0], (n) => n.type === 'checkbox')[0];
  await cb0.trigger('click', { shiftKey: false });
  const alarmBatchBtn = findAll(nodes['studio-playlists-root'], (n) => n.tagName === 'BUTTON' && n.textContent.includes('設為鬧鐘鈴聲'))[0];
  assert(Boolean(alarmBatchBtn), 'batch bar rendered alarm button');
  await alarmBatchBtn.trigger('click');

  // Global dock browser preview + expanded playlist cast & queue sync
  const expPanel = findAll(nodes['global-playback-dock'], (n) => n.id === 'dock-expanded-panel')[0];
  assert(expPanel.classList.contains('hidden'), 'dock expanded panel starts collapsed by default');
  dock.playBrowserTrack({ video_id: 'dQw4w9WgXcQ', title: 'Track One', author: 'ChA' });
  const audioEl = findAll(nodes['global-playback-dock'], (n) => n.tagName === 'AUDIO')[0];
  assert(!expPanel.classList.contains('hidden'), 'browser preview opens dock expanded panel');
  assert(audioEl.src.includes('/api/portal/media/preview/dQw4w9WgXcQ.m4a'), 'audio preview url wired');

  await dock.loadPlaylists();
  const dockPlSel = findAll(nodes['global-playback-dock'], (n) => n.id === 'dock-playlist-select')[0];
  assert(dockPlSel.children.length >= 2, 'dock playlist picker populated');
  dockPlSel.value = dockPlSel.children[1].value;
  const castPlBtn = findAll(nodes['global-playback-dock'], (n) => n.id === 'dock-playlist-cast-btn')[0];
  await castPlBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 30));
  assert(nodes['global-playback-dock'].textContent.includes('Track One'), 'dock displays launched track');
  console.log('WAVE5B_STUDIO_PLAYER_DECK_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
            res = subprocess.run([node, "-e", driver, base_url, static_dir, auth_json], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertIn("WAVE5B_STUDIO_PLAYER_DECK_OK", res.stdout)
        finally:
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            if th is not None:
                th.join(timeout=2)
            shutil.rmtree(td, ignore_errors=True)

    def test_discovery_search_dynamic_queue_history_and_player_drawer_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("disc-history-e2e")
        srv = None
        th = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=_MockClient())
            owner = rt.auth.create_user("disc_owner", "OwnerPass!123", role="owner")
            devid = "box-disc-01"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            rt.playlists.record_history(owner.user_id, video_id="dQw4w9WgXcQ", title="Prior Hit", devid=devid, source="speaker")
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
            static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
            auth_json = json.dumps({"token": tok, "csrf": ctx.csrf_token, "devid": devid})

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
class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = ''; this.value = ''; this.disabled = false; this.hidden = false;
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
  appendChild(c) { if (c && typeof c === 'object') { this.children.push(c); (this.options ||= []).push(c); } return c; }
  replaceChildren(...ns) { this.children = []; this.options = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  play() { return Promise.resolve(); }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const nodes = {
  'media-status': new MockNode('div', 'media-status'), 'studio-device-select': new MockNode('select', 'studio-device-select'),
  'studio-playlists-root': new MockNode('div', 'studio-playlists-root'), 'studio-discover-root': new MockNode('div', 'studio-discover-root'),
  'studio-history-root': new MockNode('div', 'studio-history-root'), 'global-playback-dock': new MockNode('section', 'global-playback-dock'),
};
nodes['studio-device-select'].value = auth.devid;
nodes['global-playback-dock'].setAttribute('data-ytlite-entitled', '1');
globalThis.Option = function(t, v) { const o = new MockNode('option'); o.textContent = t; o.value = v; return o; };
globalThis.document = {
  body: new MockNode('body'), createElement: (t) => new MockNode(t),
  createElementNS: (_ns, t) => new MockNode(t),
  createTextNode: (t) => { const n = new MockNode('#text'); n.textContent = t; return n; },
  getElementById: (id) => nodes[id] || findAll(nodes['global-playback-dock'], (x) => x.id === id)[0] || null,
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};
async function main() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'global_playback_dock.js', 'playback_studio.js']) new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  const c = globalThis.BaoPortalCommon;
  globalThis.initGlobalPlaybackDock({ apiJson: c.apiJson, setBanner: c.setBanner, withButtonBusy: c.withButtonBusy });
  globalThis.initPlaybackStudio({ statusEl: nodes['media-status'], apiJson: c.apiJson, setBanner: c.setBanner, confirmModal: async () => true, withButtonBusy: c.withButtonBusy, getActiveDevid: () => auth.devid });
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['studio-history-root'].textContent.includes('Prior Hit'), 'history loaded Prior Hit');
  const qInp = findAll(nodes['studio-discover-root'], (n) => n.id === 'disc-search-query')[0];
  const dForm = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'FORM')[0];
  qInp.value = 'jazz';
  await dForm.trigger('submit');
  assert(nodes['studio-discover-root'].textContent.includes('jazz Hit'), 'discovery rendered search result');
  const playAllBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.textContent.includes('全部連播'))[0];
  await playAllBtn.trigger('click');
  assert(nodes['media-status'].textContent.includes('jazz Hit'), 'dynamic queue played on speaker');
  const expandBtn = findAll(nodes['global-playback-dock'], (n) => n.id === 'dock-expand-btn')[0];
  await expandBtn.trigger('click');
  assert(!nodes['global-playback-dock'].children.find((x) => x.id === 'dock-expanded-panel').classList.contains('hidden'), 'dock expanded panel toggled open');
  console.log('WAVE5B_DISCOVERY_DRAWER_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
            res = subprocess.run([node, "-e", driver, base_url, static_dir, auth_json], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertIn("WAVE5B_DISCOVERY_DRAWER_OK", res.stdout)
        finally:
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            if th is not None:
                th.join(timeout=2)
            shutil.rmtree(td, ignore_errors=True)

    def test_ytlite_preview_route_range_and_auth(self) -> None:
        td = _scratch_dir("ytlite-preview-route")
        try:
            class _PreviewClient(_MockClient):
                def __init__(self) -> None:
                    self.stream_calls: list[tuple[str, str, str | None]] = []

                def open_audio_stream(self, video_id: str, method: str = "GET", range_header: str | None = None):
                    self.stream_calls.append((video_id, method, range_header))

                    class _Resp:
                        def read(self, n: int = -1) -> bytes:
                            return b"FAKE-AUDIO-CHUNK"[:n] if n >= 0 else b"FAKE-AUDIO-CHUNK"

                    return SimpleNamespace(
                        status=206,
                        content_type="audio/mp4",
                        content_range="bytes 0-15/1024",
                        resp=_Resp(),
                        close=lambda: None,
                    )

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            client = _PreviewClient()
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=client)
            try:
                user = rt.auth.create_user("prev_u", "StrongPass!123", role="owner", ytlite_entitled=True)
                rt.registry.bind_device("dev-p1", user_id=user.user_id)
                tok, _ = rt.sessions.create_session(user.user_id)
                router = PortalRouter(rt)
                self.assertEqual(router.handle("GET", "/api/portal/ytlite/preview/dQw4w9WgXcQ", {}, b"").status, 401)
                self.assertEqual(
                    router.handle("GET", "/api/portal/ytlite/preview/bad!", {"Cookie": f"bao_sid={tok}"}, b"").status,
                    400,
                )
                r = router.handle(
                    "GET",
                    "/api/portal/ytlite/preview/dQw4w9WgXcQ",
                    {"Cookie": f"bao_sid={tok}", "Range": "bytes=0-15"},
                    b"",
                )
                self.assertEqual(r.status, 206)
                self.assertEqual(r.content_type, "audio/mp4")
                self.assertEqual(r.body, b"FAKE-AUDIO-CHUNK")
                self.assertEqual(r.headers.get("Cache-Control"), "no-store")
                self.assertEqual(client.stream_calls, [("dQw4w9WgXcQ", "GET", "bytes=0-15")])
                self.assertIsNone(rt.playlists.get_playback_state("dev-p1"))
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_ytlite_curation_search_and_pagination_dedup_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("curation-dedup-e2e")
        srv = None
        th = None
        try:
            class _PaginatedDupBridge:
                def search_catalog(self, *, user_id: str, query: str, page: int = 1, limit: int = 20, playlist_limit: int = 6):
                    del user_id, limit, playlist_limit
                    if page == 1:
                        return {
                            "query": query,
                            "page": 1,
                            "has_more": True,
                            "tracks": [
                                {"video_id": "v_a1", "title": "星晴 (Official Video)", "author": "Jay Chou", "length_seconds": 258},
                                {"video_id": "v_a1", "title": "星晴 Dup ID", "author": "Jay Chou", "length_seconds": 258},
                                {"video_id": "v_a2", "title": "星晴 【純享版】", "author": "OtherCh", "length_seconds": 257},
                                {"video_id": "v_b1", "title": "!!!", "author": "Sym1", "length_seconds": 100},
                                {"video_id": "v_b2", "title": "???", "author": "Sym2", "length_seconds": 100},
                            ],
                            "playlists": [
                                {"playlist_id": "PLd1", "title": "精選合輯 [MV]", "author": "CuratorA", "video_count": 10},
                                {"playlist_id": "PLd2", "title": "精選合輯 (Lyrics)", "author": "CuratorA - Topic", "video_count": 10},
                            ],
                            "source": "mock",
                        }
                    return {
                        "query": query,
                        "page": 2,
                        "has_more": False,
                        "tracks": [
                            {"video_id": "v_a1", "title": "星晴 (Page2 Overlap)", "author": "Jay Chou", "length_seconds": 258},
                            {"video_id": "v_a3", "title": "星晴 （Lyrics）", "author": "Jay Chou - Topic", "length_seconds": 259},
                            {"video_id": "v_c1", "title": "七里香", "author": "Jay Chou", "length_seconds": 304},
                        ],
                        "playlists": [],
                        "source": "mock",
                    }

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_bridge=_PaginatedDupBridge())
            try:
                owner = rt.auth.create_user("dedup_u", "StrongPass!123", role="owner", ytlite_entitled=True)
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
                static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
                auth_json = json.dumps({"token": tok, "csrf": ctx.csrf_token})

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
class N {
  constructor(tag, id = '') { this.tagName = String(tag).toUpperCase(); this.id = id; this.children = []; this._l = {}; this._a = {}; this._t = ''; this.className = ''; this.value = ''; this.hidden = false; this.disabled = false; this.checked = false; }
  get textContent() { return this.children.length ? this._t + this.children.map((c) => c.textContent).join(' ') : this._t; }
  set textContent(v) { this._t = String(v ?? ''); }
  setAttribute(k, v) { this._a[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._a, k) ? this._a[k] : null; }
  removeAttribute(k) { delete this._a[k]; }
  appendChild(c) { if (c && typeof c === 'object') this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._t = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
globalThis.Option = function(l, v) { const o = new N('option'); o.textContent = l; o.value = v; return o; };
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const root = new N('div', 'studio-discover-root'), st = new N('div', 'media-status');
globalThis.document = {
  body: new N('body'), createElement: (t) => new N(t), createElementNS: (_ns, t) => new N(t),
  getElementById: (id) => (id === 'studio-discover-root' ? root : id === 'media-status' ? st : findAll(root, (x) => x.id === id)[0] || null),
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};
async function run() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'ytlite_curation_preview.js', 'ytlite_curation.js']) new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  const c = globalThis.BaoPortalCommon;
  globalThis.initYtliteCuration({ rootEl: root, statusEl: st, apiJson: c.apiJson, setBanner: c.setBanner, withButtonBusy: c.withButtonBusy });
  await new Promise((r) => setTimeout(r, 30));
  const qInp = findAll(root, (n) => n.id === 'disc-search-query')[0];
  const form = findAll(root, (n) => n.tagName === 'FORM')[0];
  qInp.value = '星晴';
  await form.trigger('submit');
  await new Promise((r) => setTimeout(r, 40));
  assert(findAll(root, (n) => n.className === 'omni-pl-card').length === 1, 'deduped public playlists to 1');
  assert(findAll(root, (n) => n.className === 'preview-track-row').length === 3, 'page 1 deduped to 3 unique tracks');
  assert(root.textContent.includes('!!!') && root.textContent.includes('???'), 'punctuation-only fallback kept both');
  const moreBtn = findAll(root, (n) => n.tagName === 'BUTTON' && n.textContent.includes('載入更多'))[0];
  assert(Boolean(moreBtn), 'load more button shown');
  await moreBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(findAll(root, (n) => n.className === 'preview-track-row').length === 4, 'page 2 merged without duplicates -> 4 unique tracks');
  assert(root.textContent.includes('七里香'), 'fresh page 2 track appended');
  console.log('CURATION_PAGINATED_DEDUP_OK');
}
run().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run([node, "-e", driver, base_url, static_dir, auth_json], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertIn("CURATION_PAGINATED_DEDUP_OK", proc.stdout)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2)
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_history_add_to_playlist_e2e_multi_playlist_and_duplicate(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("history-add-pl-e2e")
        srv = None
        th = None
        rt = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=_MockClient())
            owner = rt.auth.create_user("hist_owner", "OwnerPass!123", role="owner")
            devid = "box-hist-01"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            pl_a = rt.playlists.create_playlist(owner.user_id, name="清單甲")
            pl_b = rt.playlists.create_playlist(owner.user_id, name="清單乙")
            rt.playlists.record_history(
                owner.user_id,
                video_id="dQw4w9WgXcQ",
                title="History First",
                channel_title="ChOne",
                duration_sec=195,
                devid=devid,
                source="speaker",
            )
            rt.playlists.record_history(
                owner.user_id,
                video_id="zOnn4ZwSkVI",
                title="History Second",
                channel_title="ChTwo",
                duration_sec=240,
                devid=devid,
                source="browser",
            )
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
            static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
            auth_json = json.dumps({
                "token": tok,
                "csrf": ctx.csrf_token,
                "devid": devid,
                "plA": pl_a["playlist_id"],
                "plB": pl_b["playlist_id"],
            })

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
class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = ''; this.value = ''; this.disabled = false; this.hidden = false;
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
  appendChild(c) { if (c && typeof c === 'object') { this.children.push(c); (this.options ||= []).push(c); } return c; }
  replaceChildren(...ns) { this.children = []; this.options = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  focus() { this.focused = true; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const nodes = {
  'media-status': new MockNode('div', 'media-status'),
  'studio-playlists-root': new MockNode('div', 'studio-playlists-root'),
  'studio-discover-root': new MockNode('div', 'studio-discover-root'),
  'studio-history-root': new MockNode('div', 'studio-history-root'),
};
globalThis.document = {
  body: new MockNode('body'),
  createElement: (t) => new MockNode(t),
  createElementNS: (_ns, t) => new MockNode(t),
  getElementById: (id) => nodes[id] || findAll(nodes['studio-playlists-root'], (x) => x.id === id)[0] || findAll(nodes['studio-history-root'], (x) => x.id === id)[0] || null,
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};
async function main() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'playback_studio.js']) {
    new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  }
  const c = globalThis.BaoPortalCommon;
  globalThis.initPlaybackStudio({
    statusEl: nodes['media-status'], apiJson: c.apiJson, setBanner: c.setBanner,
    confirmModal: async () => true, withButtonBusy: c.withButtonBusy, getActiveDevid: () => auth.devid,
  });
  await new Promise((r) => setTimeout(r, 60));

  const histRows = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row');
  assert(histRows.length === 2, 'rendered 2 history rows');
  for (const r of histRows) {
    const btns = findAll(r, (n) => n.tagName === 'BUTTON');
    assert(btns.some((b) => b.textContent.includes('試聽')), 'row has 試聽 button');
    assert(btns.some((b) => b.textContent.includes('加到播放清單')), 'row has 加到播放清單 button');
  }

  // Pick 清單乙 and add History First (or whichever row is first)
  const sel = findAll(nodes['studio-history-root'], (n) => n.id === 'history-target-playlist')[0];
  assert(Boolean(sel), 'target playlist select rendered');
  sel.value = auth.plB;
  await sel.trigger('change');

  const rowFirst = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('History First'))[0];
  const addFirstBtn = findAll(rowFirst, (n) => n.tagName === 'BUTTON' && n.textContent.includes('加到播放清單'))[0];
  await addFirstBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['media-status'].textContent.includes('已將「History First」加入「清單乙」'), 'added banner shown');
  assert(nodes['studio-playlists-root'].textContent.includes('History First'), 'playlists tab refreshed with History First');

  // Duplicate add reports already-in-playlist cleanly
  const rowFirstAgain = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('History First'))[0];
  const addDupBtn = findAll(rowFirstAgain, (n) => n.tagName === 'BUTTON' && n.textContent.includes('加到播放清單'))[0];
  await addDupBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 40));
  assert(nodes['media-status'].textContent.includes('已在「清單乙」中'), 'duplicate track banner shown');

  // Switch target to __new__ and create+add History Second directly
  const sel2 = findAll(nodes['studio-history-root'], (n) => n.id === 'history-target-playlist')[0];
  sel2.value = '__new__';
  await sel2.trigger('change');
  const newInp = findAll(nodes['studio-history-root'], (n) => n.id === 'history-new-pl-name')[0];
  assert(Boolean(newInp), 'new playlist input shown on __new__');
  newInp.value = '新紀錄清單';
  await newInp.trigger('input');
  const rowSecond = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('History Second'))[0];
  const addSecondBtn = findAll(rowSecond, (n) => n.tagName === 'BUTTON' && n.textContent.includes('加到播放清單'))[0];
  await addSecondBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 50));
  assert(nodes['media-status'].textContent.includes('已建立「新紀錄清單」並加入「History Second」'), 'create+add banner shown');
  assert(nodes['studio-playlists-root'].textContent.includes('新紀錄清單') && nodes['studio-playlists-root'].textContent.includes('History Second'), 'playlists tab refreshed with created playlist and track');
  console.log('HISTORY_ADD_TO_PLAYLIST_E2E_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
            proc = subprocess.run([node, "-e", driver, base_url, static_dir, auth_json], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            self.assertIn("HISTORY_ADD_TO_PLAYLIST_E2E_OK", proc.stdout)
            pl_b_after = rt.playlists.get_playlist(owner.user_id, pl_b["playlist_id"])
            self.assertEqual(len(pl_b_after["items"]), 1)
            self.assertEqual(pl_b_after["items"][0]["video_id"], "dQw4w9WgXcQ")
            all_pls = rt.playlists.list_playlists(owner.user_id)
            created_pl = next((p for p in all_pls if p["name"] == "新紀錄清單"), None)
            self.assertIsNotNone(created_pl)
            created_det = rt.playlists.get_playlist(owner.user_id, created_pl["playlist_id"])
            self.assertEqual([it["video_id"] for it in created_det["items"]], ["zOnn4ZwSkVI"])
        finally:
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            if th is not None:
                th.join(timeout=2)
            if rt is not None:
                rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_history_add_to_playlist_edge_cases_zero_playlists_invalid_vid_and_error(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
        driver = r"""
const fs = require('fs');
const path = require('path');
const [staticDir] = process.argv.slice(1);
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };
class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = ''; this.value = ''; this.disabled = false; this.hidden = false;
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
  appendChild(c) { if (c && typeof c === 'object') { this.children.push(c); (this.options ||= []).push(c); } return c; }
  replaceChildren(...ns) { this.children = []; this.options = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  focus() { this.focused = true; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
const nodes = {
  'media-status': new MockNode('div', 'media-status'),
  'studio-playlists-root': new MockNode('div', 'studio-playlists-root'),
  'studio-discover-root': new MockNode('div', 'studio-discover-root'),
  'studio-history-root': new MockNode('div', 'studio-history-root'),
};
globalThis.document = {
  body: new MockNode('body'),
  createElement: (t) => new MockNode(t),
  createElementNS: (_ns, t) => new MockNode(t),
  getElementById: (id) => nodes[id] || null,
  querySelector: () => null,
  querySelectorAll: () => [],
};
async function main() {
  for (const fn of ['portal_common.js', 'portal_icons.js', 'playback_studio.js']) {
    new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
  }
  const c = globalThis.BaoPortalCommon;
  let playlists = [];
  const posts = [];
  let failNextAdd = false;
  const apiJson = async (url, opts = {}) => {
    const method = String((opts && opts.method) || 'GET').toUpperCase();
    if (url === '/api/portal/playlists' && method === 'GET') return { playlists };
    if (url.startsWith('/api/portal/playlists/') && method === 'GET') {
      const pid = decodeURIComponent(url.split('/').pop());
      return { playlist: playlists.find((p) => p.playlist_id === pid) || { playlist_id: pid, name: 'X', items: [] } };
    }
    if (url.startsWith('/api/portal/media/history')) {
      return {
        items: [
          { video_id: 'dQw4w9WgXcQ', title: 'Valid Hit', source: 'speaker', played_at: '2026-12-08T01:00:00Z' },
          { video_id: '', title: 'Missing Vid Row', source: 'speaker', played_at: '2026-12-08T00:59:00Z' },
          { video_id: 'bad', title: 'Short Vid Row', source: 'speaker', played_at: '2026-12-08T00:58:00Z' },
        ],
      };
    }
    posts.push({ url, opts });
    if (failNextAdd) {
      failNextAdd = false;
      throw new Error('模擬寫入失敗');
    }
    if (url === '/api/portal/playlists' && method === 'POST') {
      const body = JSON.parse(opts.body);
      const pl = { playlist_id: 'pl-new-1', name: body.name, item_count: (body.items || []).length, items: body.items || [] };
      playlists = [pl];
      return { ok: true, playlist: pl };
    }
    throw new Error('Unexpected API call: ' + method + ' ' + url);
  };
  let lastBanner = null;
  globalThis.initPlaybackStudio({
    statusEl: nodes['media-status'],
    apiJson,
    setBanner: (el, msg, isErr) => { lastBanner = { msg, isErr: Boolean(isErr) }; c.setBanner(el, msg, isErr); },
    confirmModal: async () => true,
    withButtonBusy: c.withButtonBusy,
    getActiveDevid: () => 'dev-1',
  });
  await new Promise((r) => setTimeout(r, 40));

  // Invalid video_id rows have disabled 加到播放清單 button with clear tooltip
  const missingRow = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('Missing Vid Row'))[0];
  const shortRow = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('Short Vid Row'))[0];
  for (const badRow of [missingRow, shortRow]) {
    const badBtn = findAll(badRow, (n) => n.tagName === 'BUTTON' && n.textContent.includes('加到播放清單'))[0];
    assert(badBtn.disabled === true, 'invalid video_id disables add button');
    assert((badBtn.getAttribute('data-tooltip') || '').includes('缺少有效'), 'invalid video_id has clear tooltip');
    await badBtn.trigger('click');
  }
  assert(posts.length === 0, 'invalid video_id click makes zero POST calls');

  // Zero playlists + empty new name shows error banner and focuses input without POST
  const validRow = findAll(nodes['studio-history-root'], (n) => n.className === 'queue-row' && n.textContent.includes('Valid Hit'))[0];
  const addBtn = findAll(validRow, (n) => n.tagName === 'BUTTON' && n.textContent.includes('加到播放清單'))[0];
  await addBtn.trigger('click');
  assert(lastBanner && lastBanner.isErr && lastBanner.msg.includes('請先輸入新播放清單名稱'), 'empty new name shows error');
  assert(posts.length === 0, 'empty new name makes zero POST calls');
  const newInp = findAll(nodes['studio-history-root'], (n) => n.id === 'history-new-pl-name')[0];
  assert(newInp.focused === true, 'new playlist input focused when empty');

  // API error restores button enabled state and plus icon cleanly
  newInp.value = '測試歌單';
  await newInp.trigger('input');
  failNextAdd = true;
  await addBtn.trigger('click');
  assert(lastBanner && lastBanner.isErr && lastBanner.msg.includes('模擬寫入失敗'), 'API error shown in banner');
  assert(addBtn.disabled === false, 'button re-enabled after error');
  assert(findAll(addBtn, (n) => n.tagName === 'SVG' && n.getAttribute('data-icon') === 'plus').length === 1, 'plus icon restored after error');
  console.log('HISTORY_ADD_EDGE_CASES_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("HISTORY_ADD_EDGE_CASES_OK", proc.stdout)
