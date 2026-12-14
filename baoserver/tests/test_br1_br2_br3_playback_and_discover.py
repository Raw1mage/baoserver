"""Regression tests for BR1 (range_proxy/TTS/BT), BR2 (discover import target & collapsed related), BR3 (truthful dock)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
import uuid

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.edge.http1 import JsonlLog, Request
from baoserver.edge.nlu_transport import ingest_business_status_notification
from baoserver.main import stream_ytlite_video
from baoserver.portal.mqtt_routes import send_device_mqtt_control
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.playlist_ingest import PlaylistIngestResult
from baoserver.providers.media.range_proxy import (
    RangeAudioProxy,
    ResolvedStreamUrl,
    ResolvedUrlCache,
    UpstreamSegmentResponse,
)
from baoserver.providers.media.ytlite import YtliteError

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STATIC_DIR = os.path.join(_REPO_ROOT, "baoserver", "portal", "static")


def _scratch_dir(prefix: str) -> str:
    base = os.path.join(_REPO_ROOT, ".tmp_unittest")
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, f"{prefix}-{uuid.uuid4().hex[:8]}")
    os.makedirs(path, exist_ok=True)
    return path


def _make_seg(status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> UpstreamSegmentResponse:
    pos = [0]

    def _read(n: int = 65536) -> bytes:
        if pos[0] >= len(body):
            return b""
        chunk = body[pos[0] : pos[0] + max(1, n)]
        pos[0] += len(chunk)
        return chunk

    return UpstreamSegmentResponse(status=status, headers=dict(headers or {}), read_fn=_read, close_fn=lambda: None)


class _FakeBroker:
    def __init__(self, *, ready_devids: set[str] | None = None) -> None:
        self.ready_devids = set(ready_devids or ())
        self.pushes: list[dict] = []

    def is_device_online(self, devid: str) -> bool:
        return devid in self.ready_devids

    def is_device_subscribed(self, devid: str) -> bool:
        return devid in self.ready_devids

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        self.pushes.append({"devid": devid, "domain": domain, "intent": intent, "data": data})
        return {"delivered": True, "message_id": f"mid-{len(self.pushes)}"}


class Br1Br2Br3PlaybackAndDiscoverTests(unittest.TestCase):
    def test_br1_range_proxy_invalidates_any_non_200_206_never_poisons_cache_and_logs_error(self) -> None:
        td = _scratch_dir("br1-proxy")
        try:
            log_path = os.path.join(td, "baoserver.jsonl")
            err_path = os.path.join(td, "error.jsonl")
            jlog = JsonlLog(log_path, error_path=err_path)
            try:
                payload = b"AUDIO123" * 64
                resolves = [0]
                statuses: list[int] = []

                def resolve_fn(vid: str) -> ResolvedStreamUrl:
                    resolves[0] += 1
                    return ResolvedStreamUrl(
                        video_id=vid,
                        url=f"https://cdn.example/stream/{resolves[0]}?token=secret123",
                        content_length=len(payload),
                    )

                def open_seg(url: str, s: int | None, e: int | None, _hdrs, _m: str, _t: float) -> UpstreamSegmentResponse:
                    st = statuses.pop(0)
                    if st not in (200, 206):
                        return _make_seg(st, b"err")
                    start = 0 if s is None else s
                    end = len(payload) - 1 if e is None else min(e, len(payload) - 1)
                    return _make_seg(206, payload[start : end + 1], headers={"content-range": f"bytes {start}-{end}/{len(payload)}"})

                cache = ResolvedUrlCache(ttl_s=600)
                proxy = RangeAudioProxy(resolve_fn, open_segment_fn=open_seg, cache=cache, log_fn=jlog.write)

                # 1) Non-403/410 status (HTTP 500) invalidates v1, re-resolves v2, succeeds
                statuses[:] = [500, 206]
                st_ok = proxy.open_audio_stream("vid500ok001", method="GET", range_header="bytes=0-", devid="dev-1", epoch_id=1)
                self.assertEqual(b"".join(st_ok.iter_chunks()), payload)
                self.assertEqual(resolves[0], 2)
                self.assertEqual(cache.stats()["cache_entries"], 1)

                # 2) Persistent 502 invalidates BOTH v3 and v4 so cache is NEVER poisoned for 600s
                statuses[:] = [503, 502]
                with self.assertRaises(YtliteError) as ctx:
                    proxy.open_audio_stream("vid502dead1", method="GET", range_header="bytes=0-", devid="dev-1", epoch_id=2)
                self.assertEqual(ctx.exception.code, "upstream_http_error")
                self.assertEqual(ctx.exception.http_status, 502)
                self.assertEqual(ctx.exception.upstream_status, 502)
                # Next request for same video_id MUST miss cache (not poisoned!)
                statuses[:] = [206]
                st_recover = proxy.open_audio_stream("vid502dead1", method="GET", range_header="bytes=0-", devid="dev-1", epoch_id=3)
                self.assertEqual(b"".join(st_recover.iter_chunks()), payload)
                self.assertEqual(resolves[0], 5)

                # 3) Structured media.stream.error logged to both baoserver.jsonl & error.jsonl without signed URL
                with open(log_path, encoding="utf-8") as fh:
                    main_recs = [json.loads(line) for line in fh if line.strip()]
                with open(err_path, encoding="utf-8") as fh:
                    err_recs = [json.loads(line) for line in fh if line.strip()]
                stream_errs = [r for r in err_recs if r.get("kind") == "media.stream.error"]
                self.assertEqual(len(stream_errs), 1)
                self.assertTrue(any(r.get("kind") == "media.stream.error" for r in main_recs))
                self.assertEqual(stream_errs[0]["video_id"], "vid502dead1")
                self.assertEqual(stream_errs[0]["devid"], "dev-1")
                self.assertEqual(stream_errs[0]["upstream_status"], 502)
                self.assertEqual(stream_errs[0]["error_code"], "upstream_http_error")
                self.assertNotIn("secret123", stream_errs[0]["detail"])
            finally:
                jlog.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_br1_tts_failure_notice_epoch_dedup_and_bluetooth_transition_log(self) -> None:
        td = _scratch_dir("br1-tts-bt")
        try:
            logs: list[dict] = []
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32), log_fn=logs.append)
            devid = "000000000000001"
            broker = _FakeBroker(ready_devids={devid})
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("br1_own", "StrongPass!123", role="owner")
                rt.registry.bind_device(devid, user_id=owner.user_id)
                res = rt.playback_actor.set_queue(devid, [MediaTrack(video_id="jTa47PHwiKo", title="烏龍院")], play_state="playing")
                ep1, tok1 = res.snapshot["epoch_id"], res.token

                class _FailClient:
                    def is_enabled(self) -> bool:
                        return True

                    def open_audio_stream(self, _vid: str, **_kw):
                        raise YtliteError("upstream_http_error", "upstream HTTP 502", http_status=502, upstream_status=502)

                # Simulate 5 rapid HTTP retries from speaker for same (devid, epoch_id) -> exactly 1 TTS notice!
                for _ in range(5):
                    req = Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{tok1}.m4a", {}, {}, b"", "", {})
                    resp = stream_ytlite_video(
                        req,
                        "jTa47PHwiKo",
                        ytlite_client=_FailClient(),
                        devid=devid,
                        epoch_id=ep1,
                        stream_token=tok1,
                        playback_actor=rt.playback_actor,
                        on_stream_error=rt.handle_stream_error,
                        log_fn=logs.append,
                    )
                    self.assertEqual(resp.status, 502)

                tts_pushes = [p for p in broker.pushes if p["domain"] == "BizInverseControl" and p["data"].get("action") == "13"]
                self.assertEqual(len(tts_pushes), 1)
                self.assertIn("無法串流", tts_pushes[0]["data"]["value"]["text"])
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "error")

                # Re-playing bumps epoch -> a fresh failure sends 1 new TTS notice
                res2 = rt.playback_actor.jump_to(devid, 0)
                ep2, tok2 = res2.snapshot["epoch_id"], res2.token
                req2 = Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{tok2}.m4a", {}, {}, b"", "", {})
                stream_ytlite_video(
                    req2,
                    "jTa47PHwiKo",
                    ytlite_client=_FailClient(),
                    devid=devid,
                    epoch_id=ep2,
                    stream_token=tok2,
                    playback_actor=rt.playback_actor,
                    on_stream_error=rt.handle_stream_error,
                    log_fn=logs.append,
                )
                tts_pushes2 = [p for p in broker.pushes if p["domain"] == "BizInverseControl" and p["data"].get("action") == "13"]
                self.assertEqual(len(tts_pushes2), 2)

                # Non-PII bluetooth_connected transitions log only on state transitions
                ingest_business_status_notification(rt, devid, "BizSpeaker.updateStatus", json.dumps([{"intent": "updateStatus", "slots": [{"bluetooth_status": "1"}]}]))
                ingest_business_status_notification(rt, devid, "BizSpeaker.updateStatus", json.dumps([{"intent": "updateStatus", "slots": [{"bluetooth_status": "1"}]}]))
                ingest_business_status_notification(rt, devid, "BizSpeaker.updateStatus", json.dumps([{"intent": "updateStatus", "slots": [{"bluetooth_status": "0"}]}]))
                bt_logs = [e for e in logs if e.get("kind") == "speaker.bluetooth.state"]
                self.assertEqual([(e["prev_bluetooth_connected"], e["bluetooth_connected"]) for e in bt_logs], [(None, True), (True, False)])
                self.assertNotIn("bluetooth_status", bt_logs[0])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_br3_play_from_error_reissues_track_and_external_report_status_cannot_fake_playing(self) -> None:
        td = _scratch_dir("br3-truthful")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            devid = "000000000000001"
            broker = _FakeBroker(ready_devids={devid})
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("br3_own", "StrongPass!123", role="owner")
                rt.registry.bind_device(devid, user_id=owner.user_id)
                tok, ctx = rt.sessions.create_session(owner.user_id)
                hdrs = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}
                router = PortalRouter(rt)

                tracks = [
                    MediaTrack(video_id="jTa47PHwiKo", title="烏龍院成語劇場"),
                    MediaTrack(video_id="th0e1Wv-eyk", title="下一首成語"),
                ]
                r_set = rt.playback_actor.set_queue(devid, tracks, play_state="playing")
                rt.playback_actor.report_stream_error(devid, epoch_id=r_set.snapshot["epoch_id"], error_code="upstream_http_error")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "error")

                # (B1) External reportStatus(action="1") while in error MUST NOT overwrite to playing
                ingest_business_status_notification(
                    rt, devid, "BizInverseControl.reportStatus",
                    json.dumps([{"intent": "reportStatus", "slots": [{"action": "1", "bluetooth_status": "1", "action_vod": {"track": "", "track_id": ""}}]}]),
                )
                snap_after_ext = rt.playback_actor.get_snapshot(devid)
                self.assertEqual(snap_after_ext["media_state"], "error")
                self.assertEqual(snap_after_ext["error_code"], "upstream_http_error")

                # (A1) POST /playback/resume from error MUST re-issue action=13 track URL, NOT bare action=1 play
                r_res = router.handle("POST", f"/api/portal/devices/{devid}/playback/resume", headers=hdrs, body=b"{}")
                self.assertEqual(r_res.status, 200)
                res_obj = json.loads(r_res.body)
                self.assertEqual(res_obj["track"]["video_id"], "jTa47PHwiKo")
                self.assertEqual(broker.pushes[-1]["data"]["action"], "13")
                self.assertIn("/ainirobot/yt/", res_obj["mqtt_push"]["audio_url"])

                # (A2) send_device_mqtt_control(command="play") from error ALSO re-issues track URL
                rt.playback_actor.report_stream_error(devid, epoch_id=res_obj["playback"]["epoch_id"], error_code="upstream_http_error")
                mc_res = send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="play")
                self.assertEqual(broker.pushes[-1]["data"]["action"], "13")
                self.assertIn("/ainirobot/yt/", mc_res["audio_url"])

                # (B2) Stopped state cannot be promoted to playing by external reportStatus(action="1")
                rt.playback_actor.stop(devid, source="test_stop")
                ingest_business_status_notification(
                    rt, devid, "BizInverseControl.reportStatus",
                    json.dumps([{"intent": "reportStatus", "slots": [{"action": "1", "bluetooth_status": "0", "action_vod": {"track": "", "track_id": ""}}]}]),
                )
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "stopped")

                # (B3) Paused state with active Bluetooth & empty action_vod cannot be promoted to playing
                rt.playback_actor.jump_to(devid, 0)
                rt.playback_actor.pause(devid)
                ingest_business_status_notification(
                    rt, devid, "BizInverseControl.reportStatus",
                    json.dumps([{"intent": "reportStatus", "slots": [{"action": "1", "bluetooth_status": "1", "action_vod": {"track": "", "track_id": ""}}]}]),
                )
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "paused")

                # Control: Paused state with bluetooth_status="0" DOES resume to playing
                ingest_business_status_notification(
                    rt, devid, "BizInverseControl.reportStatus",
                    json.dumps([{"intent": "reportStatus", "slots": [{"action": "1", "bluetooth_status": "0"}]}]),
                )
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_br2_import_into_selected_target_playlist_dedup_no_409(self) -> None:
        td = _scratch_dir("br2-import-api")
        try:
            class _FakeIngestor:
                def ingest(self, source: str, **_kw) -> PlaylistIngestResult:
                    del source
                    return PlaylistIngestResult(
                        source_kind="playlist",
                        title="烏龍院成語劇場 [國語版]",
                        tracks=[
                            MediaTrack(video_id="vidExisting1", title="舊歌"),
                            MediaTrack(video_id="vidNewAlpha1", title="新歌 A"),
                            MediaTrack(video_id="vidNewBeta22", title="新歌 B"),
                        ],
                        skipped_duplicates=1,
                    )

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            rt.playlist_ingestor = _FakeIngestor()
            try:
                owner = rt.auth.create_user("br2_own", "StrongPass!123", role="owner")
                tok, ctx = rt.sessions.create_session(owner.user_id)
                hdrs = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}
                router = PortalRouter(rt)

                # Create both the target playlist AND a conflicting playlist matching YouTube title
                target_pl = rt.playlists.create_playlist(owner.user_id, name="我的指定歌單")
                rt.playlists.add_items(owner.user_id, target_pl["playlist_id"], [MediaTrack(video_id="vidExisting1", title="舊歌")])
                rt.playlists.create_playlist(owner.user_id, name="烏龍院成語劇場 [國語版]")
                before_count = len(rt.playlists.list_playlists(owner.user_id))

                r_imp = router.handle(
                    "POST",
                    "/api/portal/media/import",
                    headers=hdrs,
                    body=json.dumps({
                        "source": "https://www.youtube.com/playlist?list=PLwulongyuan01",
                        "playlist_id": target_pl["playlist_id"],
                    }).encode("utf-8"),
                )
                self.assertEqual(r_imp.status, 200)
                obj = json.loads(r_imp.body)
                self.assertEqual(obj["playlist"]["playlist_id"], target_pl["playlist_id"])
                self.assertEqual(obj["playlist"]["name"], "我的指定歌單")
                self.assertEqual(obj["added_count"], 2)
                self.assertEqual(obj["skipped_duplicates"], 2)  # 1 internal + 1 existing
                self.assertEqual(len(rt.playlists.list_playlists(owner.user_id)), before_count)
                self.assertEqual([it["video_id"] for it in obj["playlist"]["items"]], ["vidExisting1", "vidNewAlpha1", "vidNewBeta22"])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_br2_br3_frontend_js_dock_and_discover_ux_contracts(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        driver = r"""
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const staticDir = process.argv[1];

