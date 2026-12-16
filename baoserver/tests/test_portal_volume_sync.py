"""Regression tests for portal volume scale (0..10), SQLite control persistence, SSE sync, and voice sync."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import threading
from types import SimpleNamespace
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.mapper import ReplyMapper
from baoserver.core.turns import CommandAction, TurnReply, TurnStore
from baoserver.edge import nlu
from baoserver.edge.nlu_dispatch import dispatch_turn_with_state
from baoserver.edge.nlu_transport import ingest_business_status_notification
from baoserver.portal.db import PortalDatabase, apply_v15_migration, run_migrations
from baoserver.portal.db_schema import table_columns
from baoserver.portal.mqtt_routes import send_device_mqtt_control
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-volume-sync-tests", f"{name}-{secrets.token_hex(4)}")
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _ReadyBroker:
    def __init__(self, devid: str) -> None:
        self.devid = devid
        self.pushes: list[tuple[str, str, str, dict]] = []

    def is_listening(self) -> bool:
        return True

    def is_device_online(self, devid: str) -> bool:
        return devid == self.devid

    def is_device_subscribed(self, devid: str) -> bool:
        return devid == self.devid

    def publish_push_protocol(self, devid: str, *, domain: str = "", intent: str = "", data: dict | None = None) -> dict:
        self.pushes.append((devid, domain, intent, dict(data or {})))
        return {"message_id": f"mid-{len(self.pushes)}"}


class _AgentWithVolumeCmd:
    name = "stub_llm_vol"

    def __init__(self, cmd: CommandAction, speak_text: str) -> None:
        self.cmd = cmd
        self.speak_text = speak_text

    def submit(self, req, store):
        tid = req.turn_id
        store.create_pending(req, adapter=self.name)
        store.complete(tid, TurnReply(speak_text=self.speak_text, commands=[self.cmd], session="end_session"))
        return tid


class PortalVolumeSyncTest(unittest.TestCase):
    def test_v15_migration_idempotent_and_persists_control_state_across_restart(self) -> None:
        td = _scratch_dir("persist")
        try:
            db_path = os.path.join(td, "portal.db")
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = db_path
            cfg.portal.allow_insecure_http_dev = True

            rt1 = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt1.auth.create_user("vol_owner", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt1.registry.bind_device(devid, user_id=owner.user_id)
                with rt1.db.transaction():
                    rt1.db.execute("UPDATE devices SET nickname = ? WHERE devid = ?", ("客廳", devid))

                cols = table_columns(rt1.db, "devices")
                self.assertIn("last_volume", cols)
                self.assertIn("mic_muted", cols)

                # Idempotent re-run preserves existing data and columns
                apply_v15_migration(rt1.db)
                self.assertEqual(run_migrations(rt1.db), 15)

                self.assertIsNone(rt1.mqtt_store.get_control_state(devid)["volume"])
                self.assertFalse(rt1.mqtt_store.get_control_state(devid)["mic_muted"])

                rt1.mqtt_store.record_control_state(devid, "vol_set", volume=8)
                rt1.mqtt_store.record_control_state(devid, "vol_down", delta=1)
                rt1.mqtt_store.record_control_state(devid, "mic_mute")

                row = rt1.db.fetchone("SELECT nickname, last_volume, mic_muted FROM devices WHERE devid = ?", (devid,))
                self.assertEqual(row["nickname"], "客廳")
                self.assertEqual(row["last_volume"], 7)
                self.assertEqual(row["mic_muted"], 1)
            finally:
                rt1.close()

            # Simulate service restart with fresh PortalRuntime on the same SQLite DB
            rt2 = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                st = rt2.mqtt_store.get_control_state("000000000000001")
                self.assertEqual(st["volume"], 7)
                self.assertTrue(st["mic_muted"])
                # Relative vol_up after restart works against hydrated volume
                st_up = rt2.mqtt_store.record_control_state("000000000000001", "vol_up", delta=2)
                self.assertEqual(st_up["volume"], 9)

                # Real Xiaobao updateStatus carries english_domain='BizSpeaker', domain='', intent='updateStatus'
                raw_upd = json.dumps([
                    {
                        "english_domain": "BizSpeaker",
                        "domain": "",
                        "intent": "updateStatus",
                        "slots": [{"action": "0", "volume": "6", "mic_status": "0", "bluetooth_status": "0"}],
                    }
                ])
                bi = nlu.business_label("音箱", raw_upd)
                self.assertEqual(bi, "BizSpeaker.updateStatus")
                ingest_business_status_notification(rt2, "000000000000001", bi, raw_upd)
                self.assertEqual(rt2.mqtt_store.get_control_state("000000000000001")["volume"], 6)
                self.assertEqual(
                    rt2.db.fetchone("SELECT last_volume FROM devices WHERE devid = ?", ("000000000000001",))["last_volume"],
                    6,
                )
            finally:
                rt2.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_mqtt_control_response_includes_full_mqtt_summary_and_state_seq(self) -> None:
        td = _scratch_dir("ctrl-resp")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), server_boot_id="boot-vsync")
            try:
                owner = rt.auth.create_user("ctrl_owner", "StrongPass!123", role="owner")
                devid = "dev-ctrl-01"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.set_mqtt_broker(_ReadyBroker(devid))
                tok, ctx = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt)

                resp = router.handle(
                    "POST",
                    f"/api/portal/devices/{devid}/mqtt/control",
                    headers={"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"},
                    body=json.dumps({"command": "vol_set", "volume": 6}).encode("utf-8"),
                )
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.body)
                deliv = body["delivery"]
                self.assertEqual(deliv["volume"], 6)
                self.assertFalse(deliv["mic_muted"])
                self.assertEqual(deliv["mqtt"]["volume"], 6)
                self.assertFalse(deliv["mqtt"]["mic_muted"])
                self.assertTrue(deliv["mqtt"]["online"])
                self.assertEqual(deliv["state_seq"], deliv["playback"]["state_seq"])

                # Direct helper also carries mqtt summary
                direct = send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="mic_mute")
                self.assertTrue(direct["mqtt"]["mic_muted"])
                self.assertEqual(direct["mqtt"]["volume"], 6)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_voice_volume_commands_sync_immediately_to_mqtt_store_and_sse(self) -> None:
        td = _scratch_dir("voice-sync")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), server_boot_id="boot-voice")
            try:
                owner = rt.auth.create_user("voice_owner", "StrongPass!123", role="owner")
                devid = "dev-voice-01"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                slot = rt.credentials.save_credential(
                    user_id=owner.user_id,
                    provider_id="gemini_ai_studio",
                    label="stub",
                    api_key="test-key-0001",
                    default_model="gemini-2.5-flash",
                )
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid=devid,
                    updates={"llm_provider": "gemini_ai_studio", "llm_slot_id": slot.slot_id},
                )

                events: list[dict] = []
                stop_ev = threading.Event()
                got_vol_4 = threading.Event()
                got_vol_10 = threading.Event()
                got_vol_0 = threading.Event()
                got_vol_7 = threading.Event()

                def _consume() -> None:
                    for chunk in rt.playback_event_bus.subscribe(devid, stop_event=stop_ev, keepalive_s=0.05):
                        for line in chunk.decode("utf-8", errors="ignore").splitlines():
                            if not line.startswith("data: "):
                                continue
                            obj = json.loads(line[6:])
                            events.append(obj)
                            v = (obj.get("mqtt") or {}).get("volume")
                            if v == 4:
                                got_vol_4.set()
                            elif v == 10:
                                got_vol_10.set()
                            elif v == 0:
                                got_vol_0.set()
                            elif v == 7:
                                got_vol_7.set()

                th = threading.Thread(target=_consume, daemon=True)
                th.start()
                try:
                    state_zero = SimpleNamespace(
                        DEVICE_ID=devid,
                        PORTAL=rt,
                        MEDIA_QUEUE=rt.media_queue,
                        TURN_STORE=TurnStore(),
                        CONVERSATION=None,
                        AGENT=None,
                        MAPPER=ReplyMapper(),
                        HOOK=None,
                        DEVICE_LOCALE="zh-TW",
                        AGENT_DEADLINE_MS=2000,
                        HOLD_LINE_TEXT="請稍候",
                    )
                    # 1) Zero-AI volume_set -> 4
                    dispatch_turn_with_state(state_zero, sid="s1", source="asr", text="音量調到4", device_id=devid)
                    self.assertEqual(rt.mqtt_store.get_control_state(devid)["volume"], 4)
                    self.assertTrue(got_vol_4.wait(timeout=2.0), f"expected SSE volume=4: {events}")

                    # 2) Zero-AI volume_max -> 10
                    dispatch_turn_with_state(state_zero, sid="s2", source="asr", text="音量調到最大", device_id=devid)
                    self.assertEqual(rt.mqtt_store.get_control_state(devid)["volume"], 10)
                    self.assertTrue(got_vol_10.wait(timeout=2.0), f"expected SSE volume=10: {events}")

                    # 3) Zero-AI volume_min -> 0
                    dispatch_turn_with_state(state_zero, sid="s3", source="asr", text="音量調到最小", device_id=devid)
                    self.assertEqual(rt.mqtt_store.get_control_state(devid)["volume"], 0)
                    self.assertTrue(got_vol_0.wait(timeout=2.0), f"expected SSE volume=0: {events}")

                    # 4) Agent/LLM tool command volume_set -> 7
                    state_agent = SimpleNamespace(
                        **{**state_zero.__dict__, "AGENT": _AgentWithVolumeCmd(CommandAction("volume_set", 7), "音量調到七")}
                    )
                    _ip4, meta4 = dispatch_turn_with_state(state_agent, sid="s4", source="asr", text="請幫我把說話和音樂聲量調整得清楚一點大概七左右", device_id=devid)
                    self.assertEqual(meta4["turn_status"], "completed")
                    self.assertEqual(rt.mqtt_store.get_control_state(devid)["volume"], 7)
                    self.assertTrue(got_vol_7.wait(timeout=2.0), f"expected SSE volume=7: {events}")
                finally:
                    stop_ev.set()
                    th.join(timeout=2.0)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_frontend_volume_scale_delivery_reading_seq_and_inflight_guards(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node runtime unavailable")
        static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "portal", "static"))
        driver = r"""
