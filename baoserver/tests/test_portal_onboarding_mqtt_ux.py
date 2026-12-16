"""Regression tests for PORTAL-onboarding-pair-merge (unified onboarding/pair + MQTT error localization)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.edge.h2asr import _sanitize_provider_error_detail
from baoserver.edge.mqtt_broker import MqttBrokerError
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.tts.base import TtsResult


class PortalOnboardingPairAndMqttUxTest(unittest.TestCase):
    def test_ssr_single_pair_form_in_onboarding_and_cache_buster_v9(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                owner = rt.auth.create_user("owner_p9", "OwnerPass!123", role="owner")
                tok, _ctx = rt.sessions.create_session(owner.user_id)
                r_dash = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok}"})
                self.assertEqual(r_dash.status, 200)
                html = r_dash.body.decode("utf-8")

                # 1) Single #pair-form directly inside #onboarding-card Step 2, no duplicate card
                self.assertEqual(html.count('id="pair-form"'), 1)
                self.assertEqual(html.count('id="pair_code"'), 1)
                self.assertEqual(html.count('id="pair-status"'), 1)
                self.assertNotIn("配對新的小豹音箱", html)
                self.assertIn('id="onboarding-details"', html)
                self.assertIn('id="onboarding-summary"', html)
                self.assertIn('id="toggle-onboarding-pair-btn"', html)
                self.assertLess(
                    html.index('id="onboarding-step-pair"'),
                    html.index('id="pair-form"'),
                )
                onboard_idx = html.index('id="onboarding-details"')
                self.assertLess(
                    html.index('id="pair-form"'),
                    html.index("</details>", onboard_idx),
                )

                # 2) Per-file sha12 asset manifest + flattened CSS (zero @import, zero ?v=33) + Cache-Control: no-cache + ETag/304
                self.assertNotIn("style.css?", html)
                self.assertNotIn("?v=33", html)
                self.assertNotIn("?v=32", html)
                m_man = re.search(r'<meta name="portal-asset-manifest" content="([^"]+)">', html)
                self.assertIsNotNone(m_man)
                import html as html_lib
                manifest = json.loads(html_lib.unescape(m_man.group(1)))
                self.assertIn(f'style_base.css?v={manifest["style_base.css"]}', html)
                self.assertIn(f'style_studio.css?v={manifest["style_studio.css"]}', html)
                self.assertIn(f'app.js?v={manifest["app.js"]}', html)
                r_app = router.handle("GET", "/portal/static/app.js")
                self.assertEqual(r_app.status, 200)
                self.assertEqual(r_app.headers["Cache-Control"], "no-cache")
                app_txt = r_app.body.decode("utf-8")
                self.assertNotIn("?v=33", app_txt)
                for mod in ("portal_common.js", "sidebar_nav.js", "global_playback_dock.js", "dashboard.js", "alarms_ctrl.js", "settings_ctrl.js", "admin_ctrl.js", "info_ctrl.js", "media_channels.js", "media_topics.js", "playback_studio.js", "media_prefs.js"):
                    self.assertRegex(manifest.get(mod, ""), r"^[0-9a-f]{12}$")
                    self.assertIn(f'assetUrl("{mod}")', app_txt)
                r_sctrl = router.handle("GET", "/portal/static/settings_ctrl.js")
                self.assertEqual(r_sctrl.status, 200)
                sctrl_txt = r_sctrl.body.decode("utf-8")
                self.assertNotIn("?v=33", sctrl_txt)
                for mod in ("curl_parser.js", "credentials.js", "settings_dirty.js", "agents.js"):
                    self.assertRegex(manifest.get(mod, ""), r"^[0-9a-f]{12}$")
                    self.assertIn(f'loadAsset("{mod}")', sctrl_txt)
                r_actrl = router.handle("GET", "/portal/static/alarms_ctrl.js")
                self.assertEqual(r_actrl.status, 200)
                actrl_txt = r_actrl.body.decode("utf-8")
                self.assertNotIn("?v=33", actrl_txt)
                for mod in ("box_alarms_nag_ui.js", "box_alarms.js", "box_timers.js", "settings_dirty.js"):
                    self.assertRegex(manifest.get(mod, ""), r"^[0-9a-f]{12}$")
                    self.assertIn(f'loadAsset("{mod}")', actrl_txt)
                r_set = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok}"})
                self.assertEqual(r_set.status, 200)
                set_html = r_set.body.decode("utf-8")
                self.assertIn('id="box-settings-actions" class="actions hidden" hidden', set_html)
                self.assertIn('id="box-settings-save-btn"', set_html)
                self.assertIn('id="box-settings-cancel-btn"', set_html)
                r_box = router.handle("GET", "/portal/static/box_alarms.js")
                self.assertEqual(r_box.status, 200)
                box_txt = r_box.body.decode("utf-8")
                self.assertNotIn('.type = "time"', box_txt)
                self.assertNotIn("enterEditAlarm", box_txt)
                self.assertNotIn("alarm-edit-cancel-btn", box_txt)
                self.assertNotIn("alarm-yt-title", box_txt)
                self.assertIn("alarm-sheet", box_txt)
                self.assertIn("alarm-hour", box_txt)
                self.assertIn("alarm-min", box_txt)
                r_css = router.handle("GET", "/portal/static/style.css")
                r_studio = router.handle("GET", "/portal/static/style_studio.css")
                self.assertEqual(r_css.status, 200)
                self.assertEqual(r_studio.status, 200)
                self.assertEqual(r_css.headers["Cache-Control"], "no-cache")
                self.assertIn("ETag", r_css.headers)
                self.assertNotIn("@import", r_css.body.decode("utf-8"))
                self.assertEqual(router.handle("GET", "/portal/static/style.css", {"If-None-Match": r_css.headers["ETag"]}).status, 304)
                css_txt = r_studio.body.decode("utf-8")
                for cls_rule in (".alarm-create-form", ".alarm-sheet-wrap", ".alarm-sheet", ".alarm-cell-input", ".alarm-cell-select", ".alarm-add-row"):
                    self.assertIn(cls_rule, css_txt)
            finally:
                rt.close()

    def test_h2asr_provider_error_detail_preserves_512_chars_and_redacts_secrets(self):
        prefix = "cmsgw upstream http 502 error payload wrapper: " + ("x" * 130) + " "
        inner = '{"error":{"code":"EXT_PROVIDER_ERROR","message":"upstream relay quota exhausted with Bearer secret-tok-999 and AIzaSySecretKey12345678 and ?key=secretQ1"}}'
        detail = _sanitize_provider_error_detail(prefix + inner, max_len=512)
        self.assertIn("EXT_PROVIDER_ERROR", detail)
        self.assertIn("upstream relay quota exhausted", detail)
        self.assertNotIn("secret-tok-999", detail)
        self.assertNotIn("AIzaSySecretKey12345678", detail)
        self.assertNotIn("secretQ1", detail)
        self.assertLessEqual(len(detail), 512)

    def test_static_js_zero_undeclared_common_helper_calls(self):
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
        with open(os.path.join(static_dir, "app.js"), encoding="utf-8") as f:
            app_src = f.read()
        for helper in ("getCsrfToken", "setBanner", "apiJson", "confirmModal", "withButtonBusy"):
            self.assertIn(f"function {helper}(", app_src, f"app.js missing wrapper for {helper}")

        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        audit_js = r"""
