"""Tests for XiaoBao Portal v2: Global Sticky Top Dock, 2-group 7-item IA, Tabbed Workspaces & Fail-Closed Auth."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-audience-ia-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _FakeYtliteClient:
    enabled = True

    def configure_runtime(self, **kwargs):
        del kwargs

    def search_channels(self, query: str, limit: int = 6):
        return [{"channel_id": "UC1234567890123456789012", "title": f"Ch {query}", "channel_handle": "@ch"}]

    def resolve_channel(self, raw: str):
        class _RC:
            channel_id = "UC1234567890123456789012"
            channel_handle = "@ch"
            title = f"Resolved {raw}"
        return _RC()

    def fetch_channel_videos(self, cid: str, limit: int = 15):
        return []


class _FakeMqttBroker:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, str, dict]] = []

    def is_listening(self) -> bool:
        return True

    def is_device_online(self, devid: str) -> bool:
        return True

    def is_device_subscribed(self, devid: str) -> bool:
        return True

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        self.published.append((devid, domain, intent, data))
        return {"message_id": f"m-{len(self.published)}", "qos": 1}


class PortalAudienceIaTests(unittest.TestCase):
    def test_tv1_tv2_tv4_two_group_7_item_sidebar_tabs_and_redirects(self) -> None:
        td = _scratch_dir("ssr-rbac")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=_FakeYtliteClient())
            try:
                owner = rt.auth.create_user("owner_ia3", "OwnerPass!123", role="owner")
                mem_no = rt.auth.create_user("mem_no_yt", "MemberPass!123", role="member", ytlite_entitled=False)
                mem_yes = rt.auth.create_user("mem_yes_yt", "MemberPass!123", role="member", ytlite_entitled=True)
                rt.registry.bind_device("box-ia3-own", user_id=owner.user_id)
                rt.registry.bind_device("box-ia3-mem", user_id=mem_yes.user_id)
                tok_own, _ctx_own = rt.sessions.create_session(owner.user_id)
                tok_mno, ctx_mno = rt.sessions.create_session(mem_no.user_id)
                tok_myes, ctx_myes = rt.sessions.create_session(mem_yes.user_id)
                router = PortalRouter(rt)

                # TV-1a: Owner sees 2 groups (日常使用 expanded / 設定與系統 collapsed) and max 7 items; sha12 manifest + flattened CSS
                dash_own = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                pos = [dash_own.index(lbl) for lbl in ("日常使用", "設定與系統")]
                self.assertEqual(pos, sorted(pos))
                self.assertEqual(dash_own.count('class="nav-audience-group '), 2)
                self.assertIn('<details class="nav-audience-group nav-group-settings">', dash_own)
                self.assertNotIn("系統資訊</summary>", dash_own)
                nav_keys = re.findall(r'data-nav-key="([^"]+)"', dash_own)
                self.assertEqual(nav_keys, ["dashboard", "alarms", "media", "history", "settings", "admin", "info"])
                self.assertIn('id="global-playback-dock"', dash_own)
                self.assertIn('data-ytlite-entitled="1"', dash_own)
                self.assertNotIn('id="playback-mini-player"', dash_own)
                self.assertNotIn("?v=33", dash_own)
                self.assertNotIn("style.css?", dash_own)
                m_manifest = re.search(r'<meta name="portal-asset-manifest" content="([^"]+)">', dash_own)
                self.assertIsNotNone(m_manifest)
                import html as html_lib
                manifest = json.loads(html_lib.unescape(m_manifest.group(1)))
                self.assertRegex(manifest["style_tokens.css"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["style_base.css"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["style_studio.css"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["theme_preload.js"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["portal_toast.js"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["app.js"], r"^[0-9a-f]{12}$")
                self.assertIn(f'<script src="/portal/static/theme_preload.js?v={manifest["theme_preload.js"]}"></script>', dash_own)
                self.assertLess(
                    dash_own.index(f'theme_preload.js?v={manifest["theme_preload.js"]}'),
                    dash_own.index(f'style_tokens.css?v={manifest["style_tokens.css"]}'),
                )
                self.assertLess(
                    dash_own.index(f'style_tokens.css?v={manifest["style_tokens.css"]}'),
                    dash_own.index(f'style_base.css?v={manifest["style_base.css"]}'),
                )
                self.assertIn(f'/portal/static/style_tokens.css?v={manifest["style_tokens.css"]}', dash_own)
                self.assertIn(f'/portal/static/style_base.css?v={manifest["style_base.css"]}', dash_own)
                self.assertIn(f'/portal/static/style_studio.css?v={manifest["style_studio.css"]}', dash_own)
                self.assertIn(f'/portal/static/app.js?v={manifest["app.js"]}', dash_own)
                for pref_needle in ('data-theme-pref="auto"', 'data-theme-pref="light"', 'data-theme-pref="dark"', 'id="font-dec-btn"', 'id="font-inc-btn"', 'id="font-px-readout"'):
                    self.assertIn(pref_needle, dash_own)
                r_stat = router.handle("GET", "/portal/static/style_base.css", {})
                self.assertEqual(r_stat.status, 200)
                self.assertEqual(r_stat.headers["Cache-Control"], "no-cache")
                self.assertEqual(r_stat.headers["ETag"], f'"{manifest["style_base.css"]}"')
                r_304 = router.handle("GET", "/portal/static/style_base.css", {"If-None-Match": r_stat.headers["ETag"]})
                self.assertEqual(r_304.status, 304)
                self.assertEqual(r_304.body, b"")
                self.assertEqual(r_304.headers["Cache-Control"], "no-cache")

                # M1 hygiene scan across portal python/js/css modules
                portal_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal"))
                for root_d, _dirs, files in os.walk(portal_dir):
                    for fn in files:
                        if not fn.endswith((".py", ".js", ".css")):
                            continue
                        fpath = os.path.join(root_d, fn)
                        with open(fpath, encoding="utf-8") as fh:
                            src = fh.read()
                        self.assertNotIn("?v=33", src, fpath)
                        if fn.endswith(".css"):
                            self.assertNotIn("@import", src, fpath)
                        if fn in ("style_base.css", "style_studio.css"):
                            self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}", src), f"hardcoded hex found in {fpath}")
                            self.assertIsNone(re.search(r"max-width\s*:\s*1040px", src), f"1040px cap left in {fpath}")
                        if fn == "style_tokens.css":
                            self.assertIn('[data-theme="dark"]', src)
                            self.assertIn("@media (prefers-color-scheme: dark)", src)
                            for px in range(12, 25):
                                self.assertIn(f'[data-font-px="{px}"]', src)
                        if fn.endswith((".py", ".js")):
                            for bad in ("window.prompt", "box-playback-deck", "右側", "左側", "下方", "上方"):
                                self.assertNotIn(bad, src, f"{bad} found in {fpath}")

                # TV-1b: settings/admin/info auto-open 設定與系統 <details> on SSR
                for sec_path in ("/portal/settings", "/portal/admin", "/portal/info"):
                    sec_html = router.handle("GET", sec_path, {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                    self.assertIn('<details class="nav-audience-group nav-group-settings" open>', sec_html)

                # TV-1c: Non-entitled member gets 5 sidebar items (hidden media & admin) + dock data-ytlite-entitled="0"
                dash_mno = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_mno}"}).body.decode("utf-8")
                self.assertEqual(re.findall(r'data-nav-key="([^"]+)"', dash_mno), ["dashboard", "alarms", "history", "settings", "info"])
                self.assertIn('id="global-playback-dock"', dash_mno)
                self.assertIn('data-ytlite-entitled="0"', dash_mno)
                self.assertNotIn('id="playback-mini-player"', dash_mno)

                # TV-2: All 7 canonical pages carry Row 1 #dock-dev-select + #dock-tts-input + slim #global-playback-dock and ZERO duplicate sub-page playback/device decks
                canonical_paths = ["/portal/", "/portal/alarms", "/portal/media", "/portal/history", "/portal/settings", "/portal/admin", "/portal/info"]
                for p in canonical_paths:
                    html = router.handle("GET", p, {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                    self.assertIn('id="global-playback-dock"', html, p)
                    self.assertIn('id="dock-dev-select"', html, p)
                    self.assertIn('id="dock-tts-input"', html, p)
                    self.assertIn('id="dock-tts-send"', html, p)
                    for forbidden in ('id="playback-mini-player"', 'id="box-playback-deck"', 'id="box-mqtt-remote-card"', 'id="ytlite-curation-card"', 'id="studio-device-select"'):
                        self.assertNotIn(forbidden, html, f"{forbidden} found in {p}")
                alm_html = router.handle("GET", "/portal/alarms", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertNotIn('id="device-select"', alm_html)

                # TV-2/TV-4: Tabbed /portal/media, /portal/settings, /portal/admin, /portal/info
                med_html = router.handle("GET", "/portal/media", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for needle in ('id="media-tabs"', "佇列與歌單", "探索", "頻道過濾", "紀錄"):
                    self.assertIn(needle, med_html)
                set_html = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for needle in ('id="settings-tabs"', "音箱能力與語音", "AI 模型與金鑰", "AI 代理 (MCP)", 'id="agents-wizard-mount"'):
                    self.assertIn(needle, set_html)
                adm_html = router.handle("GET", "/portal/admin", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for needle in ('id="admin-tabs"', "家庭成員", "媒體引擎設定", 'id="users-list"', 'id="ytlite-config-form"'):
                    self.assertIn(needle, adm_html)
                for removed in ('id="ytlite-health-banner"', 'id="ytlite-probe-form"', 'id="ytlite-queues-list"', 'id="ytlite-audit-list"'):
                    self.assertNotIn(removed, adm_html)
                inf_html = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for needle in ('id="info-tabs"', "裝置狀態與效能", "媒體服務健康", 'id="ytlite-health-banner"', 'id="info-nfs-cache-status"'):
                    self.assertIn(needle, inf_html)

                # TV-4: Legacy 302 redirects for owner/member & fail-closed 403 BEFORE redirect on admin routes
                self.assertEqual(router.handle("GET", "/portal/remote", {"Cookie": f"bao_sid={tok_own}"}).headers["Location"], "/portal/alarms")
                self.assertEqual(router.handle("GET", "/portal/agents", {"Cookie": f"bao_sid={tok_own}"}).headers["Location"], "/portal/settings?section=agents")
                self.assertEqual(router.handle("GET", "/portal/users", {"Cookie": f"bao_sid={tok_own}"}).headers["Location"], "/portal/admin#users")
                self.assertEqual(router.handle("GET", "/portal/ytlite", {"Cookie": f"bao_sid={tok_own}"}).headers["Location"], "/portal/admin#ytlite")

                for deny_path in ("/portal/admin", "/portal/users", "/portal/ytlite", "/portal/info?section=media"):
                    r_deny = router.handle("GET", deny_path, {"Cookie": f"bao_sid={tok_myes}"})
                    self.assertEqual(r_deny.status, 403, deny_path)
                    self.assertEqual(json.loads(r_deny.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                r_info_mem = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_myes}"}).body.decode("utf-8")
                self.assertIn('id="info-tab-devices"', r_info_mem)
                self.assertNotIn('id="info-tab-media"', r_info_mem)
                self.assertNotIn('id="media"', r_info_mem)

                # TV-3: Non-entitled member gets 403 YTLITE_PERMISSION_DENIED on live channel endpoints
                saved_ch = rt.media_prefs.add_channel(mem_no.user_id, channel_id="UC1234567890123456789012", channel_handle="@demo", title="Demo")
                hdr_mno = {"Cookie": f"bao_sid={tok_mno}", "X-CSRF-Token": ctx_mno.csrf_token, "Content-Type": "application/json"}
                for m, p, b in (
                    ("POST", "/api/portal/media/channels/search", b'{"query":"news"}'),
                    ("POST", "/api/portal/media/channels/resolve", b'{"input":"@demo"}'),
                    ("GET", f"/api/portal/media/channels/{saved_ch['id']}/preview", b""),
                ):
                    r_deny = router.handle(m, p, hdr_mno, b)
                    self.assertEqual(r_deny.status, 403, f"{m} {p} -> {r_deny.status}")
                    self.assertEqual(json.loads(r_deny.body)["error"]["code"], "YTLITE_PERMISSION_DENIED")

                hdr_myes = {"Cookie": f"bao_sid={tok_myes}", "X-CSRF-Token": ctx_myes.csrf_token, "Content-Type": "application/json"}
                self.assertEqual(router.handle("POST", "/api/portal/media/channels/search", hdr_myes, b'{"query":"news"}').status, 200)

                # Retired obsolete static files 404; active JS passes CSP audit
                for retired in ("remote_ctrl.js", "playback_player.js", "box_playback_deck.js"):
                    self.assertEqual(router.handle("GET", f"/portal/static/{retired}").status, 404)
                for js_name in ("global_playback_dock.js", "alarms_ctrl.js", "admin_ctrl.js", "info_ctrl.js", "settings_ctrl.js", "sidebar_nav.js", "app.js"):
                    js_resp = router.handle("GET", f"/portal/static/{js_name}")
                    self.assertEqual(js_resp.status, 200, js_name)
                    js_txt = js_resp.body.decode("utf-8")
                    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                        self.assertNotIn(sink, js_txt, f"{sink} in {js_name}")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv3_tv5_global_dock_alarms_admin_info_js_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        td = _scratch_dir("js-e2e")
        srv = None
        th = None
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            broker = _FakeMqttBroker()
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("owner_e2e3", "OwnerPass!123", role="owner")
                mem_no = rt.auth.create_user("mem_e2e3", "MemPass!123", role="member", ytlite_entitled=False)
                dev_own = "box-ia3-e2e"
                dev_mem = "box-ia3-mem"
                rt.registry.bind_device(dev_own, user_id=owner.user_id)
                rt.registry.bind_device(dev_mem, user_id=mem_no.user_id)
                rt.settings.update_settings(
                    user_id=owner.user_id, devid=dev_own,
                    updates={"nickname": "客廳小豹", "dnd_config": {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"}},
                )
                pl_own = rt.playlists.create_playlist(owner.user_id, name="我的最愛")
                rt.playlists.add_items(
                    owner.user_id,
                    pl_own["playlist_id"],
                    [MediaTrack.from_dict({"video_id": "dQw4w9WgXcQ", "title": "Song One", "author": "Ch"})],
                )
                tok_own, ctx_own = rt.sessions.create_session(owner.user_id)
                tok_mno, ctx_mno = rt.sessions.create_session(mem_no.user_id)
                router = PortalRouter(rt)

                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, *_a): pass
                    def _run(self, m: str) -> None:
                        ln = int(self.headers.get("Content-Length") or "0")
                        b = self.rfile.read(ln) if ln > 0 else b""
                        r = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                        self.send_response(r.status)
                        self.send_header("Content-Type", r.content_type)
                        self.send_header("Content-Length", str(len(r.body)))
                        self.end_headers()
                        if r.body:
                            self.wfile.write(r.body)
                    def do_GET(self): self._run("GET")
                    def do_POST(self): self._run("POST")
                    def do_PATCH(self): self._run("PATCH")
                    def do_DELETE(self): self._run("DELETE")

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_address[1]}"
                static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal", "static"))

                driver = r"""
