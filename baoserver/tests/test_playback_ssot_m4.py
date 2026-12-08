"""Unit & integration tests for M4 persistent resp.stream SSE, queue.clear, and frontend monotonic reducer."""
from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.playback_event_bus import PlaybackEventBus
from baoserver.portal.http_server import serve_portal
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-ssot-m4-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _make_cfg(td: str) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.public_base_url = "http://192.168.50.12"
    cfg.ytlite.enabled = True
    return cfg


class _FakeBroker:
    def __init__(self, *, online: bool = True) -> None:
        self.online = online
        self.subscribed = True
        self.pushes: list[dict] = []

    def is_listening(self) -> bool:
        return True

    def is_device_online(self, devid: str) -> bool:
        return self.online

    def is_device_subscribed(self, devid: str) -> bool:
        return self.online and self.subscribed

    def publish_push_protocol(self, devid: str, *, domain: str = "", intent: str = "", data=None):
        self.pushes.append({"devid": devid, "domain": domain, "intent": intent, "data": data})
        return {"delivered": True, "acked": False, "message_id": f"m4-msg-{len(self.pushes)}", "domain": domain, "intent": intent}


def _read_http_sse_headers(sock: socket.socket) -> tuple[str, dict[str, str], bytearray]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    raw_hdr, _, rest = bytes(buf).partition(b"\r\n\r\n")
    lines = raw_hdr.decode("utf-8", errors="replace").split("\r\n")
    status_line = lines[0] if lines else ""
    hdrs: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, _, v = ln.partition(":")
            hdrs[k.strip().lower()] = v.strip()
    return status_line, hdrs, bytearray(rest)


def _read_sse_frame(sock: socket.socket, buf: bytearray, *, timeout: float = 3.0) -> str:
    deadline = time.monotonic() + timeout
    while b"\n\n" not in buf:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"Timed out waiting for SSE frame; buffer={bytes(buf)!r}")
        sock.settimeout(rem)
        chunk = sock.recv(4096)
        if not chunk:
            raise EOFError("SSE socket closed early")
        buf.extend(chunk)
    frame, _, rest = bytes(buf).partition(b"\n\n")
    buf[:] = rest
    return frame.decode("utf-8")


def _parse_sse_snapshot(frame: str) -> tuple[int, dict]:
    ev_id = -1
    data_obj = {}
    for line in frame.splitlines():
        if line.startswith("id: "):
            ev_id = int(line[4:].strip())
        elif line.startswith("data: "):
            data_obj = json.loads(line[6:])
    return ev_id, data_obj