const fs = require('fs');
const path = require('path');
const dir = process.argv[1];
const commonFns = ['getCsrfToken','setBanner','withButtonBusy','activateTabGroup','bindTabGroup','formatMqttError','apiJson','confirmModal','escHtml'];
for (const fname of fs.readdirSync(dir).filter(x => x.endsWith('.js')).sort()) {
  if (fname === 'portal_common.js') continue;
  const src = fs.readFileSync(path.join(dir, fname), 'utf8');
  const decls = new Set();
  for (const m of src.matchAll(/(?:async\s+)?function\s+([A-Za-z_$][\w$]*)/g)) decls.add(m[1]);
  for (const m of src.matchAll(/(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=/g)) decls.add(m[1]);
  for (const m of src.matchAll(/(?:const|let|var)\s*\{\s*([^}]+)\s*\}/g)) {
    for (const part of m[1].split(',')) { const k = part.split(':').pop().split('=')[0].trim(); if (k) decls.add(k); }
  }
  const initM = src.match(/init[A-Za-z]+\s*(?:=\s*function[^(]*)?\(\s*\{\s*([^}]+)\s*\}/);
  if (initM) { for (const part of initM[1].split(',')) { const k = part.split(':').pop().split('=')[0].trim(); if (k) decls.add(k); } }
  for (const sym of commonFns) {
    if (decls.has(sym)) continue;
    const rx = new RegExp('(?<![.\\w$])' + sym + '\\s*\\(');
    if (rx.test(src)) throw new Error('UNDECLARED_' + sym + '_IN_' + fname);
  }
}
console.log('STATIC_JS_HELPER_AUDIT_OK');
"""
        res = subprocess.run([node, "-e", audit_js, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("STATIC_JS_HELPER_AUDIT_OK", res.stdout)

    def test_node_e2e_collapsible_onboarding_and_mqtt_error_sanitization(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            srv = None
            th = None
            try:
                owner = rt.auth.create_user("owner_ux9", "OwnerPass!123", role="owner")
                tok, ctx = rt.sessions.create_session(owner.user_id)

                class _Handler(BaseHTTPRequestHandler):
                    def log_message(self, fmt, *args):
                        pass

                    def _dispatch(self, method):
                        ln = int(self.headers.get("Content-Length") or "0")
                        req_body = self.rfile.read(ln) if ln > 0 else b""
                        req_hdrs = {k: v for k, v in self.headers.items()}
                        resp = router.handle(method, self.path, req_hdrs, req_body)
                        self.send_response(resp.status)
                        for k, v in resp.headers.items():
                            self.send_header(k, v)
                        self.end_headers()
                        self.wfile.write(resp.body)

                    def do_GET(self): self._dispatch("GET")
                    def do_POST(self): self._dispatch("POST")
                    def do_PATCH(self): self._dispatch("PATCH")

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_port}"

                node = shutil.which("node")
                if not node:
                    self.skipTest("node binary unavailable")
                static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")

                driver = r"""
const fs = require('fs');
const path = require('path');
const [baseUrl, staticDir, authJson] = process.argv.slice(1);
const auth = JSON.parse(authJson);
const commonSrc = fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8');
const dashSrc = fs.readFileSync(path.join(staticDir, 'dashboard.js'), 'utf8');
const boxAlarmsSrc = fs.readFileSync(path.join(staticDir, 'box_alarms.js'), 'utf8');
const boxTimersSrc = fs.readFileSync(path.join(staticDir, 'box_timers.js'), 'utf8');
const boxSrc = fs.readFileSync(path.join(staticDir, 'box_controls.js'), 'utf8');
const dirtySrc = fs.readFileSync(path.join(staticDir, 'settings_dirty.js'), 'utf8');
const settingsCtrlSrc = fs.readFileSync(path.join(staticDir, 'settings_ctrl.js'), 'utf8');
const appSrc = fs.readFileSync(path.join(staticDir, 'app.js'), 'utf8');
function assert(c, m) { if (!c) throw new Error('ASSERT_FAIL: ' + m); }
const realFetch = globalThis.fetch;
globalThis.fetch = async (u, opts = {}) => {
  const full = String(u).startsWith('http') ? u : baseUrl + u;
  const h = { ...(opts.headers || {}), Cookie: 'bao_sid=' + auth.token };
  return realFetch(full, { ...opts, headers: h });
};
class MockEl {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._listeners = {}; this._text = '';
    this.value = ''; this.disabled = false; this.open = true; this.hidden = false; this.style = {}; this.focused = false;
    const cls = new Set(); this._cls = cls;
    this.classList = { add: (...xs) => xs.forEach((x) => x && cls.add(x)), remove: (...xs) => xs.forEach((x) => cls.delete(x)), contains: (x) => cls.has(x) };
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
  addEventListener(t, fn) { (this._listeners[t] ||= []).push(fn); }
  focus() { this.focused = true; if (globalThis.document) globalThis.document.activeElement = this; }
  blur() { if (globalThis.document && globalThis.document.activeElement === this) globalThis.document.activeElement = null; }
  select() {}
  scrollIntoView() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._listeners[t] || [])) await fn(ev); }
}
function findById(root, id) {
  if (!root || typeof root !== 'object') return null;
  if (root.id === id) return root;
  for (const ch of (root.children || [])) {
    const hit = findById(ch, id);
    if (hit) return hit;
  }
  return null;
}
function walkNodes(root, out = []) {
  if (!root || typeof root !== 'object') return out;
  out.push(root);
  for (const ch of (root.children || [])) walkNodes(ch, out);
  return out;
}
function mkDoc(nodes) {
  globalThis.document = {
    createElement: (t) => new MockEl(t),
    createElementNS: (_ns, t) => new MockEl(t),
    createTextNode: (t) => { const n = new MockEl('#text'); n.textContent = t; return n; },
    getElementById: (id) => {
      if (nodes[id]) return nodes[id];
      for (const root of Object.values(nodes)) {
        const hit = findById(root, id);
        if (hit) return hit;
      }
      return null;
    },
    querySelector: (s) => (s.includes('csrf-token') ? { getAttribute: () => auth.csrf } : null),
    querySelectorAll: () => [],
  };
  globalThis.Option = function(t, v) { return { text: t, value: v }; };
}