const fs = require('fs');
const path = require('path');
const assert = (c, m) => { if (!c) throw new Error(m); };
const [baseUrl, staticDir, ownRaw, memRaw, devOwn, devMem] = process.argv.slice(1);
const authOwn = JSON.parse(ownRaw);
const authMem = JSON.parse(memRaw);
let curAuth = authOwn;

class El {
  constructor(t, id='') {
    this.tagName=String(t).toUpperCase(); this.id=id; this.className=''; this.children=[]; this._attrs={}; this._listeners={};
    this.hidden=false; this.value=''; this.checked=false; this.textContent=''; this.disabled=false;
    this.options=[]; this.selectedIndex=0;
    const self = this;
    this.classList={ add:(c)=>{if(!self.classList.contains(c))self.className=self.className?self.className+' '+c:c;}, remove:(c)=>{self.className=self.className.split(/\s+/).filter(x=>x!==c).join(' ');}, toggle:(c,f)=>{const has=self.classList.contains(c); const on=f===undefined?!has:Boolean(f); if(on&&!has)self.classList.add(c); else if(!on&&has)self.classList.remove(c);}, contains:(c)=>self.className.split(/\s+/).includes(c) };
  }
  setAttribute(k,v){ this._attrs[k]=String(v); }
  getAttribute(k){ return this._attrs[k]??null; }
  appendChild(c){ this.children.push(c); if(this.tagName==='SELECT') this.options.push(c); return c; }
  replaceChildren(...a){ this.children=[]; if(this.tagName==='SELECT')this.options=[]; a.forEach(c=>this.appendChild(c)); }
  addEventListener(ev,fn){ (this._listeners[ev]=this._listeners[ev]||[]).push(fn); }
  dispatchEvent(ev){ return this.trigger(ev.type||'change', ev); }
  focus(){}
  play(){ return Promise.resolve(); }
  pause(){}
  async trigger(ev, extra={}){ const fns=this._listeners[ev]||[]; const e={preventDefault:()=>{}, target:this, ...extra}; for(const fn of fns) await fn(e); }
  querySelector(){ return null; }
  querySelectorAll(){ return []; }
}
globalThis.Option = function(t, v) { const o = new El('option'); o.textContent = t; o.value = v; return o; };
const findAll = (r, pred) => { const out=[]; (function w(n){ if(!n||typeof n!=='object')return; if(pred(n))out.push(n); (n.children||[]).forEach(w); })(r); return out; };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts={}) => rf(String(u).startsWith('http')?u:baseUrl+u, { ...opts, headers: { ...(opts.headers||{}), Cookie: 'bao_sid=' + curAuth.token } });
globalThis.window = { location: { pathname: '/portal/info', search: '?section=media', hash: '#media', replace: () => {} }, addEventListener: () => {}, history: { replaceState: () => {} }, scrollTo: () => {} };