const fs = require('fs');
const path = require('path');
const staticDir = process.argv[1];
const assert = (c, m) => { if (!c) throw new Error('ASSERT_FAIL: ' + m); };

class MockEl {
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
  removeEventListener() {}
  focus() {}
  contains(t) { return this.children.includes(t); }
  querySelector() { return null; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };

const nodes = {
  'global-playback-dock': new MockEl('section', 'global-playback-dock'),
  'box-controls-status': new MockEl('div', 'box-controls-status'),
  'box-alarms-panel': new MockEl('div', 'box-alarms-panel'),
  'box-timers-panel': new MockEl('div', 'box-timers-panel'),
  'mqtt-remote-panel': new MockEl('div', 'mqtt-remote-panel'),
  'mqtt-offline-notice': new MockEl('div', 'mqtt-offline-notice'),
  'mqtt-online-badge': new MockEl('span', 'mqtt-online-badge'),
  'mqtt-status-meta': new MockEl('div', 'mqtt-status-meta'),
  'mqtt-remote-status': new MockEl('div', 'mqtt-remote-status'),
  'dnd-sync-hint': new MockEl('div', 'dnd-sync-hint'),
};

const winListeners = {};
globalThis.window = {
  localStorage: { getItem: () => 'dev1', setItem: () => {} },
  addEventListener: (t, fn) => { (winListeners[t] ||= []).push(fn); },
  dispatchEvent: (ev) => { for (const fn of (winListeners[ev.type] || [])) fn(ev); return true; },
};
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.Event = class Event { constructor(type) { this.type = type; } };
globalThis.document = {
  body: new MockEl('body'),
  createElement: (t) => new MockEl(t),
  createElementNS: (_ns, t) => new MockEl(t),
  createTextNode: (t) => { const n = new MockEl('#text'); n.textContent = t; return n; },
  getElementById: (id) => {
    if (nodes[id]) return nodes[id];
    for (const r of Object.values(nodes)) {
      const hit = findAll(r, (x) => x.id === id)[0];
      if (hit) return hit;
    }
    return null;
  },
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {},
  removeEventListener: () => {},
};

const createdSources = [];
globalThis.EventSource = class MockEventSource {
  constructor(url) { this.url = url; this.listeners = {}; createdSources.push(this); }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  close() {}
  emit(t, obj) { const raw = JSON.stringify(obj); for (const fn of (this.listeners[t] || [])) fn({ data: raw }); }
};

let pendingCtrl = [];
const ctrlCalls = [];
async function apiJson(url, opts = {}) {
  if (url === '/api/portal/devices') return { devices: [{ devid: 'dev1', nickname: 'LivingBox' }] };
  if (url.endsWith('/playback')) return { ok: true, devid: 'dev1', server_boot_id: 'b1', state_seq: 1, playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 1, media_state: 'idle', play_state: 'stopped', tracks: [] } };
  if (url.endsWith('/mqtt/status')) return { ok: true, mqtt: { online: true, subscribed: true, volume: null, mic_muted: false } };
  if (url.endsWith('/alarms')) return { ok: true, alarms: [], active_nags: [] };
  if (url.endsWith('/timers')) return { ok: true, timers: [] };
  if (url.endsWith('/mqtt/control')) {
    const body = JSON.parse(opts.body || '{}');
    ctrlCalls.push(body);
    return new Promise((resolve) => pendingCtrl.push({ body, resolve }));
  }
  return { ok: true };
}