class PlaybackSsotM4Tests(unittest.TestCase):
    def test_persistent_sse_stream_keepalive_live_push_last_event_id_and_unsubscribe(self) -> None:
        td = _scratch_dir("sse-stream")
        srv = None
        sock = None
        sock2 = None
        rt = None
        try:
            bus = PlaybackEventBus(keepalive_s=0.05)
            rt = PortalRuntime(
                _make_cfg(td),
                master_key=secrets.token_bytes(32),
                playback_event_bus=bus,
                server_boot_id="boot-m4-01",
            )
            broker = _FakeBroker(online=True)
            rt.set_mqtt_broker(broker)
            owner = rt.auth.create_user("sse_owner", "OwnerPass!123", role="owner")
            devid = "dev-sse-m4"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            tok, ctx = rt.sessions.create_session(owner.user_id)
            srv = serve_portal("127.0.0.1", 0, rt)
            port = srv.server_address[1]

            sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            req = (
                f"GET /api/portal/devices/{devid}/playback/events HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Cookie: bao_sid={tok}\r\n\r\n"
            ).encode("utf-8")
            sock.sendall(req)
            status_line, hdrs, buf = _read_http_sse_headers(sock)
            self.assertIn("200", status_line)
            self.assertIn("text/event-stream", hdrs.get("content-type", ""))
            self.assertEqual(hdrs.get("x-accel-buffering"), "no")
            self.assertEqual(hdrs.get("cache-control"), "no-cache")
            self.assertEqual(hdrs.get("connection", "").lower(), "close")

            f0 = _read_sse_frame(sock, buf)
            self.assertIn("event: snapshot", f0)
            id0, p0 = _parse_sse_snapshot(f0)
            self.assertEqual(id0, 0)
            self.assertEqual(p0["server_boot_id"], "boot-m4-01")
            self.assertEqual(p0["state_seq"], 0)
            self.assertEqual(p0["mqtt"]["online"], True)
            self.assertEqual(p0["mqtt"]["subscribed"], True)
            self.assertEqual(p0["active_nags"], [])
            self.assertEqual(bus.subscriber_count(devid), 1)

            # Expect periodic keepalive without closing persistent stream
            ka = _read_sse_frame(sock, buf)
            self.assertEqual(ka, ": keepalive")

            # Live REST mutation pushes over existing persistent SSE connection
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
            try:
                conn.request(
                    "POST",
                    f"/api/portal/devices/{devid}/playback/play",
                    body=json.dumps({"tracks": [{"video_id": "dQw4w9WgXcQ", "title": "Live Push Song"}], "index": 0}),
                    headers={"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"},
                )
                resp_play = conn.getresponse()
                play_data = json.loads(resp_play.read().decode("utf-8"))
                self.assertEqual(resp_play.status, 200)
                play_seq = play_data["playback"]["state_seq"]
                self.assertEqual(play_data["server_boot_id"], "boot-m4-01")

                # Drain any keepalive frames until live push arrives
                f_play = ""
                for _ in range(6):
                    cand = _read_sse_frame(sock, buf)
                    if cand != ": keepalive":
                        f_play = cand
                        break
                self.assertTrue(f_play.startswith("event: snapshot"))
                id1, p1 = _parse_sse_snapshot(f_play)
                self.assertEqual(id1, play_seq)
                self.assertEqual(p1["playback"]["media_state"], "playing")
                self.assertEqual(p1["playback"]["current_track"]["title"], "Live Push Song")

                # MQTT vol_set + mic_mute push live mqtt state over SSE
                conn.request(
                    "POST",
                    f"/api/portal/devices/{devid}/mqtt/control",
                    body=json.dumps({"command": "vol_set", "volume": 8}),
                    headers={"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"},
                )
                r_vol = conn.getresponse()
                r_vol.read()
                self.assertEqual(r_vol.status, 200)

                f_vol = ""
                for _ in range(6):
                    cand = _read_sse_frame(sock, buf)
                    if cand != ": keepalive":
                        f_vol = cand
                        break
                id2, p2 = _parse_sse_snapshot(f_vol)
                self.assertGreater(id2, id1)
                self.assertEqual(p2["mqtt"]["volume"], 8)
            finally:
                conn.close()

            # Last-Event-ID reconnect replays missed snapshots
            sock2 = socket.create_connection(("127.0.0.1", port), timeout=3.0)
            req2 = (
                f"GET /api/portal/devices/{devid}/playback/events HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Cookie: bao_sid={tok}\r\n"
                f"Last-Event-ID: {id1}\r\n\r\n"
            ).encode("utf-8")
            sock2.sendall(req2)
            _sl2, _h2, buf2 = _read_http_sse_headers(sock2)
            f_re = _read_sse_frame(sock2, buf2)
            id_re, p_re = _parse_sse_snapshot(f_re)
            self.assertEqual(id_re, id2)
            self.assertEqual(p_re["mqtt"]["volume"], 8)

            # Closing clients triggers clean unsubscribe() once keepalive writes or server closes
            sock.close()
            sock = None
            sock2.close()
            sock2 = None
            for _ in range(25):
                if bus.subscriber_count(devid) == 0:
                    break
                time.sleep(0.03)
            self.assertEqual(bus.subscriber_count(devid), 0)

            # Optional ?once=1 single-shot compatibility path
            router = PortalRouter(rt)
            r_once = router.handle("GET", f"/api/portal/devices/{devid}/playback/events?once=1", headers={"Cookie": f"bao_sid={tok}"})
            self.assertEqual(r_once.status, 200)
            self.assertIsNone(r_once.stream)
            self.assertIn(b"event: snapshot", r_once.body)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if sock2 is not None:
                try:
                    sock2.close()
                except OSError:
                    pass
            if rt is not None:
                rt.close()
            if srv is not None:
                srv.shutdown()
                srv.server_close()
            shutil.rmtree(td, ignore_errors=True)

    def test_playback_queue_clear_and_actor_routes(self) -> None:
        td = _scratch_dir("queue-clear")
        rt = None
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=secrets.token_bytes(32), server_boot_id="boot-qclear")
            broker = _FakeBroker(online=True)
            rt.set_mqtt_broker(broker)
            owner = rt.auth.create_user("q_owner", "OwnerPass!123", role="owner")
            devid = "dev-qclear"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            tok, ctx = rt.sessions.create_session(owner.user_id)
            hdrs = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}
            router = PortalRouter(rt)

            r_play = router.handle(
                "POST",
                f"/api/portal/devices/{devid}/playback/play",
                headers=hdrs,
                body=json.dumps({
                    "tracks": [
                        {"video_id": "dQw4w9WgXcQ", "title": "Song A"},
                        {"video_id": "jNQXAC9IVRw", "title": "Song B"},
                    ],
                    "index": 0,
                }).encode("utf-8"),
            )
            self.assertEqual(r_play.status, 200)
            seq_play = json.loads(r_play.body)["playback"]["state_seq"]
            self.assertGreater(seq_play, 0)

            r_clr = router.handle(
                "POST",
                f"/api/portal/devices/{devid}/playback/queue",
                headers=hdrs,
                body=b'{"action":"clear"}',
            )
            self.assertEqual(r_clr.status, 200)
            clr_obj = json.loads(r_clr.body)
            self.assertEqual(clr_obj["playback"]["media_state"], "idle")
            self.assertEqual(clr_obj["playback"]["track_count"], 0)
            self.assertEqual(clr_obj["playback"]["tracks"], [])
            self.assertGreater(clr_obj["playback"]["state_seq"], seq_play)
            self.assertTrue(clr_obj["mqtt_push"]["pushed"])
            self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "idle")

            # Clear on already empty queue succeeds idempotently without redundant MQTT pause
            prev_push_cnt = len(broker.pushes)
            r_clr2 = router.handle(
                "POST",
                f"/api/portal/devices/{devid}/playback/queue",
                headers=hdrs,
                body=b'{"action":"clear"}',
            )
            self.assertEqual(r_clr2.status, 200)
            self.assertEqual(json.loads(r_clr2.body)["playback"]["media_state"], "idle")
            self.assertEqual(len(broker.pushes), prev_push_cnt)
        finally:
            if rt is not None:
                rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_frontend_m4_js_monotonic_reducer_badges_no_latches_and_vol_guard(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary required")
        static_dir = os.path.abspath("baoserver/portal/static")
        for fn in ("global_playback_dock.js", "playback_studio.js", "ytlite_curation.js", "media_channels.js", "box_controls.js", "box_alarms.js"):
            with open(os.path.join(static_dir, fn), encoding="utf-8") as fh:
                src = fh.read()
            if fn == "global_playback_dock.js":
                self.assertIsNone(re.search(r"\bplayMap\b", src), "playMap latch must be removed")
            if fn == "box_controls.js":
                self.assertIsNone(re.search(r"\bdevicePlayMap\b", src), "devicePlayMap latch must be removed")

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
      remove: (...xs) => xs.forEach((x) => clsDel(this._cls, x)),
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
function clsDel(set, x) { set.delete(x); }
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };

const nodes = {
  'global-playback-dock': new MockEl('section', 'global-playback-dock'),
  'media-status': new MockEl('div', 'media-status'),
  'studio-playlists-root': new MockEl('div', 'studio-playlists-root'),
  'studio-discover-root': new MockEl('div', 'studio-discover-root'),
  'studio-history-root': new MockEl('div', 'studio-history-root'),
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
nodes['global-playback-dock'].setAttribute('data-ytlite-entitled', '1');

const winListeners = {};
globalThis.window = {
  localStorage: { getItem: () => 'dev1', setItem: () => {} },
  addEventListener: (t, fn) => { (winListeners[t] ||= []).push(fn); },
  dispatchEvent: (ev) => {
    for (const fn of (winListeners[ev.type] || [])) fn(ev);
    return true;
  },
};
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
globalThis.Event = class Event { constructor(type) { this.type = type; } };
globalThis.Option = function(t, v) { const o = new MockEl('option'); o.textContent = t; o.value = v; return o; };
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
  constructor(url) { this.url = url; this.listeners = {}; this.closed = false; createdSources.push(this); }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  close() { this.closed = true; }
  emit(t, dataObj) {
    const raw = typeof dataObj === 'string' ? dataObj : JSON.stringify(dataObj);
    for (const fn of (this.listeners[t] || [])) fn({ data: raw });
  }
};

