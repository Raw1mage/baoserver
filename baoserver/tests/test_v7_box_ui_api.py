"""Unit tests for T6: Per-Box UI SSR/static hygiene, Layer 4 settings & slot ownership, alarms/timers CRUD."""
from __future__ import annotations

from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.core.config import BaoConfig
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


class T6PerBoxSettingsAndControlsTest(unittest.TestCase):
    def test_settings_defaults_slot_ownership_and_alarms_timers_crud_with_idor(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                alice = rt.auth.create_user("alice", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob_mem", "BobPass!1234", role="member")
                dev_a = "000000000000001"
                dev_b = "062201830009999"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                rt.registry.bind_device(dev_b, user_id=bob.user_id)

                tok_a, ctx_a = rt.sessions.create_session(alice.user_id)
                tok_b, ctx_b = rt.sessions.create_session(bob.user_id)
                hdr_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                hdr_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # Newly bound box defaults to sherpa_local TTS and llm_slot_id="none" (Zero-AI)
                r_get = router.handle("GET", f"/api/portal/devices/{dev_a}/settings", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_get.status, 200)
                s0 = json.loads(r_get.body)["settings"]
                self.assertEqual(s0["tts_provider"], "sherpa_local")
                self.assertEqual(s0["llm_slot_id"], "none")
                self.assertEqual(s0["tts_slot_id"], "none")
                self.assertEqual(s0["max_history_turns"], 10)
                self.assertEqual(s0["locale"], "zh-TW")
                self.assertTrue(s0["clock_24h"])
                self.assertTrue(s0["zero_ai_controls"]["clock"])
                self.assertEqual(s0["dnd_config"], {"enabled": False, "start_hhmm": "23:00", "end_hhmm": "07:00"})

                # Static JS files served with 200
                for js_name in ("credentials.js", "box_controls.js", "app.js"):
                    r_js = router.handle("GET", f"/portal/static/{js_name}")
                    self.assertEqual(r_js.status, 200, js_name)

                # Bob creates a slot; Alice tries to bind Bob's slot -> 403 PORTAL_TENANT_FORBIDDEN
                r_bob_slot = router.handle(
                    "POST",
                    "/api/portal/credentials/slots",
                    hdr_b,
                    json.dumps(
                        {
                            "provider_kind": "gemini_ai_studio",
                            "label": "Bob Gemini",
                            "api_key": "AIzaSyBobSecretKey1234",
                        }
                    ).encode(),
                )
                self.assertEqual(r_bob_slot.status, 201)
                bob_slot_id = json.loads(r_bob_slot.body)["slot"]["slot_id"]

                r_hijack = router.handle(
                    "PATCH",
                    f"/api/portal/devices/{dev_a}/settings",
                    hdr_a,
                    json.dumps({"llm_slot_id": bob_slot_id}).encode(),
                )
                self.assertEqual(r_hijack.status, 403)
                self.assertEqual(json.loads(r_hijack.body)["error"]["code"], "PORTAL_TENANT_FORBIDDEN")

                # Alice creates her own slot and binds both llm_slot_id & tts_slot_id + Zero-AI/DND
                r_alice_slot = router.handle(
                    "POST",
                    "/api/portal/credentials/slots",
                    hdr_a,
                    json.dumps(
                        {
                            "provider_kind": "gemini_ai_studio",
                            "label": "Alice Gemini",
                            "api_key": "AIzaSyAliceSecret1234",
                        }
                    ).encode(),
                )
                self.assertEqual(r_alice_slot.status, 201)
                alice_slot_id = json.loads(r_alice_slot.body)["slot"]["slot_id"]

                r_upd = router.handle(
                    "PATCH",
                    f"/api/portal/devices/{dev_a}/settings",
                    hdr_a,
                    json.dumps(
                        {
                            "llm_slot_id": alice_slot_id,
                            "tts_provider": "slot",
                            "tts_slot_id": alice_slot_id,
                            "max_history_turns": 6,
                            "locale": "en-US",
                            "clock_24h": False,
                            "zero_ai_controls": {"bluetooth": False},
                            "dnd_config": {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"},
                        }
                    ).encode(),
                )
                self.assertEqual(r_upd.status, 200)
                s1 = json.loads(r_upd.body)["settings"]
                self.assertEqual(s1["llm_slot_id"], alice_slot_id)
                self.assertEqual(s1["tts_provider"], "slot")
                self.assertEqual(s1["tts_slot_id"], alice_slot_id)
                self.assertEqual(s1["max_history_turns"], 6)
                self.assertEqual(s1["locale"], "en-US")
                self.assertFalse(s1["clock_24h"])
                self.assertFalse(s1["zero_ai_controls"]["bluetooth"])
                self.assertTrue(s1["zero_ai_controls"]["volume"])
                self.assertEqual(s1["dnd_config"], {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"})

                # Alarms & timers CRUD + IDOR guard
                r_al_add = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/alarms",
                    hdr_a,
                    json.dumps({"time_hhmm": "07:15", "repeat_mask": "weekdays", "label": "Work"}).encode(),
                )
                self.assertEqual(r_al_add.status, 201)
                alarm_id = json.loads(r_al_add.body)["alarm"]["alarm_id"]

                r_al_bob = router.handle("GET", f"/api/portal/devices/{dev_a}/alarms", {"Cookie": f"bao_sid={tok_b}"})
                self.assertEqual(r_al_bob.status, 403)

                r_tm_add = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/timers",
                    hdr_a,
                    json.dumps({"duration_sec": 180, "label": "Tea"}).encode(),
                )
                self.assertEqual(r_tm_add.status, 201)
                timer_id = json.loads(r_tm_add.body)["timer"]["timer_id"]

                r_tm_del = router.handle("DELETE", f"/api/portal/devices/{dev_a}/timers/{timer_id}", hdr_a)
                self.assertEqual(r_tm_del.status, 200)
                self.assertEqual(json.loads(r_tm_del.body)["timer"]["status"], "cancelled")

                r_al_del = router.handle("DELETE", f"/api/portal/devices/{dev_a}/alarms/{alarm_id}", hdr_a)
                self.assertEqual(r_al_del.status, 200)
            finally:
                rt.close()

    def test_settings_ssr_causal_tabs_non_nested_forms_and_js_visibility_engine(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                alice = rt.auth.create_user("alice_ui", "AlicePass!123", role="owner")
                dev_a = "000000000000001"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                tok_a, _ctx_a = rt.sessions.create_session(alice.user_id)

                r_page = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_page.status, 200)
                html_txt = r_page.body.decode("utf-8")

                # 1. Flattened 1-level settings sections (zero 2nd/3rd-level nested switcher/tabs)
                for forbidden in ('id="portal-main-views"', 'id="portal-settings-tabs"', 'class="js-open-vault"', 'id="llm_provider"'):
                    self.assertNotIn(forbidden, html_txt)
                for needle in (
                    'id="box-identity-card"', 'id="panel-zero-ai"', 'id="panel-llm"', 'id="panel-tts"',
                    'id="clock-24h-wrap"', 'id="llm-disabled-notice"', 'id="llm-dependent-fields" class="hidden"',
                    'id="tts-local-notice"', 'id="tts-slot-group" class="field hidden"',
                    'id="tts-cloud-voice-group" class="field hidden"',
                    '<form id="settings-form" class="settings-save-bar" novalidate>',
                ):
                    self.assertIn(needle, html_txt)
                for moved_out in ('id="routing-card"', 'id="box-mqtt-remote-card"', 'id="panel-mqtt"', 'id="box-alarms-timers-card"'):
                    self.assertNotIn(moved_out, html_txt)

                # Legacy /portal/remote redirects -> /portal/alarms; /portal/alarms hosts ONLY alarms/timers/DND (no playback deck)
                r_rem = router.handle("GET", "/portal/remote", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_rem.status, 302)
                self.assertEqual(r_rem.headers["Location"], "/portal/alarms")
                r_alm = router.handle("GET", "/portal/alarms", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_alm.status, 200)
                alm_txt = r_alm.body.decode("utf-8")
                self.assertIn('id="global-playback-dock"', alm_txt)
                pos = [alm_txt.index(tok) for tok in ('id="panel-mqtt"', 'id="box-alarms-timers-card"', 'id="dnd_enabled"')]
                self.assertEqual(pos, sorted(pos))
                self.assertNotIn('id="box-playback-deck"', alm_txt)
                self.assertNotIn('id="box-mqtt-remote-card"', alm_txt)

                # Device routing summary consolidated under /portal/info#devices
                r_inf = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_inf.status, 200)
                self.assertIn('id="routing-card"', r_inf.body.decode("utf-8"))

                # 2. Verify zero nested <form> tags in SSR settings page HTML
                class _FormDepthParser(HTMLParser):
                    def __init__(self) -> None:
                        super().__init__()
                        self.depth = 0
                        self.max_depth = 0

                    def handle_starttag(self, tag: str, attrs) -> None:
                        if tag == "form":
                            self.depth += 1
                            self.max_depth = max(self.max_depth, self.depth)

                    def handle_endtag(self, tag: str) -> None:
                        if tag == "form":
                            self.depth = max(0, self.depth - 1)

                parser = _FormDepthParser()
                parser.feed(html_txt)
                self.assertEqual(parser.max_depth, 1)
            finally:
                rt.close()

        # 3. Execute JS causal visibility functions cleanly in Node harness
        node = shutil.which("node")
        if not node:
            return
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
        settings_js = os.path.join(static_dir, "settings_ctrl.js")
        driver = """
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function makeNode(id, init = {}) {
  const classes = new Set((init.className || '').split(/\\s+/).filter(Boolean));
  const listeners = {};
  return Object.assign({
    id,
    value: init.value ?? '',
    checked: Boolean(init.checked),
    hidden: classes.has('hidden'),
    textContent: '',
    options: init.options || [],
    disabled: false,
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    dispatch(ev) { (listeners[ev] || []).forEach((fn) => fn()); },
    getAttribute(k) { return (init.attrs || {})[k] ?? null; },
    setAttribute(k, v) { (init.attrs ||= {})[k] = v; },
    querySelectorAll() { return []; },
  }, init);
}
const nodes = {
  'settings-form': makeNode('settings-form'),
  'device-select': makeNode('device-select', { value: 'dev1' }),
  'settings-status': makeNode('settings-status'),
  'byok-form': makeNode('byok-form'),
  'byok-status': makeNode('byok-status'),
  'byok-list': makeNode('byok-list'),
  'llm_slot_id': makeNode('llm_slot_id', { value: 'none' }),
  'llm_model': makeNode('llm_model', { value: '' }),
  'llm-model-byok-row': makeNode('llm-model-byok-row', { className: 'hint-row hidden' }),
  'llm-model-byok-hint': makeNode('llm-model-byok-hint'),
  'apply-byok-model-btn': makeNode('apply-byok-model-btn'),
  'tts_provider': makeNode('tts_provider', { value: 'sherpa_local' }),
  'tts_slot_id': makeNode('tts_slot_id', { value: 'none' }),
  'clock-24h-wrap': makeNode('clock-24h-wrap'),
  'llm-disabled-notice': makeNode('llm-disabled-notice'),
  'llm-dependent-fields': makeNode('llm-dependent-fields', { className: 'hidden' }),
  'tts-local-notice': makeNode('tts-local-notice'),
  'tts-slot-group': makeNode('tts-slot-group', { className: 'field hidden' }),
  'tts-slot-required-notice': makeNode('tts-slot-required-notice', { className: 'causal-notice hidden' }),
  'tts-cloud-voice-group': makeNode('tts-cloud-voice-group', { className: 'field hidden' }),
  'tts_speed': makeNode('tts_speed', { value: '1.0' }),
  'tts_voice_select': makeNode('tts_voice_select', { value: 'Kore', options: [{ value: 'Kore' }] }),
  'tts_voice_custom': makeNode('tts_voice_custom', { className: 'hidden' }),
  'tts-preview-btn': makeNode('tts-preview-btn'),
  'tts-preview-status': makeNode('tts-preview-status'),
  'tts-preview-audio': makeNode('tts-preview-audio'),
};
const clockCb = makeNode('clock_cb', { checked: true, attrs: { 'data-zai-key': 'clock' } });
globalThis.document = {
  getElementById(id) { return nodes[id] || null; },
  querySelector(sel) { return sel === '[data-zai-key="clock"]' ? clockCb : null; },
  querySelectorAll() { return []; },
  addEventListener() {},
};
globalThis.BaoPortalCommon = {
  getCsrfToken: () => 'csrf',
  setBanner() {},
  apiJson: async () => ({ slots: [{ slot_id: 'slot-1', provider_kind: 'gemini_ai_studio', label: 'Gem1', default_model: 'gemini-2.5-flash', key_masked: 'AIza...1234' }], settings: { nickname: 'A', llm_slot_id: 'none', tts_provider: 'sherpa_local', tts_slot_id: 'none', zero_ai_controls: { clock: true }, dnd_config: {} } }),
  confirmModal: async () => true,
  withButtonBusy: async (_b, _l, fn) => fn(),
};
const api = new Function('document', 'nodes', 'clockCb', `
  const loadedSlots = [{ slot_id: 'slot-1', provider_kind: 'gemini_ai_studio', label: 'Gem1', default_model: 'gemini-2.5-flash' }];
  ` + src.slice(src.indexOf('  function setVisible'), src.indexOf('  function isPresetVoice')) + `
  const llmSlotEl = document.getElementById('llm_slot_id');
  const ttsProvEl = document.getElementById('tts_provider');
  const ttsSlotEl = document.getElementById('tts_slot_id');
  const byokModelRow = document.getElementById('llm-model-byok-row');
  const byokModelHint = document.getElementById('llm-model-byok-hint');
  const clockCheckbox = clockCb;
  const clock24hWrap = document.getElementById('clock-24h-wrap');
  const llmDisabledNotice = document.getElementById('llm-disabled-notice');
  const llmDependentFields = document.getElementById('llm-dependent-fields');
  const ttsLocalNotice = document.getElementById('tts-local-notice');
  const ttsSlotGroup = document.getElementById('tts-slot-group');
  const ttsSlotRequiredNotice = document.getElementById('tts-slot-required-notice');
  const ttsCloudVoiceGroup = document.getElementById('tts-cloud-voice-group');
  ` + src.slice(src.indexOf('  function findSlotById'), src.indexOf('  if (clockCheckbox)')) + `
  syncAllCausalVisibility();
  if (!llmDependentFields.hidden || llmDisabledNotice.hidden) throw new Error('LLM none must hide dependent fields');
  if (!ttsSlotGroup.hidden || !ttsCloudVoiceGroup.hidden || ttsLocalNotice.hidden) throw new Error('sherpa_local must hide slot & voice');
  if (clock24hWrap.hidden) throw new Error('clock=true must show clock_24h');
  clockCb.checked = false;
  llmSlotEl.value = 'slot-1';
  ttsProvEl.value = 'slot';
  ttsSlotEl.value = 'none';
  syncAllCausalVisibility();
  if (!clock24hWrap.hidden) throw new Error('clock=false must hide clock_24h');
  if (llmDependentFields.hidden || !llmDisabledNotice.hidden) throw new Error('valid LLM slot must show dependent fields');
  if (ttsSlotGroup.hidden || !ttsCloudVoiceGroup.hidden || ttsSlotRequiredNotice.hidden) throw new Error('slot mode without valid tts_slot_id must hide cloud voice');
  ttsSlotEl.value = 'slot-1';
  syncAllCausalVisibility();
  if (ttsCloudVoiceGroup.hidden || !ttsSlotRequiredNotice.hidden) throw new Error('valid tts_slot_id must show cloud voice');
  return 'CAUSAL_JS_OK';
`)(globalThis.document, nodes, clockCb);
console.log(api);
"""
        res = subprocess.run([node, "-e", driver, settings_js], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("CAUSAL_JS_OK", res.stdout)

    def test_layperson_redesign_nav_onboarding_speak_keyboard_tabs_and_mobile_css(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                owner = rt.auth.create_user("owner_ux", "OwnerPass!123", role="owner")
                member = rt.auth.create_user("mem_ux", "MemberPass!123", role="member")
                dev_a = "000000000000001"
                rt.registry.bind_device(dev_a, user_id=owner.user_id)
                tok_owner, ctx_owner = rt.sessions.create_session(owner.user_id)
                tok_mem, _ctx_mem = rt.sessions.create_session(member.user_id)

                # 1) Login & Register plain-language free-features notice & no mandatory BYOK prompt
                r_login = router.handle("GET", "/portal/login", {})
                r_reg = router.handle("GET", "/portal/register", {})
                for resp in (r_login, r_reg):
                    self.assertEqual(resp.status, 200)
                    txt = resp.body.decode("utf-8")
                    self.assertIn("不用 API 金鑰也可直接使用音量、報時、藍牙、音樂控制、鬧鐘與免費本機語音", txt)
                    self.assertNotIn("請綁定您的自備 API 金鑰（BYOK）", txt)
                    self.assertIn("portal-asset-manifest", txt)
                    self.assertIn("style_base.css?v=", txt)
                    self.assertIn("app.js?v=", txt)
                    self.assertNotIn("?v=33", txt)

                # 2) 2-Group 7-item Sidebar Tree & global dock + consolidated /portal/admin
                r_dash = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_dash.status, 200)
                dash_html = r_dash.body.decode("utf-8")
                self.assertIn('<a class="brand active" href="/portal/">小豹音箱管理</a>', dash_html)
                self.assertNotIn(">首頁<", dash_html)
                self.assertNotIn("邀請家人一起使用（管理員專屬）", dash_html)
                self.assertIn('id="global-playback-dock"', dash_html)
                for nav_label in ("日常使用", "設定與系統", "我的音箱", "鬧鐘與排程", "音樂與歌單", "對話紀錄", "音箱與 AI 設定", "系統管理", "系統資訊"):
                    self.assertIn(nav_label, dash_html)
                self.assertNotIn(">ytlite 媒體<", dash_html)
                self.assertIn('id="onboarding-card"', dash_html)
                self.assertIn('id="onboarding-test-speak-btn"', dash_html)

                r_mem_dash = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_mem}"})
                self.assertNotIn("系統管理", r_mem_dash.body.decode("utf-8"))
                self.assertNotIn("/portal/admin", r_mem_dash.body.decode("utf-8"))
                self.assertNotIn("/portal/info#media", r_mem_dash.body.decode("utf-8"))

                r_yt_redir = router.handle("GET", "/portal/ytlite", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_yt_redir.status, 302)
                self.assertEqual(r_yt_redir.headers["Location"], "/portal/admin#ytlite")
                r_yt = router.handle("GET", "/portal/admin?section=ytlite", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_yt.status, 200)
                self.assertIn("進階系統設定：", r_yt.body.decode("utf-8"))
                self.assertIn("此頁供機房部署與工程設定使用，一般家庭成員不需調整", r_yt.body.decode("utf-8"))

                # 3) Progressive disclosure in /portal/settings & read-only diagnostics in /portal/info
                r_set = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_set.status, 200)
                set_html = r_set.body.decode("utf-8")
                for needle in (
                    "帳號金鑰保管庫",
                    "選擇 AI 服務",
                    "進階／開發者自架與企業連線選項",
                    "進階：微調 AI 模型與記憶設定",
                    'id="vault-advanced-details"',
                    'id="byok-save-btn"',
                    "測試並儲存",
                ):
                    self.assertIn(needle, set_html)
                r_info = router.handle("GET", "/portal/info", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_info.status, 200)
                self.assertIn('id="mqtt-status-meta"', r_info.body.decode("utf-8"))
                # Ensure gemini_ai_studio appears BEFORE cmsgw_relay in select options
                self.assertLess(
                    set_html.index('value="gemini_ai_studio"'),
                    set_html.index('value="cmsgw_relay"'),
                )

                # 4) /api/portal/devices enriched status + /mqtt/speak offline 409 and online 200
                r_devs = router.handle("GET", "/api/portal/devices", {"Cookie": f"bao_sid={tok_owner}"})
                self.assertEqual(r_devs.status, 200)
                dev_item = json.loads(r_devs.body)["devices"][0]
                self.assertEqual(dev_item["llm_source"], "zero_ai")
                self.assertEqual(dev_item["tts_source"], "sherpa_local")
                self.assertFalse(dev_item["mqtt_online"])

                hdr_own = {
                    "Cookie": f"bao_sid={tok_owner}",
                    "X-CSRF-Token": ctx_owner.csrf_token,
                    "Content-Type": "application/json",
                }
                r_spk_off = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/mqtt/speak",
                    headers=hdr_own,
                    body=json.dumps({"text": "測試說話"}).encode(),
                )
                self.assertEqual(r_spk_off.status, 409)
                self.assertEqual(json.loads(r_spk_off.body)["error"]["code"], "MQTT_DEVICE_OFFLINE")

                class _FakeBroker:
                    def is_device_online(self, did):
                        return did == dev_a

                    def publish_push_protocol(self, did, *, domain, intent, data):
                        return {"pushed": True, "devid": did, "domain": domain, "intent": intent, "text": data["value"]["text"]}

                rt.mqtt_broker = _FakeBroker()
                r_spk_on = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/mqtt/speak",
                    headers=hdr_own,
                    body=json.dumps({"text": "早安小豹"}).encode(),
                )
                self.assertEqual(r_spk_on.status, 200)
                deliv = json.loads(r_spk_on.body)["delivery"]
                self.assertTrue(deliv["pushed"])
                self.assertEqual(deliv["text"], "早安小豹")
            finally:
                rt.close()

        # 5) CSS 320px responsive overflow guards (in style_base.css, zero @import in style.css)
        static_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "portal", "static")
        with open(os.path.join(static_dir, "style.css"), encoding="utf-8") as f:
            self.assertNotIn("@import", f.read())
        with open(os.path.join(static_dir, "style_base.css"), encoding="utf-8") as f:
            css_txt = f.read()
        for guard in ("overflow-x: clip", "min(300px, 100%)", "min(280px, 100%)", "min(260px, 100%)", "min-width: 0"):
            self.assertIn(guard, css_txt)

        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")

        driver = r"""
const fs = require('fs');
const path = require('path');
const staticDir = process.argv[1];
const commonSrc = fs.readFileSync(path.join(staticDir, 'portal_common.js'), 'utf8');
const dashSrc = fs.readFileSync(path.join(staticDir, 'dashboard.js'), 'utf8');
const credSrc = fs.readFileSync(path.join(staticDir, 'credentials.js'), 'utf8');

function assert(c, m) { if (!c) throw new Error('ASSERT_FAIL: ' + m); }
class MockNode {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.children = [];
    this._attrs = {};
    this._listeners = {};
    this._text = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.style = {};
    this.open = false;
    this.options = [];
    const clsSet = new Set();
    this._clsSet = clsSet;
    this.classList = {
      add: (...xs) => xs.forEach((x) => x && clsSet.add(x)),
      remove: (...xs) => xs.forEach((x) => clsSet.delete(x)),
      contains: (x) => clsSet.has(x),
    };
    this.focused = false;
  }
  get className() { return Array.from(this._clsSet).join(' '); }
  set className(v) {
    this._clsSet.clear();
    String(v || '').split(/\s+/).filter(Boolean).forEach((x) => this._clsSet.add(x));
  }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(' ') : this._text; }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(ch) { if (ch && typeof ch === 'object') this.children.push(ch); return ch; }
  insertBefore(ch) { return this.appendChild(ch); }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._listeners[t] ||= []).push(fn); }
  closest() { return new MockNode('div'); }
  querySelector() { return new MockNode('div'); }
  querySelectorAll() { return []; }
  focus() { this.focused = true; }
  async trigger(t, ev = { preventDefault() {} }) {
    for (const fn of (this._listeners[t] || [])) await fn(ev);
  }
}

async function main() {
  // 5a) Test keyboard ArrowRight/ArrowLeft/Home/End navigation via BaoPortalCommon.bindTabGroup
  const tabs = ['zero-ai', 'llm', 'tts', 'mqtt'].map((k, idx) => {
    const b = new MockNode('button', 'tab-btn-' + k);
    b.setAttribute('data-box-tab', k);
    b.setAttribute('aria-controls', 'panel-' + k);
    b.setAttribute('aria-selected', idx === 0 ? 'true' : 'false');
    return b;
  });
  const panels = {};
  ['zero-ai', 'llm', 'tts', 'mqtt'].forEach((k, idx) => {
    const p = new MockNode('div', 'panel-' + k);
    p.hidden = idx !== 0;
    panels['panel-' + k] = p;
  });
  globalThis.document = {
    createElement: (t) => new MockNode(t),
    createTextNode: (t) => { const n = new MockNode('#text'); n.textContent = t; return n; },
    getElementById: (id) => panels[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  globalThis.window = { location: { href: '/portal/' } };
  new Function(commonSrc)();
  globalThis.BaoPortalCommon.bindTabGroup(tabs, 'data-box-tab');
  await tabs[0].trigger('keydown', { key: 'ArrowRight', preventDefault() {} });
  assert(tabs[1].getAttribute('aria-selected') === 'true' && tabs[1].focused === true, 'ArrowRight moves to Tab 2');
  assert(panels['panel-llm'].hidden === false && panels['panel-zero-ai'].hidden === true, 'Tab 2 panel visible');
  await tabs[1].trigger('keydown', { key: 'End', preventDefault() {} });
  assert(tabs[3].getAttribute('aria-selected') === 'true' && panels['panel-mqtt'].hidden === false, 'End moves to last tab');
  await tabs[3].trigger('keydown', { key: 'Home', preventDefault() {} });
  assert(tabs[0].getAttribute('aria-selected') === 'true' && panels['panel-zero-ai'].hidden === false, 'Home moves to first tab');

  // 5b) Test dashboard.js onboarding speak + task-first cards
  const dashNodes = {
    'device-grid': new MockNode('div', 'device-grid'),
    'dashboard-status': new MockNode('div', 'dashboard-status'),
    'pair-form': new MockNode('form', 'pair-form'),
    'pair-status': new MockNode('div', 'pair-status'),
    'pair_code': new MockNode('input', 'pair_code'),
    'onboarding-device-select': new MockNode('select', 'onboarding-device-select'),
    'onboarding-speak-text': new MockNode('input', 'onboarding-speak-text'),
    'onboarding-test-speak-btn': new MockNode('button', 'onboarding-test-speak-btn'),
    'onboarding-speak-status': new MockNode('div', 'onboarding-speak-status'),
    'onboarding-settings-link': new MockNode('a', 'onboarding-settings-link'),
  };
  dashNodes['onboarding-speak-text'].value = '早安測試';
  dashNodes['onboarding-test-speak-btn'].textContent = '🔊 讓音箱說一句話';
  globalThis.document.getElementById = (id) => dashNodes[id] || null;
  new Function(dashSrc)();
  let spokeUrl = '';
  let spokeBody = null;
  globalThis.initDashboardPage({
    apiJson: async (url, opts) => {
      if (url === '/api/portal/devices') {
        return { devices: [{ devid: 'box1', nickname: '書房小豹', online: true, mqtt_online: true, llm_source: 'zero_ai', tts_source: 'sherpa_local', total_turns: 2, error_count: 0, p50_ms: 10, p95_ms: 20 }] };
      }
      if (url.endsWith('/mqtt/speak')) {
        spokeUrl = url;
        spokeBody = opts.body;
        return { ok: true };
      }
      return { ok: true };
    },
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await new Promise((r) => setTimeout(r, 20));
  const gridTxt = dashNodes['device-grid'].textContent;
  assert(gridTxt.includes('已連線') && gridTxt.includes('免費本機模式') && gridTxt.includes('免費本機語音'), 'task-first pills rendered');
  assert(!gridTxt.includes('進階技術資訊與重新配對') && !gridTxt.includes('延遲 P50'), 'dashboard card omits P50/P95 bloat');
  assert(gridTxt.includes('鬧鐘與排程') && gridTxt.includes('音箱設定'), 'dashboard card links to alarms and settings');
  await dashNodes['onboarding-test-speak-btn'].trigger('click');
  assert(spokeUrl === '/api/portal/devices/box1/mqtt/speak' && spokeBody.text === '早安測試', 'onboarding speak invoked /mqtt/speak');
  assert(dashNodes['onboarding-speak-status'].classList.contains('ok'), 'onboarding speak feedback ok');

  // 5c) Test credentials.js progressive disclosure (#vault-advanced-details & separated tabs)
  const credNodes = {
    'byok-form': new MockNode('form', 'byok-form'),
    'byok-list': new MockNode('div', 'byok-list'),
    'byok-status': new MockNode('div', 'byok-status'),
    'byok_provider': new MockNode('select', 'byok_provider'),
    'byok-test-btn': new MockNode('button', 'byok-test-btn'),
    'vault-advanced-details': new MockNode('details', 'vault-advanced-details'),
    'vault-adv-relay-fields': new MockNode('div', 'vault-adv-relay-fields'),
    'vault-adv-gcp-sa-fields': new MockNode('div', 'vault-adv-gcp-sa-fields'),
    'byok_base_url': new MockNode('input', 'byok_base_url'),
  };
  credNodes['byok_provider'].value = 'cmsgw_relay';
  credNodes['vault-advanced-details'].open = false;
  globalThis.document.getElementById = (id) => credNodes[id] || null;
  globalThis.Option = function(t, v) { return { text: t, value: v }; };
  new Function(credSrc)();
  globalThis.initCredentialsVault({
    apiJson: async () => ({ slots: [] }),
    setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true,
  });
  assert(credNodes['vault-advanced-details'].open === false, 'advanced details stays collapsed by default');
  credNodes['byok_provider'].value = 'gcp_vertex';
  await credNodes['byok_provider'].trigger('change');
  assert(credNodes['vault-advanced-details'].open === true, 'provider switch opens advanced details automatically');
  assert(credNodes['vault-adv-gcp-sa-fields'].hidden === false && credNodes['vault-adv-relay-fields'].hidden === true, 'gcp_vertex toggles relay vs SA fields');

  console.log('LAYPERSON_REDESIGN_JS_OK');
}

main().catch((e) => { console.error(e); process.exit(1); });
"""
        res = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("LAYPERSON_REDESIGN_JS_OK", res.stdout)

    def test_vault_test_before_save_and_onboarding_mqtt_readiness_e2e(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True

            def _fake_probe(method, url, headers, body, timeout_s):
                key = headers.get("x-goog-api-key") or headers.get("Authorization", "").replace("Bearer ", "")
                if "badfake" in key:
                    return 401, b'{"error":"invalid api key"}'
                return 200, b'{"models":[]}'

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), byok_http_fn=_fake_probe)
            router = PortalRouter(rt)
            srv = None
            th = None
            try:
                owner = rt.auth.create_user("owner_r2", "OwnerPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.telemetry.record_heartbeat(devid=devid)
                tok, ctx = rt.sessions.create_session(owner.user_id)
                hdr = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}

                # 1) Backend /api/portal/credentials/test validates inline cmsgw_relay + gcp_vertex
                pem = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ).decode("utf-8")
                self.assertEqual(
                    router.handle("POST", "/api/portal/credentials/test", hdr, json.dumps({
                        "provider_kind": "cmsgw_relay", "base_url": "https://relay.example.com",
                        "client_id": "bao1", "pinned_account_id": "acc1",
                        "auth_mode": "ed25519", "ed25519_private_key_pem": "not-a-pem", "inline_only": True,
                    }).encode()).status,
                    400,
                )
                r_cmsgw_ok = router.handle("POST", "/api/portal/credentials/test", hdr, json.dumps({
                    "provider_kind": "cmsgw_relay", "base_url": "https://relay.example.com",
                    "client_id": "bao1", "pinned_account_id": "acc1",
                    "auth_mode": "ed25519", "ed25519_private_key_pem": pem, "inline_only": True,
                }).encode())
                self.assertEqual(r_cmsgw_ok.status, 200)
                self.assertTrue(json.loads(r_cmsgw_ok.body)["ok"])

                self.assertEqual(
                    router.handle("POST", "/api/portal/credentials/test", hdr, json.dumps({
                        "provider_kind": "gcp_vertex", "sa_json": "{bad-json", "gcp_project": "p1", "inline_only": True,
                    }).encode()).status,
                    400,
                )
                good_sa = json.dumps({"client_email": "bot@p1.iam.gserviceaccount.com", "private_key": "k"})
                r_gcp_ok = router.handle("POST", "/api/portal/credentials/test", hdr, json.dumps({
                    "provider_kind": "gcp_vertex", "sa_json": good_sa, "gcp_project": "p1", "inline_only": True,
                }).encode())
                self.assertEqual(r_gcp_ok.status, 200)
                self.assertTrue(json.loads(r_gcp_ok.body)["ok"])

                # 2) Live HTTP server wrapping PortalRouter for real Node JS harness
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
const credSrc = fs.readFileSync(path.join(staticDir, 'credentials.js'), 'utf8');
const dashSrc = fs.readFileSync(path.join(staticDir, 'dashboard.js'), 'utf8');
function assert(c, m) { if (!c) throw new Error('ASSERT_FAIL: ' + m); }
let fetchHook = null;
const realFetch = globalThis.fetch;
globalThis.fetch = async (u, opts = {}) => {
  const full = String(u).startsWith('http') ? u : baseUrl + u;
  const h = { ...(opts.headers || {}), Cookie: 'bao_sid=' + auth.token };
  if (fetchHook) fetchHook(String(u), opts);
  return realFetch(full, { ...opts, headers: h });
};
class MockEl {
  constructor(tag, id = '') {
    this.tagName = tag.toUpperCase(); this.id = id; this.children = [];
    this._attrs = {}; this._listeners = {}; this._text = '';
    this.value = ''; this.disabled = false; this.open = false; this.style = {}; this.options = [];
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
  insertBefore(c) { return this.appendChild(c); }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._listeners[t] ||= []).push(fn); }
  closest() { return new MockEl('div'); }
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

