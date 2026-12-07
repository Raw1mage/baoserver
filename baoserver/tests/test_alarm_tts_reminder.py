"""Tests for scheduled TTS voice broadcast alarms (IMP-alarm-tts-reminder / T1-T4)."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import struct
import subprocess
import threading
import time
import unittest

from baoserver import main as bao_main
from baoserver.core.config import BaoConfig
from baoserver.edge import h2tts, http1
from baoserver.edge.mqtt_push import build_alarm_push_sequence
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.db import PortalValidationError
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.speech import synthesize_tone_pcm
from baoserver.providers.tts import TtsProviderError


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-alarm-tts-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _MockTts:
    name = "mock_tts"
    sample_rate = 16000

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.fail = False

    def synthesize(self, text: str, policy: dict[str, Any] | None = None) -> bytes:
        p = dict(policy or {})
        self.calls.append((text, str(p.get("_voice") or ""), p.get("_speed")))
        if self.fail:
            raise TtsProviderError("synth_err", "simulated tts error", provider="mock_tts")
        return synthesize_tone_pcm()[0]


class _MockBroker:
    def __init__(self, *, online: bool = True) -> None:
        self.online = online
        self.published: list[tuple[str, str, str, dict[str, Any]]] = []

    def is_listening(self) -> bool:
        return True

    def broker_port(self) -> int:
        return 1883

    def is_device_online(self, _devid: str) -> bool:
        return self.online

    def is_device_subscribed(self, _devid: str) -> bool:
        return self.online

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict[str, Any]):
        self.published.append((devid, domain, intent, data))
        return {"message_id": f"m-{len(self.published)}", "qos": 1}


def _read_media_resp(resp) -> bytes:
    try:
        if getattr(resp, "stream", None) is not None:
            return b"".join(resp.stream)
        return bytes(resp.body or b"")
    finally:
        if callable(getattr(resp, "on_close", None)):
            resp.on_close()


def _make_cfg(td: str) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.public_base_url = "http://192.168.50.12"
    return cfg


class AlarmTtsReminderTest(unittest.TestCase):
    def test_t1_crud_validation_and_set_big_master_sequence(self) -> None:
        td = _scratch_dir("t1-crud")
        try:
            tts = _MockTts()
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32), tts_provider=tts)
            try:
                user = rt.auth.create_user("tts_u1", "StrongPass!123", role="owner")
                rt.registry.bind_device("000000000000001", user_id=user.user_id)

                with self.assertRaises(PortalValidationError):
                    rt.box_controls.create_alarm(user_id=user.user_id, devid="000000000000001", time_hhmm="07:30", ringtone_type="tts", ringtone_source="   ")
                with self.assertRaises(PortalValidationError):
                    rt.box_controls.create_alarm(user_id=user.user_id, devid="000000000000001", time_hhmm="07:30", ringtone_type="tts", ringtone_source="字" * 201)

                msg = "早上八點了，記得吃\n早餐與\t帶傘！"
                created = rt.box_controls.create_alarm(
                    user_id=user.user_id, devid="000000000000001", time_hhmm="08:00",
                    repeat_mask="daily", label="早安", ringtone_type="tts", ringtone_source=msg,
                )
                self.assertEqual(created["ringtone_type"], "tts")
                self.assertEqual(created["ringtone_source"], "早上八點了，記得吃 早餐與 帶傘！")
                self.assertEqual(created["ringtone_title"], created["ringtone_source"][:36])

                now_utc = datetime(2026, 5, 10, 0, 0, tzinfo=timezone.utc)
                seq = build_alarm_push_sequence("set_alarm", created, now_dt=now_utc)
                self.assertEqual([(d, i) for d, i, _ in seq], [("BizSchedule", "cancelBigMaster"), ("BizSchedule", "delete_alarm"), ("BizSchedule", "setBigMaster")])
                self.assertEqual(seq[2][2]["soundUrl"], f"http://192.168.50.12/ainirobot/alarm/{created['alarm_id']}.m4a")

                seq_to_def = build_alarm_push_sequence("modify_alarm", {**created, "ringtone_type": "default"}, prev_ringtone_type="tts", now_dt=now_utc)
                self.assertEqual([(d, i) for d, i, _ in seq_to_def], [("BizSchedule", "cancelBigMaster"), ("BizSchedule", "delete_alarm"), ("BizSchedule", "set_alarm")])

                seq_del = build_alarm_push_sequence("delete_alarm", created, prev_ringtone_type="tts", now_dt=now_utc)
                self.assertEqual([(d, i) for d, i, _ in seq_del], [("BizSchedule", "cancelBigMaster"), ("BizSchedule", "delete_alarm")])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_t2_faststart_cache_hash_invalidation_range_and_chime_fallback(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg required for M4A faststart test")
        td = _scratch_dir("t2-cache")
        prev_rt = bao_main.PORTAL_RUNTIME
        try:
            tts = _MockTts()
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32), tts_provider=tts)
            bao_main.PORTAL_RUNTIME = rt
            try:
                owner = rt.auth.create_user("tts_u2", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="09:15",
                    ringtone_type="tts", ringtone_source="九點十五分，準備喝水伸展！",
                )
                # Poll briefly for background pre-render completion
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and not rt.alarm_tts_cache.is_cached(al):
                    time.sleep(0.05)
                self.assertTrue(rt.alarm_tts_cache.is_cached(al))
                first_path = rt.alarm_tts_cache.cache_path(al)
                with open(first_path, "rb") as fh:
                    m4a = fh.read()
                self.assertEqual(m4a[4:8], b"ftyp")
                self.assertLess(m4a.find(b"moov"), m4a.find(b"mdat"), "ffmpeg must place moov before mdat (+faststart)")

                # Serving over /ainirobot/alarm/{id}.m4a supports 200, 206, 416 without extra TTS calls
                calls_before = len(tts.calls)
                path = f"/ainirobot/alarm/{al['alarm_id']}.m4a"
                r200 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", path, {}, {}, b"", "", {}))
                b200 = _read_media_resp(r200)
                self.assertEqual(r200.status, 200)
                self.assertEqual(r200.ctype, "audio/mp4")
                self.assertEqual(b200, m4a)
                r206 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", path, {}, {}, b"", "", {"Range": "bytes=0-31"}))
                b206 = _read_media_resp(r206)
                self.assertEqual(r206.status, 206)
                self.assertEqual(len(b206), 32)
                r416 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", path, {}, {}, b"", "", {"Range": f"bytes={len(m4a)+5}-"}))
                _read_media_resp(r416)
                self.assertEqual(r416.status, 416)
                self.assertEqual(len(tts.calls), calls_before)

                # Changing device voice invalidates hash -> pulls re-synthesize & clean old file
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"tts_voice": "Puck"})
                second_path = rt.alarm_tts_cache.cache_path(al)
                self.assertNotEqual(first_path, second_path)
                r_re = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", path, {}, {}, b"", "", {}))
                self.assertEqual(r_re.status, 200)
                _read_media_resp(r_re)
                self.assertTrue(os.path.isfile(second_path))
                self.assertFalse(os.path.exists(first_path))

                # Synthesis error on uncached text falls back to WAV chime cleanly
                al_bad = rt.box_controls.create_alarm(user_id=owner.user_id, devid=devid, time_hhmm="10:00", ringtone_type="default")
                tts.fail = True
                rt.box_controls.update_alarm(user_id=owner.user_id, devid=devid, alarm_id=al_bad["alarm_id"], ringtone_type="tts", ringtone_source="不會失敗的備援")
                r_fb = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", f"/ainirobot/alarm/{al_bad['alarm_id']}.m4a", {}, {}, b"", "", {}))
                self.assertEqual(r_fb.status, 200)
                self.assertEqual(r_fb.ctype, "audio/wav")
                self.assertTrue(_read_media_resp(r_fb).startswith(b"RIFF"))

                # Switching back to default or deleting cleans up stale M4A files
                rt.box_controls.update_alarm(user_id=owner.user_id, devid=devid, alarm_id=al["alarm_id"], ringtone_type="default", ringtone_source="", ringtone_title="")
                self.assertFalse(os.path.exists(second_path))
            finally:
                rt.close()
        finally:
            bao_main.PORTAL_RUNTIME = prev_rt
            shutil.rmtree(td, ignore_errors=True)

    def test_t3_tts_preview_ringtone_and_box_alarms_ui(self) -> None:
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg required for TTS preview test")
        node = shutil.which("node")
        if not node:
            self.skipTest("node required for box_alarms UI test")
        td = _scratch_dir("t3-ui")
        prev_rt = bao_main.PORTAL_RUNTIME
        try:
            tts = _MockTts()
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32), tts_provider=tts)
            bao_main.PORTAL_RUNTIME = rt
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("tts_u3", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                tok, ctx = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))
                hdrs = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}

                # Backend API validation & 502 error handling on TTS failure
                r_empty = router.handle("POST", f"/api/portal/devices/{devid}/alarms/preview-ringtone", headers=hdrs, body=json.dumps({"ringtone_type": "tts", "ringtone_source": " "}).encode())
                self.assertEqual(r_empty.status, 400)
                tts.fail = True
                r_err = router.handle("POST", f"/api/portal/devices/{devid}/alarms/preview-ringtone", headers=hdrs, body=json.dumps({"ringtone_type": "tts", "ringtone_source": "測驗語音"}).encode())
                self.assertEqual(r_err.status, 502)
                tts.fail = False

                # Browser-only TTS preview endpoint: auth, IDOR 403, WAV bytes, and zero MQTT pushes
                other = rt.auth.create_user("tts_other", "OtherPass!123", role="member")
                tok_oth, _ = rt.sessions.create_session(other.user_id)
                r_unauth = router.handle("GET", f"/api/portal/devices/{devid}/alarms/browser-tts-preview?text=早安")
                self.assertEqual(r_unauth.status, 401)
                r_idor = router.handle("GET", f"/api/portal/devices/{devid}/alarms/browser-tts-preview?text=早安", headers={"Cookie": f"bao_sid={tok_oth}"})
                self.assertEqual(r_idor.status, 403)
                r_brw_ok = router.handle("GET", f"/api/portal/devices/{devid}/alarms/browser-tts-preview?text=記得喝水", headers={"Cookie": f"bao_sid={tok}"})
                self.assertEqual(r_brw_ok.status, 200)
                self.assertIn("audio/wav", r_brw_ok.content_type)
                self.assertEqual(r_brw_ok.headers.get("Accept-Ranges"), "bytes")
                self.assertTrue(r_brw_ok.body.startswith(b"RIFF"))
                r_brw_rng = router.handle("GET", f"/api/portal/devices/{devid}/alarms/browser-tts-preview?text=記得喝水", headers={"Cookie": f"bao_sid={tok}", "Range": "bytes=0-15"})
                self.assertEqual(r_brw_rng.status, 206)
                self.assertEqual(r_brw_rng.body, r_brw_ok.body[:16])
                self.assertTrue((r_brw_rng.headers.get("Content-Range") or "").startswith("bytes 0-15/"))
                r_brw_head = router.handle("HEAD", f"/api/portal/devices/{devid}/alarms/browser-tts-preview?text=記得喝水", headers={"Cookie": f"bao_sid={tok}"})
                self.assertEqual(r_brw_head.status, 200)
                self.assertEqual(r_brw_head.body, b"")
                self.assertEqual(len(broker.published), 0)

                # CSS desktop fit-to-width check (no desktop inner horizontal scrollbar)
                with open(os.path.abspath("baoserver/portal/static/style_studio.css"), encoding="utf-8") as fh:
                    studio_css = fh.read()
                self.assertIn(".alarm-sheet-wrap { overflow-x: visible; box-shadow: none; }", studio_css)
                self.assertIn(".alarm-sheet { width: 100%; }", studio_css)
                self.assertIn("@media (max-width: 959px)", studio_css)

                # HTTP server for Node JS E2E
                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, *_a): pass
                    def _run(self, m: str) -> None:
                        ln = int(self.headers.get("Content-Length") or "0")
                        b = self.rfile.read(ln) if ln > 0 else b""
                        resp = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                        self.send_response(resp.status)
                        self.send_header("Content-Type", resp.content_type)
                        self.send_header("Content-Length", str(len(resp.body)))
                        self.end_headers()
                        if resp.body:
                            self.wfile.write(resp.body)
                    def do_GET(self): self._run("GET")
                    def do_POST(self): self._run("POST")
                    def do_PATCH(self): self._run("PATCH")
                    def do_DELETE(self): self._run("DELETE")

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    base_url = f"http://127.0.0.1:{srv.server_address[1]}"
                    static_dir = os.path.abspath("baoserver/portal/static")
                    driver = r"""
