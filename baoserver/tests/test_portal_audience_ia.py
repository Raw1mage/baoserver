"""Tests for XiaoBao Portal 3-group audience IA, /portal/remote, /portal/info, and auth parity."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import shutil
import subprocess
import threading
import unittest

from baoserver.core.config import BaoConfig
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


class PortalAudienceIaTests(unittest.TestCase):
    def test_tv1_tv2_tv4_tv5_three_group_menu_rbac_and_page_purification(self) -> None:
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
                tok_own, csrf_own = rt.sessions.create_session(owner.user_id)
                tok_mno, ctx_mno = rt.sessions.create_session(mem_no.user_id)
                tok_myes, ctx_myes = rt.sessions.create_session(mem_yes.user_id)
                router = PortalRouter(rt)

                # TV-1a: owner sees all 3 audience groups in order; advanced groups collapsed on dashboard
                dash_own = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                pos = [dash_own.index(lbl) for lbl in ("使用者功能", "系統設定", "系統資訊")]
                self.assertEqual(pos, sorted(pos))
                self.assertIn('<details class="nav-audience-group nav-group-settings">', dash_own)
                self.assertIn('<details class="nav-audience-group nav-group-info">', dash_own)
                for lbl in (
                    "我的音箱總覽", "遙控與鬧鐘", "播放清單", "音樂與節目探索", "常聽頻道與過濾",
                    "播放紀錄", "對話紀錄", "音箱能力與語音引擎", "AI 人設與金鑰連線", "AI 代理連線",
                    "家庭成員與權限", "媒體引擎參數與金鑰", "裝置連線與效能統計", "媒體服務健康與佇列監控",
                ):
                    self.assertIn(lbl, dash_own)
                self.assertIn("?v=32", dash_own)
                self.assertNotIn("?v=31", dash_own)

                # TV-1b: settings/info auto-open their own <details> group on SSR
                set_own = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertIn('<details class="nav-audience-group nav-group-settings" open>', set_own)
                self.assertIn('<details class="nav-audience-group nav-group-info">', set_own)
                info_own = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertIn('<details class="nav-audience-group nav-group-info" open>', info_own)
                self.assertIn('<details class="nav-audience-group nav-group-settings">', info_own)

                # TV-1c: un-entitled member does NOT see owner-only or media items
                dash_mno = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_mno}"}).body.decode("utf-8")
                for hidden_lbl in ("家庭成員與權限", "媒體引擎參數與金鑰", "媒體服務健康與佇列監控", "播放清單", "音樂與節目探索", 'id="playback-mini-player"'):
                    self.assertNotIn(hidden_lbl, dash_mno)
                for kept_lbl in ("我的音箱總覽", "遙控與鬧鐘", "對話紀錄", "音箱能力與語音引擎", "裝置連線與效能統計"):
                    self.assertIn(kept_lbl, dash_mno)

                # TV-2a: fail-closed 403 on /portal/info?section=media for member + #media absent from /portal/info
                r_info_mem = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_myes}"})
                self.assertEqual(r_info_mem.status, 200)
                self.assertNotIn('id="media"', r_info_mem.body.decode("utf-8"))
                r_info_med_deny = router.handle("GET", "/portal/info?section=media", {"Cookie": f"bao_sid={tok_myes}"})
                self.assertEqual(r_info_med_deny.status, 403)
                self.assertEqual(json.loads(r_info_med_deny.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                # TV-2b: fail-closed 403 YTLITE_PERMISSION_DENIED parity on live channel search/resolve/preview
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

                # Un-entitled member CAN still manage own saved topics/prefs CRUD
                r_tp = router.handle("POST", "/api/portal/media/topics", hdr_mno, b'{"topic_name":"T","query_text":"q"}')
                self.assertEqual(r_tp.status, 201)

                # Entitled member CAN call channel search
                hdr_myes = {"Cookie": f"bao_sid={tok_myes}", "X-CSRF-Token": ctx_myes.csrf_token, "Content-Type": "application/json"}
                r_ok = router.handle("POST", "/api/portal/media/channels/search", hdr_myes, b'{"query":"news"}')
                self.assertEqual(r_ok.status, 200)

                # TV-4 & TV-5: /portal/ytlite stripped of curation & read-only monitoring; /portal/info has consolidated panels
                yt_html = router.handle("GET", "/portal/ytlite", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertIn('id="config"', yt_html)
                self.assertIn('id="ytlite-config-form"', yt_html)
                for removed in ('id="ytlite-curation-card"', 'id="ytlite-health-banner"', 'id="ytlite-probe-form"', 'id="ytlite-queues-list"', 'id="ytlite-audit-list"'):
                    self.assertNotIn(removed, yt_html)

                info_med_html = router.handle("GET", "/portal/info?section=media", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for present in ('id="ytlite-health-banner"', 'id="info-nfs-cache-status"', 'id="ytlite-probe-form"', 'id="ytlite-queues-list"', 'id="ytlite-audit-list"'):
                    self.assertIn(present, info_med_html)

                # CSP & zero innerHTML/style= on new JS modules
                for js_name in ("remote_ctrl.js", "info_ctrl.js", "settings_ctrl.js", "sidebar_nav.js"):
                    js_resp = router.handle("GET", f"/portal/static/{js_name}")
                    self.assertEqual(js_resp.status, 200)
                    js_txt = js_resp.body.decode("utf-8")
                    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
                        self.assertNotIn(sink, js_txt)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv3_tv5_remote_settings_partial_save_and_info_ctrl_js_e2e(self) -> None:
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
            try:
                owner = rt.auth.create_user("owner_e2e3", "OwnerPass!123", role="owner")
                devid = "box-ia3-e2e"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid=devid,
                    updates={"nickname": "客廳小豹", "dnd_config": {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"}},
                )
                tok, ctx = rt.sessions.create_session(owner.user_id)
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
const [baseUrl, staticDir, authRaw, devid] = process.argv.slice(1);
const auth = JSON.parse(authRaw);
class El {
  constructor(t, id='') { this.tagName=String(t).toUpperCase(); this.id=id; this.className=''; this.children=[]; this._attrs={}; this._listeners={}; this.hidden=false; this.value=''; this.checked=false; this.textContent='';
    this.classList={ _s:this, add:(c)=>{this.className=this.className?this.className+' '+c:c;}, remove:(c)=>{this.className=this.className.split(/\s+/).filter(x=>x!==c).join(' ');}, toggle:(c,f)=>{const has=this.classList.contains(c); const on=f===undefined?!has:Boolean(f); if(on&&!has)this.classList.add(c); else if(!on&&has)this.classList.remove(c);}, contains:(c)=>this.className.split(/\s+/).includes(c) };
  }
  setAttribute(k,v){ this._attrs[k]=String(v); }
  getAttribute(k){ return this._attrs[k]??null; }
  appendChild(c){ this.children.push(c); return c; }
  replaceChildren(...a){ this.children=[...a]; }
  addEventListener(ev,fn){ (this._listeners[ev]=this._listeners[ev]||[]).push(fn); }
  async trigger(ev, extra={}){ const fns=this._listeners[ev]||[]; const e={preventDefault:()=>{}, target:this, ...extra}; for(const fn of fns) await fn(e); }
  querySelector(){ return null; }
  querySelectorAll(){ return []; }
}
const rf = globalThis.fetch;
globalThis.fetch = (u, opts={}) => rf(String(u).startsWith('http')?u:baseUrl+u, { ...opts, headers: { ...(opts.headers||{}), Cookie: 'bao_sid=' + auth.token } });
globalThis.window = { location: { pathname: '/portal/info', search: '?section=media', hash: '#media', replace: () => {} }, addEventListener: () => {} };

(async () => {
  // 1) info_ctrl.js renders both #devices routing/telemetry and owner #media health/NFS/audit
  const infoIds = ['info-status','device-select','info-refresh-btn','info-telemetry-list','mqtt-online-badge','mqtt-status-meta','routing-account-badge','routing-llm-badge','routing-llm-source','routing-llm-model','routing-tts-badge','routing-tts-source','routing-tts-voice','devices','media','ytlite-health-banner','info-nfs-cache-status','ytlite-queues-list','ytlite-audit-list','ytlite-refresh-status-btn','ytlite-clear-all-btn'];
  const inodes = Object.fromEntries(infoIds.map((id) => [id, new El(id.includes('select')?'select':id.includes('list')?'dl':'div', id)]));
  inodes['device-select'].value = devid;
  globalThis.document = {
    body: new El('body'), createElement: (t) => new El(t),
    getElementById: (id) => inodes[id] || null,
    querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
    querySelectorAll: () => [],
  };
  new Function(fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8'))();
  new Function(fs.readFileSync(path.join(staticDir, 'info_ctrl.js'), 'utf8'))();
  globalThis.initInfoPage({});
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline && (inodes['ytlite-health-banner'].children.length < 6 || inodes['info-nfs-cache-status'].children.length < 4 || inodes['info-telemetry-list'].children.length < 4)) {
    await new Promise((r) => setTimeout(r, 25));
  }
  const dlTxt = inodes['info-telemetry-list'].children.map((c) => c.textContent).join('|');
  assert(dlTxt.includes(devid) && dlTxt.includes('ms'), 'telemetry dl rendered devid + P50/P95: ' + dlTxt);
  assert(inodes['ytlite-health-banner'].children.length >= 6, 'media health tiles rendered');
  assert(inodes['info-nfs-cache-status'].children.length >= 4, 'NFS cache status rendered');

  // 2) settings_dirty.js partial payload on /portal/remote sends ONLY dnd_config (preserves nickname)
  const rnodes = {
    'dnd_enabled': new El('input', 'dnd_enabled'),
    'dnd_start_hhmm': new El('input', 'dnd_start_hhmm'),
    'dnd_end_hhmm': new El('input', 'dnd_end_hhmm'),
    'box-settings-actions': new El('div', 'box-settings-actions'),
    'settings-dirty-hint': new El('span', 'settings-dirty-hint'),
    'settings-form': new El('form', 'settings-form'),
  };
  rnodes['dnd_enabled'].checked = false;
  rnodes['dnd_start_hhmm'].value = '23:15';
  rnodes['dnd_end_hhmm'].value = '06:45';
  globalThis.document.getElementById = (id) => rnodes[id] || null;
  new Function(fs.readFileSync(path.join(staticDir, 'settings_dirty.js'), 'utf8'))();
  const dirty = globalThis.createSettingsDirtyController({
    form: rnodes['settings-form'], actionsEl: rnodes['box-settings-actions'], hintEl: rnodes['settings-dirty-hint'],
    setVisible: () => {}, setBanner: () => {},
  });
  const payload = dirty.readFormPayload();
  assert(Object.keys(payload).length === 1 && payload.dnd_config && payload.dnd_config.start_hhmm === '23:15', 'remote dirty payload only contains dnd_config');
  console.log('IA_INFO_AND_PARTIAL_DIRTY_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run([node, "-e", driver, base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token}), devid], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertIn("IA_INFO_AND_PARTIAL_DIRTY_OK", proc.stdout)

                # Confirm partial settings update preserves DND and vice versa
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"nickname": "書房小豹"})
                kept = rt.settings.get_settings_for_user(user_id=owner.user_id, devid=devid)
                self.assertEqual(kept.nickname, "書房小豹")
                self.assertTrue(kept.dnd_config["enabled"])
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"dnd_config": {"enabled": False, "start_hhmm": "23:15", "end_hhmm": "06:45"}})
                kept2 = rt.settings.get_settings_for_user(user_id=owner.user_id, devid=devid)
                self.assertEqual(kept2.nickname, "書房小豹")
                self.assertFalse(kept2.dnd_config["enabled"])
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