for (const fn of ['portal_icons.js', 'global_playback_dock.js', 'box_controls.js']) {
  new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
}

async function main() {
  globalThis.initGlobalPlaybackDock({ apiJson, setBanner: () => {}, withButtonBusy: (_b, _t, fn) => fn() });
  const boxCtrl = globalThis.initBoxControls({ apiJson, setBanner: () => {}, withButtonBusy: (_b, _t, fn) => fn() });
  await boxCtrl.loadForDevice('dev1');
  await new Promise((r) => setTimeout(r, 30));

  const es = createdSources[0];
  const dockSlider = document.getElementById('dock-vol-slider-top');
  const dockLbl = document.getElementById('dock-vol-readout-top');
  const boxSlider = document.getElementById('mqtt-vol-slider');
  const boxLbl = document.getElementById('mqtt-vol-lbl');
  const boxUp = document.getElementById('mqtt-vol-up-btn');

  // 1. Unknown volume: clicking up arrow must NOT fabricate 5 + 1 = 6/10
  assert(boxLbl.textContent === '--' && dockLbl.textContent === '--', 'initial unknown volume renders --');
  const upProm = boxUp.trigger('click');
  await new Promise((r) => setTimeout(r, 10));
  assert(boxLbl.textContent === '--', 'unknown vol_up must not fabricate 6/10 while waiting: ' + boxLbl.textContent);
  assert(pendingCtrl.length === 1 && pendingCtrl[0].body.command === 'vol_up', 'vol_up dispatched');
  pendingCtrl.shift().resolve({ ok: true, devid: 'dev1', delivery: { command: 'vol_up', volume: null, mic_muted: false } });
  await upProm;
  assert(boxLbl.textContent === '--', 'unknown vol_up with null server volume stays --: ' + boxLbl.textContent);

  // 2. Partial playback-only delivery (without mqtt) must NOT bump seqMap and drop SSE snapshot at same state_seq
  dockSlider.value = '7';
  await dockSlider.trigger('input');
  await new Promise((r) => setTimeout(r, 190));
  assert(pendingCtrl.length === 1 && pendingCtrl[0].body.command === 'vol_set' && pendingCtrl[0].body.volume === 7, 'dock dispatched vol_set=7');

  // While vol_set=7 is in flight, a stale reportStatus SSE with volume=3 must NOT snap slider backward
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'b1', state_seq: 5,
    mqtt: { online: true, subscribed: true, volume: 3, mic_muted: false },
    playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 5, media_state: 'idle', play_state: 'stopped', tracks: [] },
  });
  assert(dockSlider.value === '7' && dockLbl.textContent === '7/10', 'inFlightVol blocked stale SSE volume=3 bounce: ' + dockLbl.textContent);

  // Resolve vol_set=7 with nested res.delivery.volume + playback at state_seq=10 (no mqtt field to test seqMap guard)
  pendingCtrl.shift().resolve({
    ok: true, devid: 'dev1',
    delivery: { command: 'vol_set', volume: 7, mic_muted: true, server_boot_id: 'b1', playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 10, media_state: 'idle', play_state: 'stopped', tracks: [] } },
  });
  await new Promise((r) => setTimeout(r, 15));
  assert(dockLbl.textContent === '7/10', 'dock read res.delivery.volume=7 and rendered 7/10: ' + dockLbl.textContent);
  assert(document.getElementById('dock-mute-btn').getAttribute('aria-pressed') === 'true', 'dock read res.delivery.mic_muted=true');

  // Now SSE snapshot at state_seq=10 arrives WITH mqtt.volume=8 -> MUST NOT be dropped!
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'b1', state_seq: 10,
    mqtt: { online: true, subscribed: true, volume: 8, mic_muted: false },
    playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 10, media_state: 'idle', play_state: 'stopped', tracks: [] },
  });
  assert(dockLbl.textContent === '8/10' && boxLbl.textContent === '8/10', 'SSE at state_seq=10 was NOT dropped and synced both sliders to 8/10');
  assert(!dockLbl.textContent.includes('%') && !boxLbl.textContent.includes('%'), 'readouts use 0..10 scale without %');

  // 3. box_controls: input throttle fires vol_set=4 -> trailing change with same value 4 must NOT double-fire
  const beforeBoxCount = ctrlCalls.length;
  boxSlider.value = '4';
  await boxSlider.trigger('input');
  assert(boxLbl.textContent === '4/10', 'box input rendered 4/10');
  await new Promise((r) => setTimeout(r, 200));
  assert(ctrlCalls.length === beforeBoxCount + 1, 'throttle fired 1 vol_set');
  assert(pendingCtrl.length === 1 && pendingCtrl[0].body.volume === 4, 'pending vol_set=4');

  // Stale SSE arrives while box_controls vol_set=4 is in flight -> must not snap boxSlider back to 8
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'b1', state_seq: 11,
    mqtt: { online: true, subscribed: true, volume: 8, mic_muted: false },
    playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 11, media_state: 'idle', play_state: 'stopped', tracks: [] },
  });
  assert(boxSlider.value === '4' && boxLbl.textContent === '4/10', 'box_controls inFlightVol blocked stale SSE bounce');

  // Trailing change while lastSentVol === 4 must NOT fire duplicate vol_set
  await boxSlider.trigger('change');
  assert(ctrlCalls.length === beforeBoxCount + 1, 'trailing change skipped duplicate vol_set when lastSentVol===4');

  // Resolve box_controls vol_set=4 with full delivery.mqtt envelope -> syncs dock too!
  pendingCtrl.shift().resolve({
    ok: true, devid: 'dev1',
    delivery: {
      command: 'vol_set', volume: 4, mic_muted: false, server_boot_id: 'b1', state_seq: 12,
      mqtt: { online: true, subscribed: true, volume: 4, mic_muted: false },
      playback: { devid: 'dev1', server_boot_id: 'b1', state_seq: 12, media_state: 'idle', play_state: 'stopped', tracks: [] },
    },
  });
  await new Promise((r) => setTimeout(r, 15));
  assert(dockLbl.textContent === '4/10' && boxLbl.textContent === '4/10', 'box_controls delivery.mqtt synced dock to 4/10 immediately');

  console.log('PORTAL_VOLUME_SYNC_E2E_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
        res = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("PORTAL_VOLUME_SYNC_E2E_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