class Cls {
  constructor(el) { this.el = el; }
  _arr() { return String(this.el.className || '').trim().split(/\s+/).filter(Boolean); }
  add(...xs) { const s = new Set(this._arr()); xs.forEach((x) => s.add(x)); this.el.className = [...s].join(' '); }
  remove(...xs) { const r = new Set(xs); this.el.className = this._arr().filter((x) => !r.has(x)).join(' '); }
  toggle(x, f) { if (f === undefined ? !this.contains(x) : f) this.add(x); else this.remove(x); }
  contains(x) { return this._arr().includes(x); }
}
class El {
  constructor(tag, cls) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.className = cls || '';
    this.classList = new Cls(this);
    this.children = [];
    this._attrs = {};
    this._l = {};
    this._text = '';
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.id = '';
  }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  set textContent(v) { this._text = String(v ?? ''); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(c) { if (c && typeof c === 'object') this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._text = ''; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, pred) => { const out = []; (function w(n) { if (!n || typeof n !== 'object') return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(r); return out; };
globalThis.Option = function(l, v) { const o = new El('option'); o.textContent = l; o.value = v; return o; };
const nodes = {
  'global-playback-dock': new El('section'),
  'dock-dev-select': new El('select'),
  'studio-discover-root': new El('div'),
  'media-status': new El('div'),
};
nodes['global-playback-dock'].setAttribute('data-ytlite-entitled', '1');
nodes['dock-dev-select'].appendChild(new globalThis.Option('Cecebao', 'dev-cece'));
nodes['dock-dev-select'].value = 'dev-cece';
globalThis.window = { location: { search: '', pathname: '/portal/media', hash: '#discover' }, addEventListener() {}, dispatchEvent() {}, localStorage: { getItem: () => '', setItem() {}, removeItem() {} } };
globalThis.CustomEvent = function(t, o) { return { type: t, detail: (o && o.detail) || {} }; };
globalThis.document = {
  body: new El('body'),
  createElement: (t) => new El(t),
  createElementNS: (_ns, t) => new El(t),
  getElementById: (id) => nodes[id] || findAll(nodes['global-playback-dock'], (x) => x.id === id)[0] || findAll(nodes['studio-discover-root'], (x) => x.id === id)[0] || null,
  querySelector: () => null,
  querySelectorAll: () => [],
};

// Check strict CSP hygiene across edited static assets (no innerHTML / inline style= / onclick= / external CDN)
for (const fname of ['global_playback_dock.js', 'ytlite_curation.js', 'ytlite_curation_preview.js', 'style_studio.css']) {
  const src = fs.readFileSync(path.join(staticDir, fname), 'utf8');
  assert(!src.includes('innerHTML'), `${fname} must not use innerHTML`);
  assert(!/style\s*=|onclick\s*=|fonts\.googleapis|cdn\.jsdelivr/i.test(src), `${fname} violates same-origin CSP`);
}

for (const fname of ['portal_icons.js', 'global_playback_dock.js', 'ytlite_curation_preview.js', 'ytlite_curation.js']) {
  new Function(fs.readFileSync(path.join(staticDir, fname), 'utf8'))();
}

async function run() {
  // 1) BR3 dock test: Play from error state must call /playback/jump (NOT /playback/resume)
  const dockCalls = [];
  const dock = globalThis.initGlobalPlaybackDock({
    apiJson: async (url, opts) => {
      dockCalls.push({ url, method: (opts && opts.method) || 'GET', body: (opts && opts.body) ? JSON.parse(opts.body) : null });
      if (url === '/api/portal/devices') return { devices: [{ devid: 'dev-cece', nickname: 'Cecebao' }] };
      if (url.endsWith('/mqtt/status')) return { mqtt: { online: true, volume: 5, mic_muted: false, bluetooth_connected: true } };
      if (url.endsWith('/playback')) {
        return {
          devid: 'dev-cece', server_boot_id: 'b1', state_seq: 10,
          playback: {
            devid: 'dev-cece', media_state: 'error', play_state: 'stopped', error_code: 'upstream_http_error',
            current_index: 1, current_track: { video_id: 'v2', title: '烏龍院成語' },
            tracks: [{ video_id: 'v1', title: '第一首' }, { video_id: 'v2', title: '烏龍院成語' }],
          },
        };
      }
      if (url.endsWith('/playback/jump')) {
        return { devid: 'dev-cece', server_boot_id: 'b1', playback: { devid: 'dev-cece', state_seq: 11, media_state: 'playing', play_state: 'playing', current_index: 1, current_track: { video_id: 'v2', title: '烏龍院成語' }, tracks: [{ video_id: 'v1' }, { video_id: 'v2' }] } };
      }
      return { ok: true };
    },
    setBanner: () => {},
    withButtonBusy: async (_b, _l, fn) => fn(),
  });
  await new Promise((r) => setTimeout(r, 30));
  const playBtn = findAll(nodes['global-playback-dock'], (n) => n.id === 'dock-play-btn')[0];
  assert.strictEqual(playBtn.getAttribute('data-tooltip'), '重新播放');
  await playBtn.trigger('click');
  const jumpCall = dockCalls.find((c) => c.url.endsWith('/playback/jump'));
  const resumeCall = dockCalls.find((c) => c.url.endsWith('/playback/resume'));
  assert(Boolean(jumpCall), 'Play from error state must call /playback/jump');
  assert.strictEqual(jumpCall.body.index, 1);
  assert(!resumeCall, 'Play from error state must NOT call /playback/resume');
  assert.strictEqual(dock.getSnapshot().media_state, 'playing');

  // 2) BR2 discover test: 一鍵匯入 honors target dropdown & 相關影片 is collapsed by default
  const importPayloads = [];
  const pls = [
    { playlist_id: 'pl-target', name: '指定目標歌單', item_count: 1 },
    { playlist_id: 'pl-other', name: '其他歌單', item_count: 0 },
  ];
  globalThis.initYtliteCuration({
    rootEl: nodes['studio-discover-root'],
    statusEl: nodes['media-status'],
    apiJson: async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : null;
      if (url === '/api/portal/playlists') return { playlists: pls };
      if (url === '/api/portal/playlists/pl-target') return { playlist: { playlist_id: 'pl-target', name: '指定目標歌單', existing_video_ids: ['vOld'], items: [{ video_id: 'vOld' }] } };
      if (url.startsWith('/api/portal/ytlite/search')) {
        return {
          query: '烏龍院', page: 1, has_more: true,
          playlists: [{ playlist_id: 'PLyt123456', title: '烏龍院成語劇場 [國語版]', author: '烏龍院', video_count: 12 }],
          tracks: [{ video_id: 'vRel1', title: '相關影片一', author: '頻道A', length_seconds: 95 }],
        };
      }
      if (url === '/api/portal/media/import') {
        importPayloads.push(body);
        return { ok: true, playlist: { playlist_id: 'pl-target', name: '指定目標歌單', items: [{ video_id: 'vOld' }, { video_id: 'vNew1' }] }, added_count: 1, skipped_duplicates: 2 };
      }
      return { ok: true };
    },
    setBanner: (el, msg) => { el.textContent = msg; },
    withButtonBusy: async (_b, _l, fn) => fn(),
    getActiveDevid: () => 'dev-cece',
  });
  await new Promise((r) => setTimeout(r, 30));

  const qInp = findAll(nodes['studio-discover-root'], (n) => n.id === 'disc-search-query')[0];
  const sForm = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'FORM')[0];
  qInp.value = '烏龍院';
  await sForm.trigger('submit');
  await new Promise((r) => setTimeout(r, 20));

  // Verify 相關影片 is collapsed/hidden by default
  const relToggle = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-related-toggle')[0];
  const relBody = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-related-body')[0];
  assert(Boolean(relToggle) && relToggle.getAttribute('aria-expanded') === 'false', 'related videos collapsed by default');
  assert(relToggle.textContent.includes('展開相關影片（1 部）'), 'toggle label shows count');
  assert(Boolean(relBody) && relBody.hidden === true && relBody.classList.contains('hidden'), 'related videos body hidden by default');
  await relToggle.trigger('click');
  const relToggleOpen = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-related-toggle')[0];
  const relBodyOpen = findAll(nodes['studio-discover-root'], (n) => n.id === 'cur-related-body')[0];
  assert(relToggleOpen.getAttribute('aria-expanded') === 'true' && relBodyOpen.hidden === false && !relBodyOpen.classList.contains('hidden'), 'clicking toggle expands related videos');

  // Verify 一鍵匯入 sends selected target playlist_id and renders dedup summary banner
  const impBtn = findAll(nodes['studio-discover-root'], (n) => n.tagName === 'BUTTON' && n.textContent === '一鍵匯入')[0];
  assert(Boolean(impBtn), 'one-click import button rendered');
  await impBtn.trigger('click');
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(importPayloads.length, 1);
  assert.strictEqual(importPayloads[0].playlist_id, 'pl-target');
  assert.strictEqual(nodes['media-status'].textContent, '已加入 1 首至「指定目標歌單」（略過 2 首重複）');
  console.log('BR1_BR2_BR3_JS_OK');
}
run().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", driver, _STATIC_DIR], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("BR1_BR2_BR3_JS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
