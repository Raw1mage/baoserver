"""Regression tests for PORTAL-onboarding-pair-merge (unified onboarding/pair + MQTT error localization)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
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
                self.assertLess(
                    html.index('id="pair-form"'),
                    html.index("</details>"),
                )

                # 2) Cache-buster v=10 across HTML and app.js
                self.assertIn("style.css?v=10", html)
                self.assertIn("app.js?v=10", html)
                self.assertNotIn("?v=9", html)
                r_app = router.handle("GET", "/portal/static/app.js")
                self.assertEqual(r_app.status, 200)
                app_txt = r_app.body.decode("utf-8")
                self.assertNotIn("?v=9", app_txt)
                for mod in ("portal_common.js?v=10", "dashboard.js?v=10", "box_controls.js?v=10", "credentials.js?v=10"):
                    self.assertIn(mod, app_txt)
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
const boxSrc = fs.readFileSync(path.join(staticDir, 'box_controls.js'), 'utf8');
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
  focus() { this.focused = true; }
  scrollIntoView() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._listeners[t] || [])) await fn(ev); }
}
function mkDoc(nodes) {
  globalThis.document = {
    createElement: (t) => new MockEl(t),
    createTextNode: (t) => { const n = new MockEl('#text'); n.textContent = t; return n; },
    getElementById: (id) => nodes[id] || null,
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
  mkDoc(bn);
  new Function(commonSrc)();
  new Function(boxSrc)();
  const ctrl = globalThis.initBoxControls({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    formatMqttError: globalThis.BaoPortalCommon.formatMqttError,
  });
  await ctrl.loadForDevice(devid);
  const pauseBtn = bn['mqtt-remote-panel'].children[0].children.find((b) => b.getAttribute('data-mqtt-cmd') === 'pause');
  assert(Boolean(pauseBtn), 'pause button built in box_controls');
  await pauseBtn.trigger('click');
  return bn['mqtt-remote-status'];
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
    assert(n['onboarding-details'].open === true && n['pair_code'].focused === true, 'toggle button opens onboarding and focuses pair_code');
  } else if (mode === 'mqtt_errors') {
    const st = await runBoxControls(process.argv[5]);
    const txt = st.textContent;
    assert(st.classList.contains('err'), 'mqtt error banner sets err class');
    assert(!txt.includes('speaker MQTT session') && !txt.includes('not subscribed') && !txt.includes('push topic'), 'zero English push topic leak: ' + txt);
    assert(txt.includes('尚未完成遠端推播訂閱'), 'shows plain Chinese unsubscribed guidance: ' + txt);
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
                    def is_device_online(self, did):
                        return did == devid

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
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