function buildRow1Header() {
  const hdr = new El('header', 'portal-topbar');
  const devSel = new El('select', 'dock-dev-select');
  const ttsForm = new El('form', 'dock-tts-form');
  const ttsInp = new El('input', 'dock-tts-input');
  const ttsBtn = new El('button', 'dock-tts-send');
  ttsForm.appendChild(ttsInp); ttsForm.appendChild(ttsBtn);
  hdr.appendChild(devSel); hdr.appendChild(ttsForm);
  return hdr;
}

(async () => {
  // 1) Row 1 header (#dock-dev-select + #dock-tts-form) + Slim Global Dock (no drawer) for entitled owner
  const hdrOwn = buildRow1Header();
  const dockHost = new El('section', 'global-playback-dock');
  dockHost.setAttribute('data-ytlite-entitled', '1');
  globalThis.document = {
    body: new El('body'), createElement: (t) => new El(t), createElementNS: (_ns, t) => new El(t),
    getElementById: (id) => id === 'global-playback-dock' ? dockHost : findAll(hdrOwn, (x) => x.id === id)[0] || findAll(dockHost, (x) => x.id === id)[0] || null,
    querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => curAuth.csrf } : null,
    querySelectorAll: () => [],
  };
  new Function(fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8'))();
  new Function(fs.readFileSync(path.join(staticDir, 'global_playback_dock.js'), 'utf8'))();
  globalThis.initGlobalPlaybackDock({});
  await new Promise((r) => setTimeout(r, 80));
  assert(!findAll(dockHost, (x) => x.id === 'dock-expand-btn')[0], 'slim dock has NO expand drawer button');
  assert(!findAll(dockHost, (x) => x.id === 'dock-expanded-panel')[0], 'slim dock has NO expanded drawer panel');
  assert(!findAll(dockHost, (x) => x.id === 'dock-queue-panel')[0], 'slim dock has NO duplicate queue panel');
  const devSel = findAll(hdrOwn, (x) => x.id === 'dock-dev-select')[0];
  assert(devSel && devSel.value === devOwn, 'Row 1 #dock-dev-select bound to owner device');
  const ttsInp = findAll(hdrOwn, (x) => x.id === 'dock-tts-input')[0];
  const ttsForm = findAll(hdrOwn, (x) => x.id === 'dock-tts-form')[0];
  ttsInp.value = '早安你好';
  await ttsForm.trigger('submit');
  assert(findAll(dockHost, (x) => x.id === 'dock-status')[0].textContent.includes('文字廣播'), 'TTS broadcast succeeded');

  // 2) Row 1 + Slim Global Dock for non-entitled member: keeps transport + Row 1 TTS active
  curAuth = authMem;
  const hdrMem = buildRow1Header();
  const dockMem = new El('section', 'global-playback-dock');
  dockMem.setAttribute('data-ytlite-entitled', '0');
  globalThis.document.getElementById = (id) => id === 'global-playback-dock' ? dockMem : findAll(hdrMem, (x) => x.id === id)[0] || findAll(dockMem, (x) => x.id === id)[0] || null;
  globalThis.initGlobalPlaybackDock({});
  await new Promise((r) => setTimeout(r, 60));
  assert(!findAll(dockMem, (x) => x.id === 'dock-queue-panel')[0], 'non-entitled member has NO queue panel');
  assert(Boolean(findAll(hdrMem, (x) => x.id === 'dock-tts-form')[0]), 'non-entitled member still gets Row 1 TTS broadcast');
  assert(Boolean(findAll(dockMem, (x) => x.id === 'dock-play-btn')[0]), 'non-entitled member still gets transport play button');

  // 3) info_ctrl.js renders #devices + owner #media cleanly
  curAuth = authOwn;
  const infoIds = ['info-status','device-select','info-refresh-btn','info-telemetry-list','mqtt-online-badge','mqtt-status-meta','routing-account-badge','routing-llm-badge','routing-llm-source','routing-llm-model','routing-tts-badge','routing-tts-source','routing-tts-voice','devices','media','ytlite-health-banner','info-nfs-cache-status','ytlite-queues-list','ytlite-audit-list','ytlite-refresh-status-btn','ytlite-clear-all-btn'];
  const inodes = Object.fromEntries(infoIds.map((id) => [id, new El(id.includes('select')?'select':id.includes('list')?'dl':'div', id)]));
  inodes['device-select'].value = devOwn;
  globalThis.document.getElementById = (id) => inodes[id] || null;
  new Function(fs.readFileSync(path.join(staticDir, 'info_ctrl.js'), 'utf8'))();
  globalThis.initInfoPage({});
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline && (inodes['ytlite-health-banner'].children.length < 6 || inodes['info-nfs-cache-status'].children.length < 4 || inodes['info-telemetry-list'].children.length < 4)) {
    await new Promise((r) => setTimeout(r, 25));
  }
  const dlTxt = inodes['info-telemetry-list'].children.map((c) => c.textContent).join('|');
  assert(dlTxt.includes(devOwn) && dlTxt.includes('ms'), 'telemetry dl rendered devid + P50/P95: ' + dlTxt);

  // 4) settings_dirty.js partial payload on /portal/alarms sends ONLY dnd_config (preserves nickname)
  const anodes = {
    'dnd_enabled': new El('input', 'dnd_enabled'), 'dnd_start_hhmm': new El('input', 'dnd_start_hhmm'),
    'dnd_end_hhmm': new El('input', 'dnd_end_hhmm'), 'box-settings-actions': new El('div', 'box-settings-actions'),
    'settings-dirty-hint': new El('span', 'settings-dirty-hint'), 'settings-form': new El('form', 'settings-form'),
  };
  anodes['dnd_enabled'].checked = false; anodes['dnd_start_hhmm'].value = '23:15'; anodes['dnd_end_hhmm'].value = '06:45';
  globalThis.document.getElementById = (id) => anodes[id] || null;
  new Function(fs.readFileSync(path.join(staticDir, 'settings_dirty.js'), 'utf8'))();
  const dirty = globalThis.createSettingsDirtyController({
    form: anodes['settings-form'], actionsEl: anodes['box-settings-actions'], hintEl: anodes['settings-dirty-hint'],
    setVisible: () => {}, setBanner: () => {},
  });
  const payload = dirty.readFormPayload();
  assert(Object.keys(payload).length === 1 && payload.dnd_config && payload.dnd_config.start_hhmm === '23:15', 'alarms dirty payload only contains dnd_config');
  console.log('V2_DOCK_INFO_ALARMS_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run(
                    [node, "-e", driver, base_url, static_dir,
                     json.dumps({"token": tok_own, "csrf": ctx_own.csrf_token}),
                     json.dumps({"token": tok_mno, "csrf": ctx_mno.csrf_token}),
                     dev_own, dev_mem],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertIn("V2_DOCK_INFO_ALARMS_OK", proc.stdout)
                self.assertTrue(any(d == dev_own and "早安你好" in json.dumps(p, ensure_ascii=False) for d, _dom, _i, p in broker.published))
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2)
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_m2_theme_preload_font_clamp_sidebar_controls_and_toast_coalescing(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal", "static"))
        driver = r"""
(async () => {
const fs = require('fs');
const path = require('path');
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };
const staticDir = process.argv[1];

class NodeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._l = {}; this._text = ''; this.dataset = {};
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
  appendChild(c) { if (c && typeof c === 'object') { c.parentNode = this; this.children.push(c); } return c; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((x) => x !== this); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  trigger(t) { for (const fn of (this._l[t] || [])) fn({ preventDefault() {}, target: this }); }
}

const byId = {};
const reg = (tag, id) => { const n = new NodeEl(tag, id); byId[id] = n; return n; };
const body = new NodeEl('body');
const docEl = new NodeEl('html');
const store = { bao_theme: 'dark', bao_font_px: '20' };
const scheduled = [];
globalThis.setTimeout = (fn, ms) => { const item = { fn, ms, cleared: false }; scheduled.push(item); return item; };
globalThis.clearTimeout = (item) => { if (item) item.cleared = true; };

const sidebar = reg('aside', 'portal-sidebar');
const toggleBtn = reg('button', 'sidebar-toggle-btn');
const decBtn = reg('button', 'font-dec-btn');
const incBtn = reg('button', 'font-inc-btn');
const pxReadout = reg('span', 'font-px-readout');
const themeBtns = ['auto', 'light', 'dark'].map((p) => {
  const b = new NodeEl('button'); b.className = 'theme-opt-btn'; b.setAttribute('data-theme-pref', p); sidebar.appendChild(b); return b;
});
sidebar.querySelectorAll = (sel) => (sel === '.theme-opt-btn' ? themeBtns : []);

let matchDark = true;
globalThis.window = {
  innerWidth: 1280,
  location: { pathname: '/portal/', href: 'http://127.0.0.1/portal/' },
  localStorage: { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } },
  matchMedia: () => ({ matches: matchDark, addEventListener() {} }),
  addEventListener: () => {},
};
globalThis.document = {
  documentElement: docEl,
  body,
  createElement: (t) => new NodeEl(t),
  getElementById: (id) => byId[id] || body.children.find((c) => c.id === id) || null,
  querySelector: () => null,
  querySelectorAll: () => [],
};

// 1) theme_preload.js reads bao_theme + bao_font_px without inline style
new Function(fs.readFileSync(path.join(staticDir, 'theme_preload.js'), 'utf8'))();
assert(docEl.dataset.theme === 'dark', 'preload applies dark theme');
assert(docEl.dataset.fontPx === '20', 'preload applies 20px font token');
assert(globalThis.BaoPortalTheme.clampFontPx('99') === 24 && globalThis.BaoPortalTheme.clampFontPx('3') === 12, 'font clamps to 12..24');

// 2) sidebar_nav.js updates theme + font controls & persists localStorage
new Function(fs.readFileSync(path.join(staticDir, 'sidebar_nav.js'), 'utf8'))();
globalThis.initCollapsibleSidebar({ page: 'dashboard' });
assert(pxReadout.textContent === '20px', 'sidebar readout reflects preloaded 20px');
themeBtns[1].trigger('click');
assert(store.bao_theme === 'light' && docEl.dataset.theme === 'light' && themeBtns[1].getAttribute('aria-pressed') === 'true', 'light theme persisted');
themeBtns[0].trigger('click');
assert(store.bao_theme === 'auto' && docEl.dataset.theme === 'dark', 'auto follows matchMedia dark');
incBtn.trigger('click'); incBtn.trigger('click'); incBtn.trigger('click'); incBtn.trigger('click'); incBtn.trigger('click');
assert(store.bao_font_px === '24' && pxReadout.textContent === '24px', 'font upper clamp 24px enforced');
decBtn.trigger('click');
assert(store.bao_font_px === '23' && docEl.dataset.fontPx === '23', 'font decrement updates live');

// 3) portal_toast.js coalescing & auto-expiry + portal_common.js wiring
new Function(fs.readFileSync(path.join(staticDir, 'portal_toast.js'), 'utf8'))();
new Function(fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8'))();
const banner = reg('div', 'status-banner');
globalThis.BaoPortalCommon.setBanner(banner, '已儲存設定', false);
globalThis.BaoPortalCommon.setBanner(banner, '已儲存設定', false);
const stack = byId['portal-toast-stack'] || body.children.find((c) => c.id === 'portal-toast-stack');
assert(stack && stack.children.length === 1, 'identical toast key coalesces into single row');
assert(stack.children[0].textContent.includes('(×2)'), 'coalesced toast shows counter (×2)');
globalThis.BaoPortalCommon.setBanner(banner, '欄位驗證錯誤', true);
assert(banner.className === 'status-banner err' && stack.children.length === 1, 'validation error keeps inline banner cleanly without adding toast');
const activeTimer = scheduled.filter((t) => !t.cleared).pop();
assert(activeTimer && activeTimer.ms === 4000, 'status toast scheduled for 4000ms auto-expiry');
activeTimer.fn();
assert(stack.children.length === 0, 'toast auto-removed cleanly after expiry');
console.log('M2_THEME_TOAST_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("M2_THEME_TOAST_OK", proc.stdout)

    def test_m3_icons_tooltips_overflow_and_destructive_guards(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal", "static"))
        portal_py_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal"))

        # Assert zero legacy UI control emojis remain in portal python modules or static JS
        for dpath, exts in ((portal_py_dir, (".py",)), (static_dir, (".js",))):
            for fname in sorted(os.listdir(dpath)):
                if not any(fname.endswith(ext) for ext in exts):
                    continue
                with open(os.path.join(dpath, fname), encoding="utf-8") as fp:
                    txt = fp.read()
                for emoji in ("☰", "📌", "▶", "🎧", "▲", "⏰", "💾", "📢", "⏹", "🔊"):
                    self.assertNotIn(emoji, txt, f"legacy emoji {emoji!r} found in {fname}")

        driver = r"""
const fs = require('fs');
const path = require('path');
const assert = (c, m) => { if (!c) throw new Error(m); };
const staticDir = process.argv[1];

class El {
  constructor(t, ns = null) {
    this.tagName = String(t).toUpperCase(); this.ns = ns; this.id = ''; this.className = '';
    this.children = []; this._attrs = {}; this._listeners = {}; this.textContent = '';
    this.hidden = false; this.disabled = false; this.open = false; this.type = '';
    this.value = ''; this.checked = false; this.options = []; this.focused = false;
    const self = this;
    this.classList = {
      add: (c) => { if (!self.classList.contains(c)) self.className = self.className ? self.className + ' ' + c : c; },
      remove: (c) => { self.className = self.className.split(/\s+/).filter(x => x !== c).join(' '); },
      toggle: (c, f) => { const h = self.classList.contains(c); const on = f === undefined ? !h : Boolean(f); if (on && !h) self.classList.add(c); else if (!on && h) self.classList.remove(c); },
      contains: (c) => self.className.split(/\s+/).includes(c),
    };
  }
  setAttribute(k, v) { this._attrs[k] = String(v); if (k === 'open') this.open = true; }
  getAttribute(k) { return this._attrs[k] ?? null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(c) { this.children.push(c); if (this.tagName === 'SELECT') this.options.push(c); return c; }
  replaceChildren(...a) { this.children = []; if (this.tagName === 'SELECT') this.options = []; a.forEach(c => this.appendChild(c)); }
  addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); }
  contains(node) { if (node === this) return true; return this.children.some((c) => c === node || (c.contains && c.contains(node))); }
  focus() { this.focused = true; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = (n) => {
      for (const c of n.children || []) {
        if (sel === 'button:not(:disabled)' && c.tagName === 'BUTTON' && !c.disabled) out.push(c);
        else if (sel === 'summary' && c.tagName === 'SUMMARY') out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  closest(sel) { return sel === '[data-tooltip]' && this._attrs['data-tooltip'] ? this : null; }
  getBoundingClientRect() { return { left: 20, right: 80, width: 60, height: 44 }; }
  async trigger(ev, extra = {}) {
    if (ev === 'toggle') this.open = !this.open;
    const fns = this._listeners[ev] || [];
    for (const fn of fns) {
      await fn({ target: this, preventDefault: () => {}, ...extra });
    }
  }
}

const docListeners = {};
const allDetails = [];
const byId = {};
const reg = (t, id = '') => { const n = new El(t); n.id = id; if (id) byId[id] = n; return n; };
const findById = (id) => {
  if (byId[id]) return byId[id];
  const walk = (n) => {
    if (!n) return null;
    if (n.id === id) return n;
    for (const c of n.children || []) { const r = walk(c); if (r) return r; }
    return null;
  };
  for (const root of Object.values(byId)) { const r = walk(root); if (r) return r; }
  return null;
};
const fakeDoc = {
  createElement: (t) => { const n = new El(t); if (t === 'details') allDetails.push(n); return n; },
  createElementNS: (ns, t) => new El(t, ns),
  getElementById: findById,
  addEventListener: (ev, fn) => { (docListeners[ev] = docListeners[ev] || []).push(fn); },
  querySelector: () => null,
  querySelectorAll: (sel) => sel === 'details.action-overflow[open]' ? allDetails.filter((d) => d.open) : [],
};
const fireDoc = async (ev, evObj) => { for (const fn of docListeners[ev] || []) await fn(evObj); };

(async () => {
  globalThis.window = { innerWidth: 390, innerHeight: 800, addEventListener: () => {} };
  globalThis.document = fakeDoc;
  globalThis.location = { pathname: '/portal/alarms', hash: '' };
  globalThis.Option = function (t = '', v = '') { const o = new El('option'); o.textContent = String(t); o.value = String(v); return o; };
  new Function(fs.readFileSync(path.join(staticDir, 'portal_icons.js'), 'utf8'))();
  const icons = globalThis.BaoPortalIcons;
  for (const name of ['menu', 'pin', 'play', 'more', 'trash', 'check', 'alarm', 'save', 'broadcast', 'stop']) {
    const svg = icons.createIcon(name, 16);
    assert(svg.ns === 'http://www.w3.org/2000/svg' && svg.getAttribute('data-icon') === name && svg.children.length >= 1, `svg icon ${name}`);
  }

  // Long-press 460ms opens tooltip; Escape / outside click closes overflow; right/bottom edge aligns cleanly
  const tipBtn = reg('button');
  tipBtn.setAttribute('title', 'dup-native');
  icons.attachTooltip(tipBtn, '刪除項目');
  assert(tipBtn.getAttribute('aria-label') === '刪除項目' && tipBtn.getAttribute('data-tooltip') === '刪除項目' && tipBtn.getAttribute('title') === null, 'tooltip mirrors aria-label and strips native title');
  const rightEdgeBtn = reg('button');
  rightEdgeBtn.getBoundingClientRect = () => ({ left: 330, right: 374, top: 760, bottom: 790, width: 44, height: 30 });
  icons.attachTooltip(rightEdgeBtn, '加到《測試播放清單》');
  await fireDoc('pointerenter', { target: rightEdgeBtn });
  assert(rightEdgeBtn.getAttribute('data-tooltip-align') === 'end', 'right-edge button aligns tooltip to end');
  assert(rightEdgeBtn.getAttribute('data-tooltip-pos') === 'top', 'bottom-edge button flips tooltip upward');
  await fireDoc('touchstart', { target: tipBtn, touches: [{ clientX: 10, clientY: 10 }] });
  await new Promise((r) => setTimeout(r, 490));
  assert(tipBtn.getAttribute('data-tooltip-open') === '1', 'long-press >=450ms opens data-tooltip-open');
  await fireDoc('touchend', {});
  assert(tipBtn.getAttribute('data-tooltip-open') === null, 'touchend clears data-tooltip-open');

  const m1 = icons.makeOverflowMenu([{ label: '刪除', className: 'btn-danger', onClick: () => {} }], '更多');
  const m2 = icons.makeOverflowMenu([{ label: '上移', onClick: () => {} }], '更多2');
  m1.open = true; m2.open = false;
  await fireDoc('keydown', { key: 'Escape' });
  assert(m1.open === false && m1.children[0].focused === true, 'Escape closes overflow and restores focus to summary');
  m1.open = true;
  await fireDoc('click', { target: tipBtn });
  assert(m1.open === false, 'outside click closes open overflow');

  // Destructive confirmModal cancel prevents DELETE in box_alarms.js
  for (const id of ['box-alarms-panel', 'alarm-status']) reg('div', id);
  new Function(fs.readFileSync(path.join(staticDir, 'box_alarms.js'), 'utf8'))();
  let deleteCalls = 0;
  let confirmCalls = 0;
  const alarmsCtrl = globalThis.initBoxAlarms({
    alarmsPanel: byId['box-alarms-panel'],
    statusEl: byId['alarm-status'],
    apiJson: async (_u, opts) => { if (opts && opts.method === 'DELETE') deleteCalls += 1; return {}; },
    setBanner: () => {},
    withButtonBusy: (_b, _l, fn) => fn(),
    confirmModal: async () => { confirmCalls += 1; return false; },
    onReload: async () => {},
  });
  alarmsCtrl.setDevid('dev-1');
  alarmsCtrl.renderAlarms([{ alarm_id: 'a1', time_hhmm: '07:30', repeat_mask: 'daily', enabled: true, alarm_mode: 'nag', ringtone_type: 'default', label: '早安' }]);
  const allBtns = [];
  const walkBtns = (n) => { for (const c of n.children || []) { if (c.tagName === 'BUTTON') allBtns.push(c); walkBtns(c); } };
  walkBtns(byId['box-alarms-panel']);
  const alarmDel = allBtns.find((b) => b.getAttribute('aria-label') === '刪除鬧鐘');
  assert(Boolean(alarmDel), 'alarm delete button has aria-label 刪除鬧鐘');
  await alarmDel.trigger('click');
  assert(confirmCalls === 1 && deleteCalls === 0, 'cancelled alarm delete triggers confirmModal without DELETE');

  // Destructive confirmModal cancel prevents DELETE in playback_studio.js
  for (const id of ['studio-playlists-root', 'studio-discover-root', 'media-status']) reg('div', id);
  const plResp = { playlists: [{ playlist_id: 'p1', name: '清單1', items: [{ item_id: 'i1', video_id: 'v1', title: 'Track 1', author: 'A' }] }] };
  new Function(fs.readFileSync(path.join(staticDir, 'playback_studio.js'), 'utf8'))();
  confirmCalls = 0; deleteCalls = 0;
  globalThis.initPlaybackStudio({
    statusEl: byId['media-status'],
    apiJson: async (url, opts) => {
      if (opts && opts.method === 'DELETE') deleteCalls += 1;
      if (url === '/api/portal/playlists') return plResp;
      if (url.startsWith('/api/portal/playlists/')) return { playlist: plResp.playlists[0] };
      return { items: [] };
    },
    setBanner: () => {},
    confirmModal: async () => { confirmCalls += 1; return false; },
    withButtonBusy: (_b, _l, fn) => fn(),
    getActiveDevid: () => 'dev-1',
  });
  await new Promise((r) => setTimeout(r, 30));
  allBtns.length = 0;
  walkBtns(byId['studio-playlists-root']);
  const trDel = allBtns.find((b) => b.textContent === '移除曲目');
  assert(Boolean(trDel), 'track remove item rendered in studio overflow');
  await trDel.trigger('click');
  assert(confirmCalls === 1 && deleteCalls === 0, 'cancelled track delete triggers confirmModal without DELETE');
  console.log('M3_ICONS_DESTRUCTIVE_GUARDS_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("M3_ICONS_DESTRUCTIVE_GUARDS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