function makeDashNodes() {
  return {
    'device-grid': new MockEl('div', 'device-grid'),
    'dashboard-status': new MockEl('div', 'dashboard-status'),
    'onboarding-details': new MockEl('details', 'onboarding-details'),
    'onboarding-summary': new MockEl('summary', 'onboarding-summary'),
    'toggle-onboarding-pair-btn': new MockEl('button', 'toggle-onboarding-pair-btn'),
    'pair-form': new MockEl('form', 'pair-form'),
    'pair-status': new MockEl('div', 'pair-status'),
    'pair_code': new MockEl('input', 'pair_code'),
    'onboarding-device-select': new MockEl('select', 'onboarding-device-select'),
    'onboarding-speak-text': new MockEl('input', 'onboarding-speak-text'),
    'onboarding-test-speak-btn': new MockEl('button', 'onboarding-test-speak-btn'),
    'onboarding-speak-status': new MockEl('div', 'onboarding-speak-status'),
    'onboarding-settings-link': new MockEl('a', 'onboarding-settings-link'),
  };
}

async function runDash(nodes) {
  mkDoc(nodes);
  new Function(commonSrc)();
  new Function(dashSrc)();
  globalThis.initDashboardPage({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
    formatMqttError: globalThis.BaoPortalCommon.formatMqttError,
  });
  await new Promise((r) => setTimeout(r, 40));
}

async function runBoxControls(devid) {
  const bn = {
    'device-select': new MockEl('select', 'device-select'),
    'box-controls-status': new MockEl('div', 'box-controls-status'),
    'box-alarms-panel': new MockEl('div', 'box-alarms-panel'),
    'box-timers-panel': new MockEl('div', 'box-timers-panel'),
    'mqtt-remote-panel': new MockEl('div', 'mqtt-remote-panel'),
    'mqtt-offline-notice': new MockEl('div', 'mqtt-offline-notice'),
    'mqtt-refresh-btn': new MockEl('button', 'mqtt-refresh-btn'),
    'mqtt-online-badge': new MockEl('span', 'mqtt-online-badge'),
    'mqtt-status-meta': new MockEl('div', 'mqtt-status-meta'),
    'mqtt-remote-status': new MockEl('div', 'mqtt-remote-status'),
    'dnd-sync-hint': new MockEl('p', 'dnd-sync-hint'),
  };
  bn['mqtt-refresh-btn'].textContent = '重新檢查連線';
  bn['device-select'].value = devid;
  mkDoc(bn);
  new Function(commonSrc)();
  new Function(boxAlarmsSrc)();
  new Function(boxTimersSrc)();
  new Function(boxSrc)();
  const ctrl = globalThis.initBoxControls({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
    formatMqttError: globalThis.BaoPortalCommon.formatMqttError,
  });
  await ctrl.loadForDevice(devid);
  const pauseBtn = bn['mqtt-remote-panel'].children[0].children.find((b) => b.getAttribute('data-mqtt-cmd') === 'pause');
  assert(Boolean(pauseBtn), 'pause button built in box_controls');
  await pauseBtn.trigger('click');
  return { statusEl: bn['mqtt-remote-status'], panel: bn['box-alarms-panel'], docStatus: bn['box-controls-status'], bn, ctrl };
}