async function main() {
  // Part A: credentials.js test-before-save + withButtonBusy + keep input on failure (separated OpenAI pipeline)
  const cn = {
    'vault-form-openai': new MockEl('form', 'vault-form-openai'), 'byok-list': new MockEl('div', 'byok-list'),
    'byok-status': new MockEl('div', 'byok-status'),
    'vault_openai_label': new MockEl('input', 'vault_openai_label'), 'vault_openai_key': new MockEl('input', 'vault_openai_key'),
    'vault_openai_base_url': new MockEl('input', 'vault_openai_base_url'),
    'vault-openai-save-btn': new MockEl('button', 'vault-openai-save-btn'), 'vault-openai-test-btn': new MockEl('button', 'vault-openai-test-btn'),
  };
  cn['vault-openai-save-btn'].textContent = '測試並儲存';
  cn['vault-openai-test-btn'].textContent = '僅測試連線';
  cn['vault_openai_label'].value = '測試 Key';
  cn['vault_openai_key'].value = 'sk-badfake-invalid-key-1234';
  mkDoc(cn);
  new Function(commonSrc)(); new Function(credSrc)();
  const vc = globalThis.initCredentialsVault({
    apiJson: globalThis.BaoPortalCommon.apiJson, setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true, withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await vc.loadSlots();
  const seenCalls = [];
  let sawSaveBusy = false;
  fetchHook = (u) => {
    seenCalls.push(u);
    if (u.endsWith('/test') && cn['vault-openai-save-btn'].disabled && cn['vault-openai-save-btn'].getAttribute('aria-busy') === 'true') sawSaveBusy = true;
  };
  await cn['vault-form-openai'].trigger('submit');
  assert(sawSaveBusy, 'saveBtn enters busy during test');
  assert(seenCalls.length === 1 && seenCalls[0].endsWith('/credentials/test'), 'failed test aborts before POST /slots');
  assert(cn['byok-status'].classList.contains('err') && cn['byok-status'].textContent.includes('未儲存金鑰'), 'shows error banner without saving');
  assert(cn['vault_openai_key'].value === 'sk-badfake-invalid-key-1234', 'input retained after test failure');
  assert(!cn['vault-openai-save-btn'].disabled && cn['vault-openai-save-btn'].textContent === '測試並儲存', 'saveBtn restored');

  let sawTestBtnBusy = false;
  fetchHook = (u) => { if (u.endsWith('/test') && cn['vault-openai-test-btn'].disabled) sawTestBtnBusy = true; };
  await cn['vault-openai-test-btn'].trigger('click');
  assert(sawTestBtnBusy && !cn['vault-openai-test-btn'].disabled, 'testBtn busy entered and restored');

  cn['vault_openai_key'].value = 'sk-valid-good-openai-key-9999';
  seenCalls.length = 0;
  fetchHook = (u) => { seenCalls.push(u); };
  await cn['vault-form-openai'].trigger('submit');
  assert(seenCalls[0].endsWith('/credentials/test') && seenCalls[1].endsWith('/credentials/slots'), 'passing test then creates slot');
  assert(cn['byok-status'].classList.contains('ok') && cn['byok-status'].textContent.includes('測試通過並已加密儲存'), 'shows success banner');
  assert(cn['vault_openai_key'].value === '', 'secret cleared after save');

  // Part B: dashboard.js separates voice online from mqtt_online and sanitizes 409 English errors
  const dn = {
    'device-grid': new MockEl('div', 'device-grid'), 'dashboard-status': new MockEl('div', 'dashboard-status'),
    'pair-form': new MockEl('form', 'pair-form'), 'pair-status': new MockEl('div', 'pair-status'), 'pair_code': new MockEl('input', 'pair_code'),
    'onboarding-device-select': new MockEl('select', 'onboarding-device-select'), 'onboarding-speak-text': new MockEl('input', 'onboarding-speak-text'),
    'onboarding-test-speak-btn': new MockEl('button', 'onboarding-test-speak-btn'), 'onboarding-speak-status': new MockEl('div', 'onboarding-speak-status'),
    'onboarding-settings-link': new MockEl('a', 'onboarding-settings-link'),
  };
  dn['onboarding-test-speak-btn'].textContent = '🔊 讓音箱說一句話';
  dn['onboarding-speak-text'].value = '測試打招呼';
  mkDoc(dn);
  new Function(dashSrc)();
  fetchHook = null;
  globalThis.initDashboardPage({
    apiJson: globalThis.BaoPortalCommon.apiJson, setBanner: globalThis.BaoPortalCommon.setBanner,
    confirmModal: async () => true, withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await new Promise((r) => setTimeout(r, 40));
  assert(dn['onboarding-device-select'].children[0].textContent.includes('語音已連線（遠端推播未就緒）'), 'select separates voice online vs mqtt_online');
  assert(dn['onboarding-test-speak-btn'].disabled === true, 'speakBtn disabled when mqtt_online is false');
  assert(dn['onboarding-speak-status'].textContent.includes('尚未連上遠端發聲服務') && !dn['onboarding-speak-status'].textContent.includes('MQTT downlink broker'), 'plain Chinese guidance shown');
  dn['onboarding-test-speak-btn'].disabled = false;
  await dn['onboarding-test-speak-btn'].trigger('click');
  assert(dn['onboarding-speak-status'].classList.contains('err') && !dn['onboarding-speak-status'].textContent.includes('MQTT downlink broker'), '409 sanitized to Chinese guidance');

  console.log('VANS_R2_E2E_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
                res = subprocess.run(
                    [node, "-e", driver, base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token})],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertIn("VANS_R2_E2E_OK", res.stdout)
                self.assertEqual(len(rt.credentials.list_slots(owner.user_id)), 1)

                # Part C: Attach active MQTT broker -> onboarding enables button & speaks cleanly
                mqtt_pushes: list[dict] = []

                class _FakeMqttBroker:
                    def is_device_online(self, did): return did == devid
                    def publish_push_protocol(self, did, *, domain="", intent="", data=None):
                        mqtt_pushes.append({"devid": did, "domain": domain, "intent": intent, "data": data})
                        return {"delivered": True, "request_id": "req1"}
                rt.set_mqtt_broker(_FakeMqttBroker())
                res2 = subprocess.run(
                    [node, "-e", driver.replace("assert(dn['onboarding-test-speak-btn'].disabled === true", "assert(dn['onboarding-test-speak-btn'].disabled === false")
                     .replace("assert(dn['onboarding-speak-status'].textContent.includes('尚未連上遠端發聲服務') && !dn['onboarding-speak-status'].textContent.includes('MQTT downlink broker'), 'plain Chinese guidance shown');", "assert(dn['onboarding-device-select'].children[0].textContent.includes('可遠端試說話'), 'ready option shown');")
                     .replace("assert(dn['onboarding-speak-status'].classList.contains('err') && !dn['onboarding-speak-status'].textContent.includes('MQTT downlink broker'), '409 sanitized to Chinese guidance');", "assert(dn['onboarding-speak-status'].classList.contains('ok'), 'mqtt_online speak succeeds');")
                     .replace("assert(dn['onboarding-device-select'].children[0].textContent.includes('語音已連線（遠端推播未就緒）'), 'select separates voice online vs mqtt_online');", "")
                     .replace("sk-valid-good-openai-key-9999", "sk-valid-good-openai-key-8888")
                     .replace("測試 Key", "測試 Key 2"),
                     base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token})],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
                self.assertIn("VANS_R2_E2E_OK", res2.stdout)
                self.assertEqual(len(mqtt_pushes), 1)
                self.assertEqual(mqtt_pushes[0]["devid"], devid)
                self.assertEqual(mqtt_pushes[0]["data"]["value"]["text"], "測試打招呼")
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
