"""Milestone 2 tests: Separated <=3-field AI Vault UI, OAuth trigger, in-place edit, & Playwright QA."""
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

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

try:
    from playwright.sync_api import sync_playwright
    _HAS_PLAYWRIGHT = True
except ImportError:  # pragma: no cover
    sync_playwright = None
    _HAS_PLAYWRIGHT = False

from baoserver.core.config import BaoConfig
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.settings_page import render_settings_body_html
from baoserver.portal.web_app import PortalRouter


def _extract_panel_html(html_txt: str, panel_id: str, next_marker: str) -> str:
    start = html_txt.index(f'id="{panel_id}"')
    end = html_txt.index(next_marker, start)
    return html_txt[start:end]


class AiVaultM2StaticAndJsTests(unittest.TestCase):
    def test_ssr_pipeline_separation_input_counts_and_zero_inline_style_or_html_sinks(self) -> None:
        html_txt = render_settings_body_html(
            select_html='<select id="device-select"><option value="box1">Box 1</option></select>',
            esc_fn=lambda s: str(s),
            section="ai",
        )
        self.assertNotIn("style=", html_txt)
        self.assertNotIn("vault-extra-fields", html_txt)
        self.assertNotIn("vault-extra-anchor", html_txt)
        for compat_id in ("legacy-manual-api-details", "vault-advanced-details", "byok_curl_input"):
            self.assertIn(f'id="{compat_id}"', html_txt)
        for tab_id in (
            "vault-tab-vertex_oauth",
            "vault-tab-gemini_ai_studio",
            "vault-tab-openai",
            "vault-tab-advanced",
        ):
            self.assertIn(f'id="{tab_id}"', html_txt)

        p_vertex = _extract_panel_html(html_txt, "vault-panel-vertex_oauth", 'id="vault-panel-gemini_ai_studio"')
        p_gemini = _extract_panel_html(html_txt, "vault-panel-gemini_ai_studio", 'id="vault-panel-openai"')
        p_openai = _extract_panel_html(html_txt, "vault-panel-openai", 'id="vault-panel-advanced"')
        p_adv = _extract_panel_html(html_txt, "vault-panel-advanced", 'id="byok-list"')

        self.assertEqual(len(re.findall(r"<(?:input|select|textarea)\b", p_vertex)), 1)
        self.assertNotIn("vault_vertex_project", html_txt)
        self.assertNotIn("請先填寫 GCP Project ID", html_txt)
        self.assertIn("連結 Google 帳號", p_vertex)
        self.assertEqual(len(re.findall(r"<(?:input|select|textarea)\b", p_gemini)), 2)
        self.assertEqual(len(re.findall(r"<(?:input|select|textarea)\b", p_openai)), 3)
        self.assertIn('<details id="vault-advanced-details"', p_adv)
        self.assertNotIn('<details id="vault-advanced-details" open', p_adv)
        self.assertIn('value="cmsgw_relay"', p_adv)
        self.assertIn('value="gcp_vertex"', p_adv)
        self.assertIn('id="byok_curl_input"', p_adv)

        static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "portal", "static")
        for fname in ("credentials.js", "settings_ctrl.js", "credentials_project_picker.js"):
            src = open(os.path.join(static_dir, fname), encoding="utf-8").read()
            for banned in ("innerHTML", "outerHTML", "document.write", "insertAdjacentHTML", ".style.", "setAttribute(\"style\"", "setAttribute('style'"):
                self.assertNotIn(banned, src, f"{fname} contains forbidden pattern {banned!r}")
            self.assertNotIn("vault-extra-fields", src)

        node = shutil.which("node")
        if node:
            for fname in ("credentials.js", "settings_ctrl.js", "credentials_project_picker.js"):
                chk = subprocess.run([node, "--check", os.path.join(static_dir, fname)], capture_output=True, text=True, check=False)
                self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_oauth_start_banner_inplace_edit_preserves_secrets_and_curl_tab_routing(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")

        with tempfile.TemporaryDirectory() as td:
            sec_file = os.path.join(td, "google_secret.txt")
            with open(sec_file, "w", encoding="utf-8") as f:
                f.write("test-google-client-secret-value")
            os.chmod(sec_file, 0o600)

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.google_oauth.enabled = True
            cfg.portal.google_oauth.client_id = "cid-m2.apps.googleusercontent.com"
            cfg.portal.google_oauth.client_secret_file = sec_file
            cfg.portal.google_oauth.redirect_uri = "https://portal.example/api/portal/oauth/google/callback"

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)

            owner = rt.auth.create_user("owner_m2", "OwnerPass!123", role="owner")
            tok, ctx = rt.sessions.create_session(owner.user_id)

            pem = Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode("utf-8")
            relay_slot = rt.credentials.create_slot(
                user_id=owner.user_id,
                provider_kind="cmsgw_relay",
                label="Host cmsgw Slot",
                base_url="http://192.168.50.10:1080",
                default_model="gemini-3-flash-preview",
                account_mode="pinned",
                client_id="baoserver",
                auth_mode="ed25519",
                ed25519_private_key_pem=pem,
                pinned_account_id="acc-pinned-1",
                gcp_project="proj-old",
                gcp_location="us-central1",
            )
            oauth_slot = rt.credentials.create_oauth_slot(
                user_id=owner.user_id,
                gcp_project="proj-oauth-1",
                gcp_location="us-central1",
                label="My Vertex OAuth",
                refresh_token="1//refresh-secret-xyz",
                access_token="ya29.access-secret-xyz",
                access_token_expires_at=4102444800,
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
                google_email="user@example.com",
                google_sub="sub-12345",
            )

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def _dispatch(self, method: str) -> None:
                    ln = int(self.headers.get("Content-Length") or "0")
                    req_body = self.rfile.read(ln) if ln > 0 else b""
                    resp = router.handle(method, self.path, dict(self.headers.items()), req_body)
                    self.send_response(resp.status)
                    self.send_header("Content-Type", resp.content_type)
                    if resp.headers:
                        for k, v in resp.headers.items():
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(resp.body)))
                    self.end_headers()
                    if resp.body:
                        self.wfile.write(resp.body)

                def do_GET(self): self._dispatch("GET")
                def do_POST(self): self._dispatch("POST")
                def do_PATCH(self): self._dispatch("PATCH")
                def do_DELETE(self): self._dispatch("DELETE")

            srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            base_url = f"http://127.0.0.1:{srv.server_address[1]}"
            static_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "portal", "static")

            driver = r"""
const fs = require('fs');
const path = require('path');
const baseUrl = process.argv[1];
const staticDir = process.argv[2];
const auth = JSON.parse(process.argv[3]);
const commonSrc = fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8');
const credSrc = fs.readFileSync(path.join(staticDir, 'credentials.js'), 'utf8');

function assert(c, m) { if (!c) throw new Error('ASSERT_FAIL: ' + m); }
class MockEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.children = [];
    this._attrs = {};
    this._listeners = {};
    this._text = '';
    this.value = '';
    this.disabled = false;
    this.hidden = false;
    this.required = false;
    this.open = false;
    this.options = [];
    this._cls = new Set();
    this.classList = {
      add: (...xs) => xs.forEach((x) => x && this._cls.add(x)),
      remove: (...xs) => xs.forEach((x) => this._cls.delete(x)),
      contains: (x) => this._cls.has(x),
    };
  }
  get className() { return Array.from(this._cls).join(' '); }
  set className(v) { this._cls = new Set(String(v || '').split(/\s+/).filter(Boolean)); }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(' ') : this._text; }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(ch) { if (ch && typeof ch === 'object') this.children.push(ch); return ch; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._listeners[t] ||= []).push(fn); }
  focus() {}
  querySelectorAll(sel) {
    if (sel === '.portal-tab-btn') return this.children;
    const res = [];
    const walk = (n) => {
      if (sel.startsWith('.') && n._cls && n._cls.has(sel.slice(1))) res.push(n);
      for (const c of (n.children || [])) walk(c);
    };
    walk(this);
    return res;
  }
  async trigger(t, ev = { preventDefault() {} }) {
    for (const fn of (this._listeners[t] || [])) await fn(ev);
  }
}

const origFetch = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => {
  const hdrs = { ...(opts.headers || {}), Cookie: 'bao_sid=' + auth.token };
  return origFetch(baseUrl + u, { ...opts, headers: hdrs });
};

async function main() {
  const nodes = {
    'byok-list': new MockEl('div', 'byok-list'),
    'byok-status': new MockEl('div', 'byok-status'),
    'vault-tabs': new MockEl('div', 'vault-tabs'),
    'vault-panel-vertex_oauth': new MockEl('div', 'vault-panel-vertex_oauth'),
    'vault-panel-gemini_ai_studio': new MockEl('div', 'vault-panel-gemini_ai_studio'),
    'vault-panel-openai': new MockEl('div', 'vault-panel-openai'),
    'vault-panel-advanced': new MockEl('div', 'vault-panel-advanced'),
    'vault-form-vertex-oauth': new MockEl('form', 'vault-form-vertex-oauth'),
    'vault_vertex_label': new MockEl('input', 'vault_vertex_label'),
    'vault-oauth-connect-btn': new MockEl('button', 'vault-oauth-connect-btn'),
    'vault-oauth-hint': new MockEl('p', 'vault-oauth-hint'),
    'vault-form-gemini': new MockEl('form', 'vault-form-gemini'),
    'vault_gemini_key': new MockEl('input', 'vault_gemini_key'),
    'vault_gemini_label': new MockEl('input', 'vault_gemini_label'),
    'vault-form-openai': new MockEl('form', 'vault-form-openai'),
    'vault_openai_key': new MockEl('input', 'vault_openai_key'),
    'vault_openai_label': new MockEl('input', 'vault_openai_label'),
    'vault_openai_base_url': new MockEl('input', 'vault_openai_base_url'),
    'vault-advanced-details': new MockEl('details', 'vault-advanced-details'),
    'byok-form': new MockEl('form', 'byok-form'),
    'byok_provider': new MockEl('select', 'byok_provider'),
  };
  const tabDefs = ['vertex_oauth', 'gemini_ai_studio', 'openai', 'advanced'];
  tabDefs.forEach((k, idx) => {
    const b = new MockEl('button', 'vault-tab-' + k);
    b.className = 'portal-tab-btn';
    b.setAttribute('data-vault-tab', k);
    b.setAttribute('aria-controls', 'vault-panel-' + k);
    b.setAttribute('aria-selected', idx === 0 ? 'true' : 'false');
    nodes['vault-tabs'].appendChild(b);
  });

  let assignedUrl = '';
  let replacedUrl = '';
  globalThis.window = {
    location: {
      pathname: '/portal/settings',
      search: '?section=ai&oauth=error&error_code=OAUTH_ACCESS_DENIED',
      assign: (u) => { assignedUrl = u; },
    },
    history: { replaceState: (_s, _t, u) => { replacedUrl = u; } },
  };
  globalThis.document = {
    createElement: (t) => new MockEl(t),
    getElementById: (id) => nodes[id] || null,
    querySelector: (s) => (s.includes('csrf-token') ? { getAttribute: () => auth.csrf } : null),
    querySelectorAll: () => [],
  };
  globalThis.Option = function(t, v) { return { text: t, value: v }; };
  new Function(commonSrc)();
  new Function(credSrc)();

  const vc = globalThis.initCredentialsVault({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });

  // 1) ?oauth=error banner & URL clean
  assert(nodes['byok-status'].classList.contains('err') && nodes['byok-status'].textContent.includes('取消 Google'), 'oauth error banner shown');
  assert(replacedUrl === '/portal/settings?section=ai', 'oauth params stripped from URL');

  // 2) Tab switch & curl routing
  vc.applyParsedCurl({ providerId: 'openai_compat', baseUrl: 'https://proxy.local/v1', apiKey: 'sk-curl-1234', model: 'qwen-32b' });
  assert(nodes['vault-panel-openai'].hidden === false && nodes['vault-panel-vertex_oauth'].hidden === true, 'curl routes to openai tab');
  assert(nodes['vault_openai_key'].value === 'sk-curl-1234' && nodes['vault_openai_base_url'].value === 'https://proxy.local/v1', 'curl populates openai inputs');

  // 3) OAuth start POST & redirect
  nodes['vault_vertex_label'].value = 'OAuth Test';
  await nodes['vault-form-vertex-oauth'].trigger('submit');
  assert(assignedUrl.startsWith('https://accounts.google.com/o/oauth2/v2/auth?'), 'oauth start redirects to google');
  assert(assignedUrl.includes('access_type=offline') && assignedUrl.includes('prompt=consent'), 'oauth includes offline+consent');

  // 4) Load slots + verify in-place edit on cmsgw_relay & vertex_oauth
  const slots = await vc.loadSlots();
  assert(slots.length === 2, '2 slots loaded');
  const cards = nodes['byok-list'].children;
  assert(cards.length === 2, '2 cards rendered');

  const findForm = (card) => card.children.find((c) => c.tagName === 'FORM');
  const findById = (root, id) => {
    if (root.id === id) return root;
    for (const c of (root.children || [])) {
      const f = findById(c, id);
      if (f) return f;
    }
    return null;
  };
  const collectInputs = (root, out = []) => {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(root.tagName)) out.push(root);
    for (const c of (root.children || [])) collectInputs(c, out);
    return out;
  };

  // Relay card edit: blank secret preserves PEM
  const relayCard = cards.find((c) => c.textContent.includes('cmsgw_relay'));
  const relayEditBtn = relayCard.querySelectorAll('.cred-edit-btn')[0];
  await relayEditBtn.trigger('click');
  const relayForm = findForm(relayCard);
  assert(relayForm.hidden === false, 'relay edit form opens');
  const relayLabelInp = findById(relayForm, 'cred-edit-' + auth.relaySlotId + '-label');
  relayLabelInp.value = 'Host cmsgw Slot Updated';
  await relayForm.trigger('submit');

  // OAuth card edit: strictly 4 metadata fields, NO token fields
  const reloadCards = nodes['byok-list'].children;
  const oauthCard = reloadCards.find((c) => c.textContent.includes('vertex_oauth'));
  const oauthEditBtn = oauthCard.querySelectorAll('.cred-edit-btn')[0];
  await oauthEditBtn.trigger('click');
  const oauthEditForm = findForm(oauthCard);
  const oauthInputs = collectInputs(oauthEditForm);
  assert(oauthInputs.length === 4, 'vertex_oauth edit form has exactly 4 metadata fields (got ' + oauthInputs.length + ')');
  assert(!oauthInputs.some((i) => i.id.includes('token') || i.id.includes('secret')), 'vertex_oauth edit form exposes zero token fields');
  findById(oauthEditForm, 'cred-edit-' + auth.oauthSlotId + '-label').value = 'My Vertex OAuth Updated';
  await oauthEditForm.trigger('submit');

  console.log('M2_VAULT_JS_E2E_OK');
}

main().catch((e) => { console.error(e); process.exit(1); });
"""
            try:
                res = subprocess.run(
                    [
                        node,
                        "-e",
                        driver,
                        base_url,
                        static_dir,
                        json.dumps(
                            {
                                "token": tok,
                                "csrf": ctx.csrf_token,
                                "relaySlotId": relay_slot.slot_id,
                                "oauthSlotId": oauth_slot.slot_id,
                            }
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertIn("M2_VAULT_JS_E2E_OK", res.stdout)

                # Verify backend preserved encrypted secrets on both PATCHed slots
                dec_relay = rt.credentials.resolve_slot(user_id=owner.user_id, slot_id=relay_slot.slot_id)
                self.assertIsNotNone(dec_relay)
                self.assertEqual(dec_relay.label, "Host cmsgw Slot Updated")
                self.assertEqual(dec_relay.ed25519_private_key_pem.strip(), pem.strip())

                dec_oauth = rt.credentials.resolve_slot(user_id=owner.user_id, slot_id=oauth_slot.slot_id)
                self.assertIsNotNone(dec_oauth)
                self.assertEqual(dec_oauth.label, "My Vertex OAuth Updated")
                self.assertEqual(dec_oauth.refresh_token, "1//refresh-secret-xyz")
                self.assertEqual(dec_oauth.access_token, "ya29.access-secret-xyz")
            finally:
                srv.shutdown()
                srv.server_close()


class AiVaultM4SupersessionTests(unittest.TestCase):
    def test_tv21_no_active_requirement_demands_project_before_consent(self) -> None:
        plan_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "plans", "baoserver_ai-vault-oauth-ux")
        if not os.path.isdir(plan_dir):
            self.skipTest("plan package not present")
        pattern = "請先填寫 GCP Project ID"
        hits = []
        for fname in sorted(os.listdir(plan_dir)):
            if not fname.endswith((".md", ".json")) or fname == "test-vectors.json":
                continue
            with open(os.path.join(plan_dir, fname), encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    if pattern in line and "supersede" not in line.lower() and "~~" not in line:
                        hits.append(f"{fname}:{n}")
        self.assertEqual(hits, [])


@unittest.skipUnless(_HAS_PLAYWRIGHT, "playwright package unavailable")
class AiVaultM2PlaywrightTests(unittest.TestCase):
    def test_separated_tabs_zero_height_jump_touch_targets_and_overflow_both_viewports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            owner = rt.auth.create_user("owner_pw", "OwnerPass!123", role="owner")
            tok, _ctx = rt.sessions.create_session(owner.user_id)

            pem = Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode("utf-8")
            rt.credentials.create_slot(
                user_id=owner.user_id,
                provider_kind="cmsgw_relay",
                label="Host cmsgw Slot",
                base_url="http://192.168.50.10:1080",
                default_model="gemini-3-flash-preview",
                account_mode="pinned",
                client_id="baoserver",
                auth_mode="ed25519",
                ed25519_private_key_pem=pem,
                pinned_account_id="acc-1",
            )
            rt.credentials.create_oauth_slot(
                user_id=owner.user_id,
                gcp_project="proj-pw-1",
                gcp_location="us-central1",
                label="Vertex OAuth Slot",
                refresh_token="1//pw-refresh",
                access_token="ya29.pw-access",
                access_token_expires_at=4102444800,
                scopes=["https://www.googleapis.com/auth/cloud-platform"],
                google_email="pw@example.com",
                google_sub="sub-pw",
            )
            rt.credentials.create_oauth_slot(
                user_id=owner.user_id,
                gcp_project="",
                label="Vertex Pending",
                refresh_token="1//pw-pending",
                access_token="ya29.pw-pending",
                access_token_expires_at=4102444800,
                google_email="pend@example.com",
                google_sub="sub-pend",
            )

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    resp = router.handle("GET", self.path, dict(self.headers.items()), b"")
                    self.send_response(resp.status)
                    self.send_header("Content-Type", resp.content_type)
                    if resp.headers:
                        for k, v in resp.headers.items():
                            self.send_header(k, v)
                    self.send_header("Content-Length", str(len(resp.body)))
                    self.end_headers()
                    if resp.body:
                        self.wfile.write(resp.body)

            srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            base_url = f"http://127.0.0.1:{srv.server_address[1]}"

            console_errs, page_errs = [], []
            m4_metrics: dict = {}
            m4_dir = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "scratch", "ai-vault-m4")
            os.makedirs(m4_dir, mode=0o700, exist_ok=True)
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    for vw, vh, dpr in ((390, 844, 3), (1280, 800, 1)):
                        ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=dpr)
                        ctx.add_cookies([{"name": "bao_sid", "value": tok, "url": base_url}])
                        pg = ctx.new_page()
                        pg.on("console", lambda msg: console_errs.append(msg.text) if msg.type == "error" else None)
                        pg.on("pageerror", lambda err: page_errs.append(str(err)))

                        pg.goto(f"{base_url}/portal/settings?section=ai", wait_until="networkidle")
                        pg.evaluate("() => { document.getElementById('legacy-manual-api-details').open = true; }")
                        pg.wait_for_timeout(80)

                        expected_inputs = {"vertex_oauth": 1, "gemini_ai_studio": 2, "openai": 3, "advanced": 0}
                        heights = []
                        for tab_key, exp_count in expected_inputs.items():
                            pg.click(f"#vault-tab-{tab_key}")
                            pg.wait_for_timeout(40)
                            metrics = pg.evaluate(
                                """() => {
                                    const card = document.getElementById('byok-card');
                                    const panels = document.getElementById('vault-tab-panels');
                                    const isVis = (el) => {
                                      const cs = getComputedStyle(el);
                                      const r = el.getBoundingClientRect();
                                      return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                                    };
                                    const visibleInputs = [...panels.querySelectorAll('input, select, textarea')].filter(isVis);
                                    const targets = [...card.querySelectorAll('button, input, select, summary')].filter(isVis);
                                    const minH = targets.reduce((m, el) => Math.min(m, el.getBoundingClientRect().height), 999);
                                    const minW = targets.reduce((m, el) => Math.min(m, el.getBoundingClientRect().width), 999);
                                    return {
                                        overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                                        panelsHeight: Math.round(panels.getBoundingClientRect().height),
                                        visibleInputs: visibleInputs.length,
                                        minTargetH: minH,
                                        minTargetW: minW,
                                        styleAttrs: document.querySelectorAll('[style]').length,
                                    };
                                }"""
                            )
                            self.assertEqual(metrics["overflowX"], 0, f"{vw}x{vh} {tab_key} overflowX={metrics['overflowX']}")
                            self.assertEqual(metrics["visibleInputs"], exp_count, f"{vw}x{vh} {tab_key} inputs={metrics['visibleInputs']}")
                            self.assertGreaterEqual(metrics["minTargetH"], 44, f"{vw}x{vh} {tab_key} minH={metrics['minTargetH']}")
                            self.assertGreaterEqual(metrics["minTargetW"], 44, f"{vw}x{vh} {tab_key} minW={metrics['minTargetW']}")
                            self.assertEqual(metrics["styleAttrs"], 0, f"{vw}x{vh} {tab_key} inline styles")
                            heights.append(metrics["panelsHeight"])

                        self.assertEqual(len(set(heights)), 1, f"{vw}x{vh} tab height jump detected: {heights}")
                        pick = pg.evaluate(
                            """() => {
                                const p = document.querySelector('.cred-project-picker');
                                const panels = document.getElementById('vault-tab-panels');
                                return {
                                    present: !!p,
                                    inCard: !!p && !!p.closest('#byok-list') && !panels.contains(p),
                                    badge: p ? p.querySelector('.cred-project-badge').textContent : '',
                                    minH: p ? Math.min(...[...p.querySelectorAll('button, select')].map((e) => e.getBoundingClientRect().height)) : 0,
                                    overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                                };
                            }"""
                        )
                        self.assertTrue(pick["present"] and pick["inCard"], f"{vw}x{vh} picker not in slot card: {pick}")
                        self.assertEqual(pick["badge"], "待選專案")
                        self.assertGreaterEqual(pick["minH"], 44)
                        self.assertEqual(pick["overflowX"], 0)
                        pg.click("#vault-tab-vertex_oauth")
                        pg.wait_for_timeout(40)
                        self.assertEqual(pg.evaluate("() => Math.round(document.getElementById('vault-tab-panels').getBoundingClientRect().height)"), heights[0])
                        self.assertEqual(pg.evaluate("() => !!document.getElementById('vault_vertex_project')"), False)
                        m4_metrics[f"{vw}x{vh}"] = {"tab_panels_heights": heights, "picker": pick}
                        pg.screenshot(path=os.path.join(m4_dir, f"{vw}x{vh}_vertex_picker.png"), full_page=True)

                        # Open in-place edit form on first slot card and re-verify overflow & target sizes
                        pg.locator(".cred-edit-btn").first.click()
                        pg.wait_for_timeout(40)
                        edit_metrics = pg.evaluate(
                            """() => ({
                                overflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                                openEditForms: document.querySelectorAll('.cred-edit-form:not(.hidden)').length,
                            })"""
                        )
                        self.assertEqual(edit_metrics["overflowX"], 0)
                        self.assertEqual(edit_metrics["openEditForms"], 1)
                        ctx.close()
                    browser.close()
            finally:
                srv.shutdown()
                srv.server_close()

            self.assertEqual(console_errs, [])
            self.assertEqual(page_errs, [])
            m4_metrics["console_errors"], m4_metrics["page_errors"] = console_errs, page_errs
            with open(os.path.join(m4_dir, "metrics.json"), "w", encoding="utf-8") as f:
                json.dump(m4_metrics, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    unittest.main()
