"""Unit tests for T6: Per-Box UI SSR/static hygiene, Layer 4 settings & slot ownership, alarms/timers CRUD."""
from __future__ import annotations

from html.parser import HTMLParser
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import unittest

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

                # 1. Main view switcher + 4 causal per-box category tabs
                for needle in (
                    'id="portal-main-views"',
                    'id="view-box-settings"',
                    'id="view-vault"',
                    'id="portal-settings-tabs"',
                    'id="panel-zero-ai"',
                    'id="panel-llm"',
                    'id="panel-tts"',
                    'id="panel-mqtt"',
                    'id="clock-24h-wrap"',
                    'id="llm-disabled-notice"',
                    'id="llm-dependent-fields" class="hidden"',
                    'id="tts-local-notice"',
                    'id="tts-slot-group" class="field hidden"',
                    'id="tts-cloud-voice-group" class="field hidden"',
                    'id="mqtt-offline-notice"',
                    'id="mqtt-remote-panel" class="section-gap-sm hidden"',
                    'form="settings-form"',
                    '<form id="settings-form" class="settings-save-bar" novalidate>',
                ):
                    self.assertIn(needle, html_txt)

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
        app_js = os.path.join(static_dir, "app.js")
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
  'llm_provider': makeNode('llm_provider', { value: 'auto' }),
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
  setBanner() {},
  apiJson: async () => ({ slots: [{ slot_id: 'slot-1', provider_kind: 'gemini_ai_studio', label: 'Gem1', default_model: 'gemini-2.5-flash', key_masked: 'AIza...1234' }], settings: { nickname: 'A', llm_slot_id: 'none', tts_provider: 'sherpa_local', tts_slot_id: 'none', zero_ai_controls: { clock: true }, dnd_config: {} } }),
  confirmModal: async () => true,
};
const slice = src.slice(0, src.indexOf('  initModularPanels();')) + '\\n  return { syncAllCausalVisibility };\\n}';
const mod = new Function('globalThis', 'document', slice + '; return initSettingsPage;')(globalThis, globalThis.document);
// Verify direct causal state transitions without async import
const api = new Function('document', 'nodes', 'clockCb', `
  const loadedSlots = [{ slot_id: 'slot-1', provider_kind: 'gemini_ai_studio', label: 'Gem1', default_model: 'gemini-2.5-flash' }];
  ` + src.slice(src.indexOf('function setVisible'), src.indexOf('  function isPresetVoice')).replace(/\\ndocument\\.querySelectorAll\\("[\\s\\S]*?\\}\\);\\n/, '\\n') + `
  const llmSlotEl = document.getElementById('llm_slot_id');
  const ttsProvEl = document.getElementById('tts_provider');
  const ttsSlotEl = document.getElementById('tts_slot_id');
  const llmProviderEl = document.getElementById('llm_provider');
  const byokModelRow = document.getElementById('llm-model-byok-row');
  const byokModelHint = document.getElementById('llm-model-byok-hint');
  const savedCredsByProvider = {};
  const clockCheckbox = clockCb;
  const clock24hWrap = document.getElementById('clock-24h-wrap');
  const llmDisabledNotice = document.getElementById('llm-disabled-notice');
  const llmDependentFields = document.getElementById('llm-dependent-fields');
  const ttsLocalNotice = document.getElementById('tts-local-notice');
  const ttsSlotGroup = document.getElementById('tts-slot-group');
  const ttsSlotRequiredNotice = document.getElementById('tts-slot-required-notice');
  const ttsCloudVoiceGroup = document.getElementById('tts-cloud-voice-group');
  ` + src.slice(src.indexOf('function findSlotById'), src.indexOf('if (clockCheckbox) clockCheckbox.addEventListener')) + `
  function updateByokModelHint() {}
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
        res = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("CAUSAL_JS_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