const apiCalls = [];
let pendingVolResolvers = [];
async function apiJson(url, opts = {}) {
  apiCalls.push({ url, opts });
  if (url === '/api/portal/devices') return { devices: [{ devid: 'dev1', nickname: 'LivingBox' }] };
  if (url === '/api/portal/playlists') return { playlists: [{ playlist_id: 'pl1', name: 'Chill', item_count: 1 }] };
  if (url === '/api/portal/playlists/pl1') return { playlist: { playlist_id: 'pl1', name: 'Chill', items: [{ item_id: 'it1', video_id: 'v1', title: 'Track One', channel_title: 'A', duration_sec: 60 }, { item_id: 'it2', video_id: 'v2', title: 'Track Two', channel_title: 'B', duration_sec: 90 }] } };
  if (url.endsWith('/history?limit=30')) return { items: [] };
  if (url.endsWith('/playback')) return { ok: true, devid: 'dev1', server_boot_id: 'boot1', state_seq: 1, playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 1, media_state: 'idle', play_state: 'stopped', play_mode: 'sequential', tracks: [] } };
  if (url.endsWith('/mqtt/status')) return { ok: true, mqtt: { online: true, subscribed: true, volume: null, mic_muted: false, bluetooth_connected: false, bluetooth_status: '0' } };
  if (url.endsWith('/alarms')) return { ok: true, alarms: [], active_nags: [] };
  if (url.endsWith('/timers')) return { ok: true, timers: [] };
  if (url.endsWith('/playback/play')) {
    const body = JSON.parse(opts.body || '{}');
    if (body.playlist_id === 'pl1') {
      return {
        ok: true, devid: 'dev1', server_boot_id: 'boot1', track: { video_id: 'v1', title: 'Track One' },
        playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 40, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'v1', title: 'Track One' }, tracks: [{ index: 0, video_id: 'v1', title: 'Track One', is_current: true }, { index: 1, video_id: 'v2', title: 'Track Two', is_current: false }] },
      };
    }
    return {
      ok: true, devid: 'dev1', server_boot_id: 'boot1', track: { video_id: 'v1', title: 'Curation Track' },
      playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 20, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'v1', title: 'Curation Track' }, tracks: [{ index: 0, video_id: 'v1', title: 'Curation Track', is_current: true }] },
    };
  }
  if (url.endsWith('/playback/queue')) {
    return { ok: true, devid: 'dev1', server_boot_id: 'boot1', playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 25, media_state: 'idle', play_state: 'stopped', play_mode: 'sequential', current_track: null, tracks: [] } };
  }
  if (url.endsWith('/mqtt/control')) {
    const body = JSON.parse(opts.body || '{}');
    if (body.command === 'vol_set') {
      return new Promise((resolve) => pendingVolResolvers.push({ vol: body.volume, resolve }));
    }
    if (body.command === 'pause') {
      return {
        ok: true, devid: 'dev1',
        delivery: { command: 'pause', server_boot_id: 'boot1', playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 30, media_state: 'paused', play_state: 'paused', play_mode: 'sequential', current_track: { video_id: 'v1', title: 'Curation Track' }, tracks: [{ index: 0, video_id: 'v1', title: 'Curation Track', is_current: true }] } },
      };
    }
    return { ok: true };
  }
  return { ok: true };
}