async function main() {
  const mode = process.argv[4];
  if (mode === 'empty') {
    const n = makeDashNodes();
    await runDash(n);
    assert(n['onboarding-details'].open === true, 'empty account keeps onboarding open');
  } else if (mode === 'returning') {
    const n = makeDashNodes();
    await runDash(n);
    assert(n['onboarding-details'].open === false, 'returning user defaults onboarding collapsed');
    assert(n['toggle-onboarding-pair-btn'].textContent.includes('配對另一台音箱'), 'toggle button shows add-speaker copy');
    await n['toggle-onboarding-pair-btn'].trigger('click');
    assert(n['onboarding-details'].open === true && n['pair_code'].focused === false, 'toggle button opens onboarding without passive mobile keyboard focus');
  } else if (mode === 'mqtt_errors') {
    const res = await runBoxControls(process.argv[5]);
    const st = res.statusEl;
    const txt = st.textContent;
    assert(st.classList.contains('err'), 'mqtt error banner sets err class');
    assert(!txt.includes('speaker MQTT session') && !txt.includes('not subscribed') && !txt.includes('push topic'), 'zero English push topic leak: ' + txt);
    assert(txt.includes('尚未完成遠端推播訂閱'), 'shows plain Chinese unsubscribed guidance: ' + txt);
  } else if (mode === 'alarm_picker') {
    const res = await runBoxControls(process.argv[5]);
    const allNodes = walkNodes(res.panel);
    assert(!allNodes.some((n) => n.tagName === 'INPUT' && n.type === 'time'), 'must not use flaky native input[type=time]');
    assert(!document.getElementById('alarm-edit-cancel-btn'), 'separate cancel-edit button must be removed');
    assert(!document.getElementById('alarm-yt-title'), 'separate title input must be removed');
    const sheetTable = allNodes.find((n) => n.tagName === 'TABLE' && n.classList.contains('alarm-sheet'));
    assert(Boolean(sheetTable), 'Excel-style alarm-sheet table rendered');
    const hourSel = document.getElementById('alarm-hour');
    const minSel = document.getElementById('alarm-min');
    const repSel = document.getElementById('alarm-repeat');
    const alarmForm = document.getElementById('alarm-create-form');
    const rtypeSel = document.getElementById('alarm-ringtone-type');
    const ytUrl = document.getElementById('alarm-yt-url');
    assert(!document.getElementById('alarm-label'), 'label column input must be removed');
    assert(!allNodes.some((n) => n.tagName === 'TH' && n.textContent.includes('備註')), 'label column header must be removed');
    assert(hourSel && hourSel.children.length === 24 && hourSel.value === '07', 'add-row hour select defaults to 07');
    assert(minSel && minSel.children.length === 60 && minSel.value === '30', 'add-row minute select defaults to 30');
    assert(rtypeSel && ytUrl && ytUrl.disabled === true, 'add-row YT URL cell disabled by default');

    // Add 00:00 and 23:59 default alarms via single add-row
    hourSel.value = '00';
    minSel.value = '00';
    await alarmForm.trigger('submit');
    assert(!res.docStatus.classList.contains('err'), '00:00 alarm submit succeeded: ' + res.docStatus.textContent);

    hourSel.value = '23';
    minSel.value = '59';
    await alarmForm.trigger('submit');
    assert(!res.docStatus.classList.contains('err'), '23:59 alarm submit succeeded');

    // Add 06:00 YT alarm via single add-row
    rtypeSel.value = 'youtube';
    await rtypeSel.trigger('change');
    assert(ytUrl.disabled === false && ytUrl.focused === false, 'add-row YT input unlocks on switch without keyboard hijack');
    hourSel.value = '06';
    minSel.value = '00';
    ytUrl.value = 'https://youtu.be/dQw4w9WgXcQ';
    await alarmForm.trigger('submit');
    assert(!res.docStatus.classList.contains('err'), 'YT alarm submit succeeded');

    const tbody = document.getElementById('box-alarms-tbody');
    const rows = tbody.children.filter((n) => n.tagName === 'TR' && n.classList.contains('alarm-row'));
    assert(rows.length === 3, 'three alarm rows rendered in tbody: ' + rows.length);
    assert(!walkNodes(tbody).some((n) => n.tagName === 'BUTTON' && n.textContent === '編輯'), 'zero separate edit buttons in table');

    // Excel inline editing on Row 0 (00:00): default -> youtube, focus URL cell without premature 400, Enter saves
    const r0Nodes = walkNodes(rows[0]);
    const r0Rtype = r0Nodes.find((n) => n.tagName === 'SELECT' && n.classList.contains('alarm-cell-rtype'));
    const r0Yt = r0Nodes.find((n) => n.tagName === 'INPUT' && n.classList.contains('alarm-cell-yt'));
    const r0St = r0Nodes.find((n) => n.tagName === 'SPAN' && n.classList.contains('alarm-cell-status'));
    assert(r0Yt.disabled === true, 'row 0 YT URL disabled while default');
    r0Rtype.value = 'youtube';
    await r0Rtype.trigger('change');
    assert(r0Yt.disabled === false && r0Yt.focused === false, 'row 0 YT URL unlocks inline without keyboard hijack');
    assert(!res.docStatus.classList.contains('err'), 'switching dropdown alone must not trigger 400 error');
    assert(r0St.textContent.includes('待貼連結'), 'row 0 displays pending cue before URL entry: ' + r0St.textContent);
    r0Yt.value = 'https://www.youtube.com/shorts/9bZkp7q19f0';
    await r0Yt.trigger('keydown', { key: 'Enter', preventDefault() {} });
    assert(!res.docStatus.classList.contains('err') && r0St.classList.contains('is-saved') && r0St.hidden === true && !r0St.textContent.includes('已存'), 'row 0 Enter saved inline YT ringtone without permanent 已存 label');
    assert(r0Yt.value === 'https://www.youtube.com/watch?v=9bZkp7q19f0', 'row 0 URL canonicalized: ' + r0Yt.value);

    // Excel inline editing on Row 1 (06:00): edit repeat + revert YT -> default directly in place
    const r1Nodes = walkNodes(rows[1]);
    assert(!r1Nodes.some((n) => n.classList && n.classList.contains('alarm-cell-label')), 'saved row omits removed label input');
    const r1Rep = r1Nodes.find((n) => n.tagName === 'SELECT' && n.classList.contains('alarm-cell-rep'));
    const r1Rtype = r1Nodes.find((n) => n.tagName === 'SELECT' && n.classList.contains('alarm-cell-rtype'));
    const r1Yt = r1Nodes.find((n) => n.tagName === 'INPUT' && n.classList.contains('alarm-cell-yt'));
    r1Rep.value = 'daily';
    await r1Rep.trigger('change');
    r1Rtype.value = 'default';
    await r1Rtype.trigger('change');
    assert(r1Yt.disabled === true && r1Yt.value === '', 'switching back to default disables and clears YT URL cell');

    // Excel inline editing on Row 2 (23:59): toggle enabled checkbox + edit HH:MM inline -> 22:45
    const r2Nodes = walkNodes(rows[2]);
    const r2En = r2Nodes.find((n) => n.tagName === 'INPUT' && n.classList.contains('alarm-cell-check'));
    const r2Hr = r2Nodes.find((n) => n.tagName === 'SELECT' && n.classList.contains('alarm-cell-hour'));
    const r2Mn = r2Nodes.find((n) => n.tagName === 'SELECT' && n.classList.contains('alarm-cell-min'));
    r2En.checked = false;
    await r2En.trigger('change');
    r2Hr.value = '22';
    r2Mn.value = '45';
    await r2Mn.trigger('change');
    assert(!res.docStatus.classList.contains('err'), 'row 2 inline enabled & time edits succeeded');
  } else if (mode === 'mqtt_refresh_offline' || mode === 'mqtt_refresh_unsub' || mode === 'mqtt_refresh_ready') {
    const res = await runBoxControls(process.argv[5]);
    const refreshBtn = res.bn['mqtt-refresh-btn'];
    let busySeen = false;
    const origSetAttr = refreshBtn.setAttribute.bind(refreshBtn);
    refreshBtn.setAttribute = (k, v) => { if (k === 'aria-busy' && v === 'true') busySeen = true; return origSetAttr(k, v); };
    await refreshBtn.trigger('click');
    assert(busySeen, 'mqtt refresh button shows busy state');
    assert(refreshBtn.textContent === '重新檢查連線' && !refreshBtn.disabled, 'mqtt refresh button restored');
    assert(!res.statusEl.classList.contains('hidden'), 'mqtt-remote-status visible after refresh click');
    if (mode === 'mqtt_refresh_offline') {
      assert(res.statusEl.classList.contains('err') && res.statusEl.textContent.includes('離線'), 'offline refresh shows explicit offline banner: ' + res.statusEl.textContent);
      assert(res.bn['mqtt-online-badge'].textContent === '離線', 'badge shows offline');
    } else if (mode === 'mqtt_refresh_unsub') {
      assert(res.statusEl.classList.contains('err') && res.statusEl.textContent.includes('尚未完成推播訂閱'), 'unsubscribed refresh shows explicit banner: ' + res.statusEl.textContent);
      assert(res.bn['mqtt-online-badge'].textContent === '線上 · 推播未訂閱', 'badge shows unsubscribed');
    } else {
      assert(!res.statusEl.classList.contains('err') && res.statusEl.textContent.includes('遠端連線正常'), 'ready refresh shows green confirmation: ' + res.statusEl.textContent);
      assert(!res.bn['mqtt-remote-panel'].hidden && res.bn['mqtt-offline-notice'].hidden, 'ready refresh reveals remote panel');
    }
  } else if (mode === 'settings_preview') {
    const sn = {
      'device-select': new MockEl('select', 'device-select'),
      'tts_provider': new MockEl('select', 'tts_provider'),
      'tts_slot_id': new MockEl('select', 'tts_slot_id'),
      'tts_voice_select': new MockEl('select', 'tts_voice_select'),
      'tts_voice_custom': new MockEl('input', 'tts_voice_custom'),
      'tts_preview_text': new MockEl('input', 'tts_preview_text'),
      'tts-preview-btn': new MockEl('button', 'tts-preview-btn'),
      'tts-preview-status': new MockEl('div', 'tts-preview-status'),
      'tts-preview-audio': new MockEl('audio', 'tts-preview-audio'),
      'tts_speed': new MockEl('input', 'tts_speed'),
    };
    sn['device-select'].value = process.argv[5];
    sn['tts_provider'].value = 'sherpa_local';
    sn['tts_slot_id'].value = 'none';
    sn['tts_voice_select'].value = 'Kore';
    sn['tts_voice_select'].options = [{ value: 'Kore' }];
    sn['tts_speed'].value = '1.0';
    sn['tts_preview_text'].value = '你好試聽測試';
    sn['tts-preview-btn'].textContent = '🔊 試聽聲音';
    sn['tts-preview-audio'].play = () => Promise.resolve();
    mkDoc(sn);
    globalThis.URL.createObjectURL = () => 'blob:test-audio';
    globalThis.URL.revokeObjectURL = () => {};
    new Function(commonSrc)();
    new Function(settingsCtrlSrc)();
    globalThis.initSettingsPage();
    await sn['tts-preview-btn'].trigger('click');
    assert(!sn['tts-preview-status'].textContent.includes('ReferenceError') && !sn['tts-preview-status'].textContent.includes('not defined'), 'no ReferenceError in preview: ' + sn['tts-preview-status'].textContent);
    assert(sn['tts-preview-status'].textContent.includes('試聽就緒：Kore'), 'preview completed with CSRF token cleanly: ' + sn['tts-preview-status'].textContent);
    assert(sn['tts-preview-audio'].src === 'blob:test-audio', 'audio src populated from preview WAV response');
  } else if (mode === 'settings_dirty') {
    const zaiClock = new MockEl('input', 'zai_clock'); zaiClock.type = 'checkbox'; zaiClock.checked = true; zaiClock.setAttribute('data-zai-key', 'clock');
    const sn = {
      'device-select': new MockEl('select', 'device-select'),
      'settings-form': new MockEl('form', 'settings-form'),
      'settings-status': new MockEl('div', 'settings-status'),
      'settings-dirty-hint': new MockEl('span', 'settings-dirty-hint'),
      'box-settings-actions': new MockEl('div', 'box-settings-actions'),
      'box-settings-save-btn': new MockEl('button', 'box-settings-save-btn'),
      'box-settings-cancel-btn': new MockEl('button', 'box-settings-cancel-btn'),
      'tab-btn-zero-ai': new MockEl('button', 'tab-btn-zero-ai'),
      'nickname': new MockEl('input', 'nickname'),
      'llm_slot_id': new MockEl('select', 'llm_slot_id'),
      'llm_provider': new MockEl('select', 'llm_provider'),
      'llm_model': new MockEl('input', 'llm_model'),
      'default_county': new MockEl('select', 'default_county'),
      'system_prompt': new MockEl('textarea', 'system_prompt'),
      'max_history_turns': new MockEl('input', 'max_history_turns'),
      'locale': new MockEl('select', 'locale'),
      'clock_24h': new MockEl('input', 'clock_24h'),
      'save_history': new MockEl('input', 'save_history'),
      'tts_provider': new MockEl('select', 'tts_provider'),
      'tts_slot_id': new MockEl('select', 'tts_slot_id'),
      'tts_voice_select': new MockEl('select', 'tts_voice_select'),
      'tts_voice_custom': new MockEl('input', 'tts_voice_custom'),
      'tts_speed': new MockEl('input', 'tts_speed'),
      'dnd_enabled': new MockEl('input', 'dnd_enabled'),
      'dnd_start_hhmm': new MockEl('input', 'dnd_start_hhmm'),
      'dnd_end_hhmm': new MockEl('input', 'dnd_end_hhmm'),
    };
    sn['device-select'].value = process.argv[5];
    sn['tts_voice_select'].options = [{ value: 'Kore' }, { value: 'Aoede' }, { value: '__custom__' }];
    sn['tab-btn-zero-ai'].setAttribute('aria-selected', 'true');
    sn['box-settings-save-btn'].textContent = '💾 儲存此音箱設定';
    sn['settings-form'].appendChild(sn['box-settings-save-btn']);
    sn['box-settings-actions'].appendChild(sn['box-settings-save-btn']);
    sn['box-settings-actions'].appendChild(sn['box-settings-cancel-btn']);
    sn['box-settings-actions'].contains = (t) => t === sn['box-settings-save-btn'] || t === sn['box-settings-cancel-btn'];
    mkDoc(sn);
    document.querySelector = (s) => {
      if (s.includes('csrf-token')) return { getAttribute: () => auth.csrf };
      if (s === '[data-zai-key="clock"]') return zaiClock;
      if (s.includes('tab-btn')) return sn['tab-btn-zero-ai'];
      return null;
    };
    document.querySelectorAll = (s) => (s === '[data-zai-key]' ? [zaiClock] : []);
    new Function(commonSrc)();
    new Function(dirtySrc)();
    let settingsLoaded = false;
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (u, o) => {
      const r = await origFetch(u, o);
      if (String(u).endsWith('/settings') && (!o || !o.method || o.method === 'GET')) settingsLoaded = true;
      return r;
    };
    const cleanCtrl = settingsCtrlSrc.replace(/import\([^)]+\)/g, 'Promise.resolve()');
    new Function(cleanCtrl)();
    globalThis.initSettingsPage();
    for (let i = 0; i < 100 && !settingsLoaded; i += 1) {
      await new Promise((r) => setTimeout(r, 15));
    }
    await new Promise((r) => setTimeout(r, 20));
    assert(settingsLoaded, 'GET /settings completed before assertions: ' + sn['settings-status'].textContent);

    // Initially clean -> action bar & Save/Cancel hidden
    assert(sn['box-settings-actions'].classList.contains('hidden') && sn['box-settings-actions'].hidden === true, 'initial actions bar hidden when clean');
    assert(!sn['settings-form'].classList.contains('is-dirty'), 'form starts clean');

    // Editing nickname -> both Save & Cancel appear cleanly
    sn['nickname'].value = '書房小豹';
    await sn['nickname'].trigger('input');
    assert(!sn['box-settings-actions'].classList.contains('hidden') && sn['box-settings-actions'].hidden === false, 'dirty edit shows Save + Cancel bar');
    assert(sn['settings-form'].classList.contains('is-dirty'), 'form gains is-dirty class');

    // Editing back to baseline -> bar hides automatically
    sn['nickname'].value = '';
    await sn['nickname'].trigger('input');
    assert(sn['box-settings-actions'].classList.contains('hidden') && sn['box-settings-actions'].hidden === true, 'reverting change hides Save + Cancel bar');

    // Multiple edits + Cancel focused -> restores baseline values, clears banner, moves focus, hides bar
    sn['nickname'].value = '臥室音箱';
    await sn['nickname'].trigger('input');
    sn['tts_voice_select'].value = '__custom__';
    sn['tts_voice_custom'].value = 'MyCustomVoice';
    await sn['tts_voice_select'].trigger('change');
    zaiClock.checked = false;
    await zaiClock.trigger('change');
    assert(!sn['box-settings-actions'].hidden, 'dirty before cancel');
    document.activeElement = sn['box-settings-cancel-btn'];
    await sn['box-settings-cancel-btn'].trigger('click');
    assert(sn['nickname'].value === '' && sn['tts_voice_select'].value === 'Kore' && sn['tts_voice_custom'].value === '' && zaiClock.checked === true, 'cancel restores all baseline values cleanly');
    assert(document.activeElement !== sn['box-settings-cancel-btn'] && sn['tab-btn-zero-ai'].focused === true, 'focus moves out of hidden cancel button');
    assert(sn['box-settings-actions'].hidden === true && !sn['settings-form'].classList.contains('is-dirty'), 'bar hidden cleanly after cancel');

    // Edit and Save -> PATCH persists & bar hides after save
    sn['nickname'].value = '客廳新名稱';
    await sn['nickname'].trigger('input');
    assert(!sn['box-settings-actions'].hidden, 'dirty before save');
    await sn['settings-form'].trigger('submit');
    assert(sn['settings-status'].textContent.includes('設定已儲存'), 'save status shown: ' + sn['settings-status'].textContent);
    assert(sn['box-settings-actions'].hidden === true && !sn['settings-form'].classList.contains('is-dirty'), 'save resets baseline and hides Save + Cancel bar');
  } else if (mode === 'instant_volume' || mode === 'instant_volume_err') {
    const res = await runBoxControls(process.argv[5]);
    const allBtns = walkNodes(res.bn['mqtt-remote-panel']).filter((n) => n.tagName === 'BUTTON');
    assert(!allBtns.some((b) => b.textContent.includes('設定音量')), 'no redundant 設定音量 button');
    assert(allBtns.filter((b) => b.id === 'mqtt-mic-toggle-btn').length === 1, 'single merged mic toggle button');
    const slider = document.getElementById('mqtt-vol-slider');
    const volLbl = document.getElementById('mqtt-vol-lbl');
    const downBtn = document.getElementById('mqtt-vol-down-btn');
    const upBtn = document.getElementById('mqtt-vol-up-btn');
    const micBtn = document.getElementById('mqtt-mic-toggle-btn');
    assert(slider && downBtn && upBtn && micBtn && volLbl, 'volume arrows, slider, readout & mic toggle exist');
    if (mode === 'instant_volume') {
      assert(slider.value === '5' && volLbl.textContent === '--', 'initial unknown volume renders -- with default slider 5: ' + volLbl.textContent);
      slider.value = '8';
      await slider.trigger('input');
      assert(volLbl.textContent === '8/10', 'input updates readout immediately');
      await slider.trigger('change');
      assert(slider.value === '8' && volLbl.textContent === '8/10', 'change commits 8/10 without extra button');
      await upBtn.trigger('click');
      assert(slider.value === '9' && volLbl.textContent === '9/10', 'right arrow moves slider +1 immediately');
      await downBtn.trigger('click');
      assert(slider.value === '8' && volLbl.textContent === '8/10', 'left arrow moves slider -1 immediately');
      assert(micBtn.getAttribute('aria-pressed') === 'false', 'mic starts unmuted');
      await micBtn.trigger('click');
      assert(micBtn.getAttribute('aria-pressed') === 'true' && micBtn.classList.contains('btn-danger'), 'mic switches to muted state');
      await res.ctrl.loadForDevice(process.argv[5]);
      assert(document.getElementById('mqtt-vol-slider').value === '8', 'persisted volume synced on reload');
      assert(document.getElementById('mqtt-mic-toggle-btn').getAttribute('aria-pressed') === 'true', 'persisted mic state synced on reload');
      await micBtn.trigger('click');
      assert(micBtn.getAttribute('aria-pressed') === 'false', 'single button toggles back to unmuted');
    } else {
      const startVol = slider.value;
      const startMuted = micBtn.getAttribute('aria-pressed');
      slider.value = startVol === '9' ? '3' : '9';
      await slider.trigger('change');
      assert(slider.value === startVol && res.statusEl.classList.contains('err'), 'error restores slider and shows error banner');
      await micBtn.trigger('click');
      assert(micBtn.getAttribute('aria-pressed') === startMuted && res.statusEl.classList.contains('err'), 'error restores mic toggle state');
    }

    // Unified single control panel invariant in box_controls.js
    const deckAndRemoteBtns = walkNodes(res.bn['mqtt-remote-panel']).filter((n) => n.tagName === 'BUTTON');
    const prevCount = deckAndRemoteBtns.filter((b) => (b.getAttribute('aria-label') || '').includes('上一首') || (b.textContent || '').includes('上一首')).length;
    const nextCount = deckAndRemoteBtns.filter((b) => (b.getAttribute('aria-label') || '').includes('下一首') || (b.textContent || '').includes('下一首')).length;
    const playPauseCount = deckAndRemoteBtns.filter((b) => b.id === 'mqtt-play-toggle-btn' || (b.textContent || '').includes('暫停') || (b.textContent || '').includes('繼續')).length;
    assert(prevCount === 1, 'exactly one 上一首 button across remote panel, got ' + prevCount);
    assert(nextCount === 1, 'exactly one 下一首 button across remote panel, got ' + nextCount);
    assert(playPauseCount === 1, 'exactly one unified play/pause toggle across remote panel, got ' + playPauseCount);
  }
  console.log('ONBOARDING_MQTT_E2E_OK:' + mode);
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
                auth_arg = json.dumps({"token": tok, "csrf": ctx.csrf_token})

                # 1) Empty user -> expanded
                r1 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "empty"], capture_output=True, text=True, check=False)
                self.assertEqual(r1.returncode, 0, r1.stderr + r1.stdout)

                # 2) Bind device -> collapsed on initial load, toggle expands & focuses pair_code
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                r2 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "returning"], capture_output=True, text=True, check=False)
                self.assertEqual(r2.returncode, 0, r2.stderr + r2.stdout)

                # 3) box_controls.js sanitizes real HTTP 409 "speaker MQTT session has not subscribed to push topic"
                class _UnsubscribedBroker:
                    def is_listening(self):
                        return True

                    def is_device_online(self, did):
                        return did == devid

                    def is_device_subscribed(self, did):
                        return False

                    def publish_push_protocol(self, did, *, domain="", intent="", data=None):
                        raise MqttBrokerError(
                            "MQTT_DEVICE_OFFLINE",
                            "speaker MQTT session has not subscribed to push topic",
                            http_status=409,
                        )

                rt.set_mqtt_broker(_UnsubscribedBroker())
                r3 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "mqtt_errors", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r3.returncode, 0, r3.stderr + r3.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:mqtt_errors", r3.stdout)

                # 4) Excel-style inline alarm sheet creates and edits rows directly into SQLite
                r4 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "alarm_picker", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r4.returncode, 0, r4.stderr + r4.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:alarm_picker", r4.stdout)
                saved_alarms = rt.box_controls.list_alarms(user_id=owner.user_id, devid=devid)
                self.assertEqual([a["time_hhmm"] for a in saved_alarms], ["00:00", "06:00", "22:45"])
                self.assertEqual(saved_alarms[0]["ringtone_type"], "youtube")
                self.assertEqual(saved_alarms[0]["ringtone_video_id"], "9bZkp7q19f0")
                self.assertEqual(saved_alarms[1]["label"], "")
                self.assertEqual(saved_alarms[1]["repeat_mask"], "daily")
                self.assertEqual(saved_alarms[1]["ringtone_type"], "default")
                self.assertEqual(saved_alarms[1]["ringtone_video_id"], "")
                self.assertFalse(saved_alarms[2]["enabled"])

                # 5) #mqtt-refresh-btn shows busy feedback & visible status banner on offline, unsubscribed, AND ready states
                r5a = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "mqtt_refresh_offline", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r5a.returncode, 0, r5a.stderr + r5a.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:mqtt_refresh_offline", r5a.stdout)

                rt.mqtt_store.provision_device(devid)
                r5b = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "mqtt_refresh_unsub", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r5b.returncode, 0, r5b.stderr + r5b.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:mqtt_refresh_unsub", r5b.stdout)

                class _ReadyBroker:
                    def __init__(self):
                        self.pushes = []
                    def is_listening(self): return True
                    def is_device_online(self, did): return did == devid
                    def is_device_subscribed(self, did): return did == devid
                    def publish_push_protocol(self, did, *, domain="", intent="", data=None):
                        self.pushes.append((did, domain, intent, data))
                        return {"message_id": f"mid-ready-{len(self.pushes)}"}

                ready_broker = _ReadyBroker()
                rt.set_mqtt_broker(ready_broker)
                r6 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "mqtt_refresh_ready", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r6.returncode, 0, r6.stderr + r6.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:mqtt_refresh_ready", r6.stdout)

                # Instant volume slider + arrows (no 設定音量 button) + single mic mute/unmute toggle + state sync
                ready_broker.pushes.clear()
                r6v = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "instant_volume", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r6v.returncode, 0, r6v.stderr + r6v.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:instant_volume", r6v.stdout)
                actions_sent = [(p[2], p[3].get("action"), (p[3].get("value") or {}).get("volume") or (p[3].get("value") or {}).get("volumn_delta")) for p in ready_broker.pushes]
                self.assertEqual(
                    actions_sent,
                    [
                        ("pushAction", "0", None),  # pause from runBoxControls
                        ("pushAction", "2", "8"),   # slider change -> vol_set=8
                        ("pushAction", "14", "1"),  # right arrow +1 -> vol_up delta=1
                        ("pushAction", "15", "1"),  # left arrow -1 -> vol_down delta=1
                        ("pushAction", "7", None),  # mic mute
                        ("pushAction", "6", None),  # mic unmute
                    ],
                )
                rt.set_mqtt_broker(_UnsubscribedBroker())
                r6e = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "instant_volume_err", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r6e.returncode, 0, r6e.stderr + r6e.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:instant_volume_err", r6e.stdout)
                rt.set_mqtt_broker(ready_broker)

                # 6) /portal/settings voice preview button calls getCsrfToken() without ReferenceError & plays audio
                class _StubTtsProv:
                    sample_rate = 16000
                    def synthesize_pcm(self, text, *, voice="Kore", speed=1.0):
                        return TtsResult(ok=True, pcm_s16le_16k=b"\x01\x00" * 160, source_format="pcm16k", latency_ms=1.0, engine="stub")

                rt._fallback_host_tts = _StubTtsProv()
                r7 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "settings_preview", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r7.returncode, 0, r7.stderr + r7.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:settings_preview", r7.stdout)

                # 7) Dirty-state Save/Cancel bar on /portal/settings
                r8 = subprocess.run([node, "-e", driver, base_url, static_dir, auth_arg, "settings_dirty", devid], capture_output=True, text=True, check=False)
                self.assertEqual(r8.returncode, 0, r8.stderr + r8.stdout)
                self.assertIn("ONBOARDING_MQTT_E2E_OK:settings_dirty", r8.stdout)
                saved_pol = rt.settings.get_settings_for_user(user_id=owner.user_id, devid=devid)
                self.assertEqual(saved_pol.nickname, "客廳新名稱")
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
