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
                self.assertRegex(manifest["style_base.css"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["style_studio.css"], r"^[0-9a-f]{12}$")
                self.assertRegex(manifest["app.js"], r"^[0-9a-f]{12}$")
                self.assertIn(f'/portal/static/style_base.css?v={manifest["style_base.css"]}', dash_own)
                self.assertIn(f'/portal/static/style_studio.css?v={manifest["style_studio.css"]}', dash_own)
                self.assertIn(f'/portal/static/app.js?v={manifest["app.js"]}', dash_own)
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

                # TV-2: All 7 canonical pages carry #global-playback-dock and ZERO duplicate sub-page playback decks
                canonical_paths = ["/portal/", "/portal/alarms", "/portal/media", "/portal/history", "/portal/settings", "/portal/admin", "/portal/info"]
                for p in canonical_paths:
                    html = router.handle("GET", p, {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                    self.assertIn('id="global-playback-dock"', html, p)
                    for forbidden in ('id="playback-mini-player"', 'id="box-playback-deck"', 'id="box-mqtt-remote-card"', 'id="ytlite-curation-card"'):
                        self.assertNotIn(forbidden, html, f"{forbidden} found in {p}")

                # TV-2/TV-4: Tabbed /portal/media, /portal/settings, /portal/admin, /portal/info
                med_html = router.handle("GET", "/portal/media", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for needle in ('id="media-tabs"', "歌單", "探索", "頻道過濾", "紀錄"):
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

(async () => {
  // 1) Global Dock for entitled owner: starts collapsed, expands, casts playlist & sends TTS broadcast
  const dockHost = new El('section', 'global-playback-dock');
  dockHost.setAttribute('data-ytlite-entitled', '1');
  globalThis.document = {
    body: new El('body'), createElement: (t) => new El(t), createElementNS: (_ns, t) => new El(t),
    getElementById: (id) => id === 'global-playback-dock' ? dockHost : findAll(dockHost, (x) => x.id === id)[0] || null,
    querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => curAuth.csrf } : null,
    querySelectorAll: () => [],
  };
  new Function(fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8'))();
  new Function(fs.readFileSync(path.join(staticDir, 'global_playback_dock.js'), 'utf8'))();
  globalThis.initGlobalPlaybackDock({});
  await new Promise((r) => setTimeout(r, 80));
  const expBtn = findAll(dockHost, (x) => x.id === 'dock-expand-btn')[0];
  const expPanel = findAll(dockHost, (x) => x.id === 'dock-expanded-panel')[0];
  assert(expBtn.getAttribute('aria-expanded') === 'false' && expPanel.classList.contains('hidden'), 'dock starts collapsed');
  await expBtn.trigger('click');
  assert(expBtn.getAttribute('aria-expanded') === 'true' && !expPanel.classList.contains('hidden'), 'dock toggles expanded');
  assert(Boolean(findAll(dockHost, (x) => x.id === 'dock-queue-panel')[0]), 'entitled owner sees queue panel');
  const ttsInp = findAll(dockHost, (x) => x.id === 'dock-tts-input')[0];
  const ttsForm = findAll(dockHost, (x) => x.id === 'dock-tts-form')[0];
  ttsInp.value = '早安你好';
  await ttsForm.trigger('submit');
  assert(findAll(dockHost, (x) => x.id === 'dock-status')[0].textContent.includes('文字廣播'), 'TTS broadcast succeeded');

  // 2) Global Dock for non-entitled member: hides queue panel, keeps transport + TTS active
  curAuth = authMem;
  const dockMem = new El('section', 'global-playback-dock');
  dockMem.setAttribute('data-ytlite-entitled', '0');
  globalThis.document.getElementById = (id) => id === 'global-playback-dock' ? dockMem : findAll(dockMem, (x) => x.id === id)[0] || null;
  globalThis.initGlobalPlaybackDock({});
  await new Promise((r) => setTimeout(r, 60));
  assert(!findAll(dockMem, (x) => x.id === 'dock-queue-panel')[0], 'non-entitled member has NO queue panel');
  assert(Boolean(findAll(dockMem, (x) => x.id === 'dock-tts-form')[0]), 'non-entitled member still gets TTS broadcast');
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


if __name__ == "__main__":
    unittest.main()