for (const fn of ['portal_icons.js', 'global_playback_dock.js', 'playback_studio.js', 'ytlite_curation_preview.js', 'ytlite_curation.js', 'media_channels.js', 'box_controls.js', 'box_alarms_nag_ui.js', 'box_alarms.js']) {
  new Function(fs.readFileSync(path.join(staticDir, fn), 'utf8'))();
}

async function main() {
  const dock = globalThis.initGlobalPlaybackDock({ apiJson, setBanner: () => {}, withButtonBusy: (_b, _t, fn) => fn() });
  const boxCtrl = globalThis.initBoxControls({ apiJson, setBanner: () => {}, withButtonBusy: (_b, _t, fn) => fn() });
  const studio = globalThis.initPlaybackStudio({ statusEl: nodes['media-status'], apiJson, setBanner: (el, msg, isErr) => { if (el) { el.textContent = msg || ''; el.className = isErr ? 'status err' : 'status ok'; } }, confirmModal: async () => true, withButtonBusy: (_b, _t, fn) => fn(), getActiveDevid: () => 'dev1' });
  await boxCtrl.loadForDevice('dev1');
  await new Promise((r) => setTimeout(r, 40));

  assert(createdSources.length === 1 && createdSources[0].url === '/api/portal/devices/dev1/playback/events', 'EventSource bound');
  const es = createdSources[0];
  const nowEl = document.getElementById('dock-now-playing');
  const qEl = () => document.getElementById('studio-queue-list');
  const boxPlayBtn = document.getElementById('mqtt-play-toggle-btn');

  // 0. Unknown volume renders "--" instead of fake "50%", and BT badge starts hidden
  const btBadge = document.getElementById('dock-bt-badge');
  assert(document.getElementById('dock-vol-readout-top').textContent === '--', 'dock unknown vol renders --');
  assert(document.getElementById('mqtt-vol-lbl').textContent === '--', 'box_controls unknown vol renders --');
  assert(btBadge && btBadge.hidden === true, 'BT badge hidden when disconnected');

  // 1. State badges across all media_state variants (only playing gets "播放中 · ")
  const baseTracks = [{ index: 0, video_id: 'vA', title: 'Track Alpha', is_current: true }];
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 2,
    mqtt: { online: true, subscribed: true, volume: 6, mic_muted: true, bluetooth_connected: true, bluetooth_status: '1' },
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 2, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: baseTracks[0], tracks: baseTracks },
  });
  assert(nowEl.textContent.startsWith('播放中 · Track Alpha'), 'playing prefix: ' + nowEl.textContent);
  assert(qEl() && qEl().textContent.includes('播放中 · Track Alpha'), 'queue row playing prefix');
  assert(document.getElementById('dock-vol-slider-top').value === '6', 'SSE mqtt volume synced live');
  assert(document.getElementById('dock-mute-btn').getAttribute('aria-pressed') === 'true', 'SSE mqtt mic synced live');
  assert(!btBadge.hidden && btBadge.textContent === 'BT' && btBadge.title.includes('藍牙音訊輸出中'), 'BT badge shown on bluetooth_connected=true');
  assert(boxPlayBtn.getAttribute('data-mqtt-cmd') === 'pause', 'box_controls synced to playing without devicePlayMap');

  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 3,
    mqtt: { online: true, subscribed: true, volume: 6, mic_muted: false, bluetooth_connected: false, bluetooth_status: '0' },
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 3, media_state: 'paused', play_state: 'paused', play_mode: 'sequential', current_track: baseTracks[0], tracks: baseTracks },
  });
  assert(btBadge.hidden === true, 'BT badge hides cleanly on bluetooth_connected=false');
  assert(nowEl.textContent.startsWith('已暫停 · Track Alpha'), 'paused prefix: ' + nowEl.textContent);
  assert(qEl() && !qEl().textContent.includes('播放中 · '), 'paused must NOT show 播放中');
  assert(boxPlayBtn.getAttribute('data-mqtt-cmd') === 'play', 'box_controls shows resume when paused');

  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 4,
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 4, media_state: 'interrupted', play_state: 'paused', interrupt_state: 'wakeup', interrupted_by: 'wakeup', play_mode: 'sequential', current_track: baseTracks[0], tracks: baseTracks },
  });
  assert(nowEl.textContent.includes('已中斷 · ') && nowEl.textContent.includes('語音喚醒中'), 'interrupted reason badge: ' + nowEl.textContent);

  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 5,
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 5, media_state: 'stopped', play_state: 'stopped', play_mode: 'sequential', current_track: baseTracks[0], tracks: baseTracks },
  });
  assert(nowEl.textContent.startsWith('已停止 · Track Alpha'), 'stopped prefix: ' + nowEl.textContent);

  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 6,
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 6, media_state: 'error', play_state: 'stopped', error_code: 'STREAM_502', play_mode: 'sequential', current_track: baseTracks[0], tracks: baseTracks },
  });
  assert(nowEl.textContent.includes('錯誤') && nowEl.textContent.includes('STREAM_502'), 'error badge: ' + nowEl.textContent);

  // 2. Out-of-order stale state_seq <= 6 for same server_boot_id must be rejected strictly
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot1', state_seq: 2,
    playback: { devid: 'dev1', server_boot_id: 'boot1', state_seq: 2, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'stale', title: 'STALE_SHOULD_DROP' }, tracks: [{ index: 0, video_id: 'stale', title: 'STALE_SHOULD_DROP', is_current: true }] },
  });
  assert(!nowEl.textContent.includes('STALE_SHOULD_DROP'), 'out-of-order snapshot dropped');

  // 3. New server_boot_id resets seq cursor cleanly even when state_seq < old seq
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot2', state_seq: 1,
    playback: { devid: 'dev1', server_boot_id: 'boot2', state_seq: 1, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'newb', title: 'After Reboot' }, tracks: [{ index: 0, video_id: 'newb', title: 'After Reboot', is_current: true }] },
  });
  assert(nowEl.textContent.includes('After Reboot'), 'boot id change reset seq cursor');

  // 4. Out-of-order volume commit response (volSeq guard) must NOT overwrite newer slider value
  const volTop = document.getElementById('dock-vol-slider-top');
  volTop.value = '2';
  await volTop.trigger('input');
  await new Promise((r) => setTimeout(r, 190)); // sends req #1 (vol=2)
  volTop.value = '9';
  await volTop.trigger('input');
  await new Promise((r) => setTimeout(r, 190)); // sends req #2 (vol=9)
  assert(pendingVolResolvers.length === 2, '2 volume commits dispatched');
  // Resolve NEWER (#2) first with 9, then STALE (#1) with 2
  pendingVolResolvers[1].resolve({ ok: true, volume: 9 });
  await new Promise((r) => setTimeout(r, 10));
  pendingVolResolvers[0].resolve({ ok: true, volume: 2 });
  await new Promise((r) => setTimeout(r, 10));
  assert(volTop.value === '9', 'stale vol_set response dropped by volSeq guard: got ' + volTop.value);

  // 5. ytlite_curation & media_channels dispatch bao:playback-updated after play
  const curHost = new MockEl('div', 'cur-host');
  const curCtrl = globalThis.initYtliteCuration({ rootEl: curHost, statusEl: nodes['media-status'], apiJson, setBanner: () => {}, getActiveDevid: () => 'dev1' });
  curCtrl.setTracks([{ video_id: 'v1', title: 'Curation Track', author: 'A', length_seconds: 60 }]);
  await new Promise((r) => setTimeout(r, 20));
  const curPlayBtn = findAll(curHost, (n) => n.tagName === 'BUTTON' && ((n.getAttribute('aria-label') || '').includes('播放') || (n.textContent || '').includes('全部連播')))[0];
  assert(Boolean(curPlayBtn), 'curation speaker play button rendered');
  await curPlayBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  assert(nowEl.textContent.includes('Curation Track'), 'ytlite_curation dispatched bao:playback-updated cleanly');

  // 6. clear queue button inside merged 佇列與歌單 invokes queue { action: clear } and sets idle
  const clearBtn = document.getElementById('studio-clear-queue-btn');
  await clearBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  assert(nowEl.textContent === '尚未播放', 'queue.clear reset dock to idle: ' + nowEl.textContent);

  // 7. box_alarms.js preview stop dispatches bao:playback-updated cleanly & keeps browser/speaker separate
  let boxAlarmsDispatched = false;
  window.addEventListener('bao:playback-updated', (ev) => {
    if (ev.detail && ev.detail.playback && ev.detail.playback.state_seq === 30) boxAlarmsDispatched = true;
  });
  await boxCtrl.loadForDevice('dev1');
  const prevBrwBtns = findAll(nodes['box-alarms-panel'], (n) => n.getAttribute && n.getAttribute('data-preview-target') === 'browser');
  const prevSpkBtns = findAll(nodes['box-alarms-panel'], (n) => n.getAttribute && n.getAttribute('data-preview-target') === 'speaker');
  assert(prevBrwBtns.length >= 1 && prevSpkBtns.length >= 1, 'alarm add-row browser & speaker buttons exist');
  const rtSel = document.getElementById('alarm-ringtone-type');
  const ytUrl = document.getElementById('alarm-yt-url');
  rtSel.value = 'youtube';
  await rtSel.trigger('change');
  ytUrl.value = 'dQw4w9WgXcQ';
  // Browser button plays strictly in browser audio without calling speaker preview API
  const callsBeforeBrw = apiCalls.length;
  await prevBrwBtns[0].trigger('click');
  assert(apiCalls.length === callsBeforeBrw, 'browser preview button did not call backend speaker preview API');
  const brwAudio = document.getElementById('alarm-browser-preview-audio');
  assert(brwAudio && String(brwAudio.src || '').includes('/api/portal/media/preview/dQw4w9WgXcQ.m4a'), 'browser preview wired audio src');
  await prevBrwBtns[0].trigger('click');
  // Speaker button triggers speaker preview & stop dispatches bao:playback-updated
  await prevSpkBtns[0].trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  await prevSpkBtns[0].trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  assert(boxAlarmsDispatched, 'box_alarms.js preview stop dispatched bao:playback-updated');

  // 8. playback_studio.js toast auto-clears when playback advances to a different track or stops
  const studioPlayAll = findAll(nodes['studio-playlists-root'], (n) => n.tagName === 'BUTTON' && (n.textContent || '').includes('音箱播放'))[0];
  assert(Boolean(studioPlayAll), 'studio playAll speaker button rendered');
  await studioPlayAll.trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  assert(nodes['media-status'].textContent.includes('已投放「Track One」至音箱'), 'speaker toast displayed: ' + nodes['media-status'].textContent);
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot2', state_seq: 41,
    playback: { devid: 'dev1', server_boot_id: 'boot2', state_seq: 41, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'v1', title: 'Track One' }, tracks: [{ index: 0, video_id: 'v1', title: 'Track One', is_current: true }, { index: 1, video_id: 'v2', title: 'Track Two', is_current: false }] },
  });
  assert(nodes['media-status'].textContent.includes('Track One'), 'same track SSE keeps toast');
  es.emit('snapshot', {
    type: 'snapshot', devid: 'dev1', server_boot_id: 'boot2', state_seq: 42,
    playback: { devid: 'dev1', server_boot_id: 'boot2', state_seq: 42, media_state: 'playing', play_state: 'playing', play_mode: 'sequential', current_track: { video_id: 'v2', title: 'Track Two' }, tracks: [{ index: 0, video_id: 'v1', title: 'Track One', is_current: false }, { index: 1, video_id: 'v2', title: 'Track Two', is_current: true }] },
  });
  assert(nodes['media-status'].textContent === '', 'advancing to Track Two clears stale toast: ' + nodes['media-status'].textContent);

  console.log('M4_FRONTEND_REDUCER_E2E_OK');
}
main().catch((e) => { console.error(e); process.exit(1); });
"""
        res = subprocess.run([node, "-e", driver, static_dir], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("M4_FRONTEND_REDUCER_E2E_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