const fs = require("fs"), path = require("path");
const [baseUrl, staticDir, authRaw, devid] = process.argv.slice(1);
const auth = JSON.parse(authRaw);
const assert = (c, m) => { if (!c) throw new Error("ASSERT_FAIL: " + m); };
class El {
  constructor(tag, id = "") {
    this.tagName = String(tag).toUpperCase(); this.id = id; this.children = []; this._l = {}; this._attrs = {};
    this._text = ""; this.value = ""; this.checked = false; this.disabled = false; this.hidden = false; this.className = "";
    this.classList = {
      add: (...cs) => { for (const c of cs) if (!this.className.split(/\s+/).includes(c)) this.className = (this.className + " " + c).trim(); },
      remove: (...cs) => { this.className = this.className.split(/\s+/).filter((x) => x && !cs.includes(x)).join(" "); },
      contains: (c) => this.className.split(/\s+/).includes(c),
    };
  }
  get textContent() { return this.children.length ? this._text + this.children.map((c) => c.textContent).join(" ") : this._text; }
  set textContent(v) { this._text = String(v ?? ""); }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  appendChild(c) { if (c && typeof c === "object") this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._text = ""; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
const findAll = (r, p) => { const o = []; (function w(n) { if (!n || typeof n !== "object") return; if (p(n)) o.push(n); (n.children || []).forEach(w); })(r); return o; };
const nodes = { "box-controls-status": new El("div", "box-controls-status"), "box-alarms-panel": new El("div", "box-alarms-panel"), "box-timers-panel": new El("div", "box-timers-panel"), "dnd-form": new El("form", "dnd-form") };
globalThis.document = {
  body: new El("body"), createElement: (t) => new El(t), createElementNS: (_ns, t) => new El(t),
  createTextNode: (t) => Object.assign(new El("#text"), { textContent: String(t || "") }),
  getElementById: (id) => nodes[id] || findAll(nodes["box-alarms-panel"], (x) => x.id === id)[0] || null,
  querySelector: (s) => (s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null),
};
globalThis.Option = function(l, v) { const o = new El("option"); o.textContent = l; o.value = v; return o; };
globalThis.window = { location: { href: baseUrl + "/portal/settings" } };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => rf(String(u).startsWith("http") ? u : baseUrl + u, { ...opts, headers: { ...(opts.headers || {}), Cookie: "bao_sid=" + auth.token } });
(async () => {
  for (const fn of ["portal_common.js", "box_alarms.js", "box_timers.js", "box_controls.js"]) {
    new Function(fs.readFileSync(path.join(staticDir, fn), "utf8"))();
  }
  const bc = globalThis.initBoxControls({ apiJson: globalThis.BaoPortalCommon.apiJson, setBanner: globalThis.BaoPortalCommon.setBanner, formatMqttError: globalThis.BaoPortalCommon.formatMqttError, withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy });
  await bc.loadForDevice(devid);
  const addRtype = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-ringtone-type")[0];
  assert(addRtype.children.some((o) => o.value === "tts" && o.textContent.includes("合成語音提醒")), "ringtone select includes tts option");
  const addUrl = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-yt-url")[0];
  const addPrev = findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TR" && n.classList.contains("alarm-add-row"))[0];
  const addBrwBtn = findAll(addPrev, (n) => n.getAttribute("data-preview-target") === "browser")[0];
  const addBtn = findAll(addPrev, (n) => n.getAttribute("data-preview-target") === "speaker")[0];
  addRtype.value = "tts";
  await addRtype.trigger("change");
  assert(addUrl.maxLength === 200 && addUrl.placeholder.includes("1–200"), "tts placeholder and maxLength=200 configured");
  assert(!addBtn.disabled && !addBtn.classList.contains("hidden") && !addBrwBtn.disabled && !addBrwBtn.classList.contains("hidden"), "browser & speaker preview buttons revealed on tts");
  assert(addBtn.textContent.trim() === "機臺" && findAll(addBtn, (c) => c.tagName === "SVG").length === 1 && addBtn.getAttribute("aria-label") === "機臺播放", "tts speaker preview button labeled 機臺");
  assert(addBrwBtn.textContent.trim() === "網頁" && findAll(addBrwBtn, (c) => c.tagName === "SVG").length === 1 && addBrwBtn.getAttribute("aria-label") === "網頁播放", "tts browser preview button labeled 網頁");
  addUrl.value = "記得吃早餐！";
  // Clicking 網頁 plays TTS strictly in browser without triggering speaker MQTT push
  await addBrwBtn.trigger("click");
  const brwAudio = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-browser-preview-audio")[0];
  assert(addBrwBtn.getAttribute("aria-pressed") === "true" && brwAudio && brwAudio.src.includes("/alarms/browser-tts-preview"), "browser TTS preview sets browser audio URL");
  await addBrwBtn.trigger("click");
  assert(addBrwBtn.getAttribute("aria-pressed") === "false", "second click stops browser TTS preview");
  // Clicking 機臺 triggers speaker MQTT preview & stop
  await addBtn.trigger("click");
  assert(addBtn.getAttribute("aria-pressed") === "true" && addBtn.textContent.trim() === "停播" && addBtn.getAttribute("aria-label") === "停止機臺播放", "tts preview enters stop state");
  await addBtn.trigger("click");
  assert(addBtn.getAttribute("aria-pressed") === "false" && addBtn.textContent.trim() === "機臺" && addBtn.getAttribute("aria-label") === "機臺播放", "second click stops preview cleanly");
  const addForm = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-create-form")[0];
  await addForm.trigger("submit");
  assert(nodes["box-controls-status"].textContent.includes("已新增鬧鐘"), "submitting form creates tts alarm");
  assert(findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TR" && n.classList.contains("alarm-row")).length === 1, "rendered created tts alarm row");
  console.log("ALARM_TTS_UI_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
                    proc = subprocess.run([node, "-e", driver, base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token}), devid], capture_output=True, text=True, check=False)
                    self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                    self.assertIn("ALARM_TTS_UI_OK", proc.stdout)
                    # Broker saw tts preview push, pause command, and bigmaster sync
                    self.assertGreaterEqual(len(broker.published), 3)
                    sentinel = broker.published[0][3]["value"]["text"]
                    self.assertTrue(sentinel.startswith(h2tts.YT_PREVIEW_SENTINEL_PREFIX))
                    prev_url, _, _ = h2tts._consume_pending_yt_preview(sentinel)
                    prev_path = prev_url[prev_url.index("/ainirobot/alarm_tts_preview/"):]
                    r_p = bao_main.alarm_tts_preview_proxy(http1.Request("media", "127.0.0.1", "GET", prev_path, {}, {}, b"", "", {}))
                    self.assertEqual(r_p.status, 200)
                    self.assertEqual(r_p.ctype, "audio/mp4")
                    self.assertTrue(_read_media_resp(r_p)[4:8] == b"ftyp")
                finally:
                    srv.shutdown()
                    srv.server_close()
                    th.join(timeout=2.0)
            finally:
                rt.close()
        finally:
            bao_main.PORTAL_RUNTIME = prev_rt
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
