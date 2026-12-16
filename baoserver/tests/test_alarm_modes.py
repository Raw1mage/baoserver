"""Tests for dual-mode alarms (announce vs nag), Taipei DND scheduler, open_mic, and voice/portal ack (T8)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import threading
import unittest

from baoserver.core.config import BaoConfig
from baoserver.edge import h2asr, h2tts, http1, nlu
from baoserver.edge.mqtt_push import build_alarm_push_sequence
from baoserver.portal.alarm_scheduler import AlarmNagScheduler, build_nag_prompt_text, is_in_dnd_window
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.db import PortalDatabase, PortalValidationError, run_migrations
from baoserver.portal.migrations import apply_v12_migration
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-alarm-modes-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _MockBroker:
    def __init__(self, *, online: bool = True) -> None:
        self.online = online
        self.published: list[tuple[str, str, str, dict]] = []

    def is_listening(self) -> bool:
        return True

    def broker_port(self) -> int:
        return 1883

    def is_device_online(self, _devid: str) -> bool:
        return self.online

    def is_device_subscribed(self, _devid: str) -> bool:
        return self.online

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict):
        self.published.append((devid, domain, intent, data))
        return {"message_id": f"m-{len(self.published)}", "qos": 1}


def _make_cfg(td: str) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.public_base_url = "http://192.168.50.12"
    return cfg


class AlarmModesTests(unittest.TestCase):
    def test_tv1_v12_migration_and_box_controls_validation(self) -> None:
        td = _scratch_dir("tv1-v12")
        try:
            db = PortalDatabase(os.path.join(td, "m.db"))
            try:
                self.assertEqual(run_migrations(db), 15)
                apply_v12_migration(db)
                self.assertEqual(run_migrations(db), 15)
                cols = {r["name"] for r in db.fetchall("PRAGMA table_info(box_alarms)")}
                self.assertTrue({"alarm_mode", "nag_interval_s", "nag_max_attempts", "override_dnd"}.issubset(cols))
                tables = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertIn("alarm_nag_state", tables)
            finally:
                db.close()

            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            try:
                owner = rt.auth.create_user("own_v12", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                for bad in (
                    {"alarm_mode": "invalid"},
                    {"alarm_mode": "nag", "nag_interval_s": 14},
                    {"alarm_mode": "nag", "nag_interval_s": 301},
                    {"alarm_mode": "nag", "nag_interval_s": True},
                    {"alarm_mode": "nag", "nag_max_attempts": 0},
                    {"alarm_mode": "nag", "nag_max_attempts": 31},
                    {"alarm_mode": "nag", "override_dnd": "yes"},
                ):
                    with self.assertRaises(PortalValidationError):
                        rt.box_controls.create_alarm(user_id=owner.user_id, devid=devid, time_hhmm="07:30", **bad)

                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:30", repeat_mask="weekdays",
                    label="吃早餐", ringtone_type="tts", ringtone_source="起床啦請确认喝水",
                    alarm_mode="nag", nag_interval_s=30, nag_max_attempts=5, override_dnd=True,
                )
                self.assertEqual((al["alarm_mode"], al["nag_interval_s"], al["nag_max_attempts"], al["override_dnd"]), ("nag", 30, 5, True))
                seq_nag = build_alarm_push_sequence("set_alarm", al)
                self.assertEqual(seq_nag, [])

                seq_to_nag = build_alarm_push_sequence(
                    "modify_alarm", al, prev_ringtone_type="tts", prev_alarm_mode="announce",
                )
                self.assertEqual([(d, i) for d, i, _ in seq_to_nag], [("BizSchedule", "cancelBigMaster"), ("BizSchedule", "delete_alarm")])

                seq_to_ann = build_alarm_push_sequence(
                    "modify_alarm", {**al, "alarm_mode": "announce"}, prev_ringtone_type="tts", prev_alarm_mode="nag",
                )
                self.assertEqual([(d, i) for d, i, _ in seq_to_ann], [("BizSchedule", "cancelBigMaster"), ("BizSchedule", "delete_alarm"), ("BizSchedule", "setBigMaster")])
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv2_tv3_scheduler_taipei_dnd_cap_offline_and_restart_dedup(self) -> None:
        td = _scratch_dir("tv2-sched")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("sched_own", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.settings.update_settings(
                    user_id=owner.user_id, devid=devid,
                    updates={"dnd_config": {"enabled": True, "start_hhmm": "23:00", "end_hhmm": "07:00"}},
                )

                # Create nagging alarm inside overnight DND (06:30 Taipei = 22:30 UTC previous day)
                al_dnd = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="06:30", repeat_mask="daily",
                    label="早起", alarm_mode="nag", nag_interval_s=30, nag_max_attempts=3, override_dnd=False,
                )
                t_0630_utc = datetime(2026, 5, 11, 22, 30, 0, tzinfo=timezone.utc)  # Mon 2026-05-12 06:30 Asia/Taipei
                res_dnd = rt.alarm_scheduler.tick(now_dt=t_0630_utc)
                self.assertEqual(res_dnd["suppressed_dnd"], 1)
                self.assertEqual(broker.published, [])
                st_dnd = rt.db.fetchone("SELECT status FROM alarm_nag_state WHERE alarm_id = ?", (al_dnd["alarm_id"],))
                self.assertEqual(st_dnd["status"], "suppressed_dnd")

                # override_dnd=True bypasses DND and fires cleanly up to cap=3
                al_ov = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="23:30", repeat_mask="daily",
                    label="喝水吃藥", ringtone_type="tts", ringtone_source="請吃藥並确认喝水",
                    alarm_mode="nag", nag_interval_s=30, nag_max_attempts=3, override_dnd=True,
                )
                t0 = datetime(2026, 5, 12, 15, 30, 0, tzinfo=timezone.utc)  # 23:30 Asia/Taipei
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t0)["dispatched"], 1)
                # Same minute & before next_nag_at -> does NOT refire even on fresh scheduler instance (restart dedup)
                sched2 = AlarmNagScheduler(rt)
                self.assertEqual(sched2.tick(now_dt=t0 + timedelta(seconds=10))["dispatched"], 0)
                self.assertEqual(sched2.tick(now_dt=t0 + timedelta(seconds=30))["dispatched"], 1)  # attempt 2
                self.assertEqual(sched2.tick(now_dt=t0 + timedelta(seconds=60))["dispatched"], 1)  # attempt 3
                cap_res = sched2.tick(now_dt=t0 + timedelta(seconds=90))
                self.assertEqual(cap_res["capped"], 1)
                self.assertEqual(len(broker.published), 3)
                st_cap = rt.db.fetchone("SELECT status, attempt_count FROM alarm_nag_state WHERE alarm_id = ?", (al_ov["alarm_id"],))
                self.assertEqual((st_cap["status"], st_cap["attempt_count"]), ("capped", 3))
                # Same minute after cap must stay capped and never refire
                self.assertEqual(sched2.tick(now_dt=t0 + timedelta(seconds=55))["dispatched"], 0)
                # Offline speaker skips cleanly without throwing
                broker.online = False
                al_off = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="08:00", repeat_mask="daily",
                    label="上學", alarm_mode="nag", nag_interval_s=15, nag_max_attempts=2,
                )
                t_0800 = datetime(2026, 5, 12, 0, 0, 0, tzinfo=timezone.utc)  # 08:00 Taipei
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t_0800)["skipped_offline"], 1)
                self.assertEqual(len(broker.published), 3)
                self.assertTrue(is_in_dnd_window({"enabled": True, "start_hhmm": "23:00", "end_hhmm": "07:00"}, datetime(2026, 5, 12, 1, 0)))
                self.assertNotIn("确认", build_nag_prompt_text(al_ov))
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv4_tv5_open_mic_protocol_and_dual_track_pre_llm_ack(self) -> None:
        td = _scratch_dir("tv4-tv5")
        prev_portal = nlu.PORTAL
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            nlu.PORTAL = rt
            try:
                owner = rt.auth.create_user("ack_own", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)

                # Trigger TTS/default nag -> /text-asr/v1 emits answer.type="T" + is_middle_result=1 + is_timeout=1 without "确认"
                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:30", repeat_mask="daily",
                    label="早安打卡", ringtone_type="tts", ringtone_source="該打卡了請确认狀態",
                    alarm_mode="nag", nag_interval_s=30, nag_max_attempts=5,
                )
                t_0730 = datetime(2026, 5, 11, 23, 30, 0, tzinfo=timezone.utc)  # 07:30 Taipei
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t_0730)["dispatched"], 1)
                sent_text = broker.published[-1][3]["value"]["text"]
                self.assertNotIn("确认", sent_text)
                resp = h2tts.text_asr(http1.Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s1", "text": sent_text}).encode(), "", {}))
                ip = json.loads(json.loads(resp.body)["asr_content"]["resource"])
                self.assertEqual(ip["answer"]["type"], "T")
                self.assertEqual((ip.get("is_middle_result"), ip.get("is_timeout")), (1, 1))
                self.assertNotIn("确认", ip["answer"]["text"])

                # Ack previous TTS nag, then YouTube nag sentinel emits answer.type="A" WITHOUT open_mic flags (DD-8a)
                rt.alarm_scheduler.ack_alarm(alarm_id=al["alarm_id"], devid=devid, reason="next_case")
                al_yt = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:35", repeat_mask="daily",
                    ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ", alarm_mode="nag",
                )
                rt.alarm_scheduler.tick(now_dt=datetime(2026, 5, 11, 23, 35, 0, tzinfo=timezone.utc))
                yt_sent = broker.published[-1][3]["value"]["text"]
                resp_yt = h2tts.text_asr(http1.Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s2", "text": yt_sent}).encode(), "", {}))
                ip_yt = json.loads(json.loads(resp_yt.body)["asr_content"]["resource"])
                self.assertEqual((ip_yt["answer"]["type"], ip_yt.get("is_middle_result"), ip_yt.get("is_timeout")), ("A", None, None))
                self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))

                # Track 1: wake ptc=200 immediately acks active nags
                wake_res, _ = h2asr.respond_packets([{"header": {"sid": "sw", "protocol": "200", "deviceid": devid, "idx": -1}, "header_err": None, "audio": b"", "audio_len": 0}])
                self.assertEqual(wake_res["asr_param"]["err_no"], 0)
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))

                # Track 2a: Zero-AI explicit ack works even with ZERO LLM quota
                t_0740 = datetime(2026, 5, 11, 23, 40, 0, tzinfo=timezone.utc)
                rt.box_controls.update_alarm(user_id=owner.user_id, devid=devid, alarm_id=al["alarm_id"], time_hhmm="07:40")
                rt.alarm_scheduler.tick(now_dt=t_0740)
                self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))
                ip_ack, meta_ack = nlu.dispatch_turn(sid="sa1", source="asr", text="知道了！", device_id=devid)
                self.assertEqual(meta_ack["turn_status"], "alarm_nag_ack")
                self.assertIn("已停止提醒", ip_ack["answer"]["text"])
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))

                # Track 2b: normal user command ("現在幾點") silently acks active nag and executes normally
                rt.box_controls.update_alarm(user_id=owner.user_id, devid=devid, alarm_id=al_yt["alarm_id"], time_hhmm="07:45")
                rt.alarm_scheduler.tick(now_dt=datetime(2026, 5, 11, 23, 45, 0, tzinfo=timezone.utc))
                self.assertTrue(rt.alarm_scheduler.has_active_nags(devid))
                ip_cmd, meta_cmd = nlu.dispatch_turn(sid="sa2", source="asr", text="現在幾點", device_id=devid)
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))
                self.assertIn("現在是台灣時間", ip_cmd["answer"]["text"])
                self.assertEqual(meta_cmd["turn_status"], "local_handled")
            finally:
                rt.close()
        finally:
            nlu.PORTAL = prev_portal
            shutil.rmtree(td, ignore_errors=True)

    def test_tv6_tv7_portal_ack_idor_and_box_alarms_nag_ui_e2e(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node required")
        td = _scratch_dir("tv6-ui")
        srv = None
        th = None
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _MockBroker(online=True)
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("ui_own", "StrongPass!123", role="owner")
                other = rt.auth.create_user("ui_other", "StrongPass!123", role="member")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                tok_o, ctx_o = rt.sessions.create_session(owner.user_id)
                tok_x, ctx_x = rt.sessions.create_session(other.user_id)
                router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))

                al = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="09:00", repeat_mask="daily",
                    label="晨會", alarm_mode="nag", nag_interval_s=30, nag_max_attempts=5,
                )
                rt.alarm_scheduler.tick(now_dt=datetime(2026, 5, 12, 1, 0, 0, tzinfo=timezone.utc))

                # IDOR 403, missing alarm 404, GET active_nags
                r_idor = router.handle("POST", f"/api/portal/devices/{devid}/alarms/{al['alarm_id']}/ack", {"Cookie": f"bao_sid={tok_x}", "X-CSRF-Token": ctx_x.csrf_token}, b"{}")
                self.assertEqual(r_idor.status, 403)
                r_404 = router.handle("POST", f"/api/portal/devices/{devid}/alarms/no-such/ack", {"Cookie": f"bao_sid={tok_o}", "X-CSRF-Token": ctx_o.csrf_token}, b"{}")
                self.assertEqual(r_404.status, 404)
                r_get = router.handle("GET", f"/api/portal/devices/{devid}/alarms", {"Cookie": f"bao_sid={tok_o}"})
                self.assertEqual(len(json.loads(r_get.body)["active_nags"]), 1)

                # SSR #panel-tts must contain zero links jumping into section=ai / manage AI keys
                r_set_page = router.handle("GET", "/portal/settings?section=box", {"Cookie": f"bao_sid={tok_o}"})
                self.assertEqual(r_set_page.status, 200)
                set_html = r_set_page.body.decode("utf-8")
                tts_card = set_html[set_html.index('id="panel-tts"'):set_html.index('id="settings-section-ai"')]
                for forbidden_tok in ("管理 AI 金鑰", "前往新增 AI 連線", "#byok-card"):
                    self.assertNotIn(forbidden_tok, tts_card)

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
  for (const fn of ["portal_common.js", "box_alarms_nag_ui.js", "box_alarms.js", "box_timers.js", "box_controls.js"]) {
    new Function(fs.readFileSync(path.join(staticDir, fn), "utf8"))();
  }
  const bc = globalThis.initBoxControls({ apiJson: globalThis.BaoPortalCommon.apiJson, setBanner: globalThis.BaoPortalCommon.setBanner, formatMqttError: globalThis.BaoPortalCommon.formatMqttError, withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy });
  await bc.loadForDevice(devid);
  const ths = findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TH");
  assert(ths.length === 7 && !ths.some((n) => n.textContent.includes("備註")), "7 alarm columns without 備註 header");
  assert(!document.getElementById("alarm-label") && !findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-cell-label")).length, "no alarm-label or .alarm-cell-label inputs rendered");
  const delBtns = findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-del-btn"));
  assert(delBtns.length === 1 && delBtns[0].getAttribute("aria-label") === "刪除鬧鐘" && !delBtns[0].textContent.trim() && findAll(delBtns[0], (c) => c.tagName === "SVG").length === 1, "alarm delete button is SVG trash icon only");
  const stCells = findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-cell-status"));
  assert(stCells.length === 1 && stCells[0].hidden && !stCells[0].textContent.includes("已存"), "no permanent 已存 clutter in action column");
  const brwBtns = findAll(nodes["box-alarms-panel"], (n) => n.getAttribute("data-preview-target") === "browser");
  const spkBtns = findAll(nodes["box-alarms-panel"], (n) => n.getAttribute("data-preview-target") === "speaker");
  assert(brwBtns.length >= 1 && spkBtns.length >= 1, "split browser & speaker preview buttons rendered");
  assert(brwBtns.every((b) => b.textContent.trim() === "網頁" && findAll(b, (c) => c.tagName === "SVG").length === 1 && b.getAttribute("aria-label") === "網頁播放"), "browser preview buttons render 網頁 + SVG");
  assert(spkBtns.every((b) => b.textContent.trim() === "機臺" && findAll(b, (c) => c.tagName === "SVG").length === 1 && b.getAttribute("aria-label") === "機臺播放"), "speaker preview buttons render 機臺 + SVG");
  const nagOpts = findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-nag-opts"));
  assert(nagOpts.length >= 1 && nagOpts[0].children.length === 3, "nag opts has 3 one-item-per-line rows");
  assert(nagOpts[0].children[0].classList.contains("alarm-nag-row") && nagOpts[0].children[0].textContent.includes("間隔") && !nagOpts[0].children[0].textContent.includes("上限"), "line 1 is 間隔 only");
  assert(nagOpts[0].children[1].classList.contains("alarm-nag-row") && nagOpts[0].children[1].textContent.includes("上限") && !nagOpts[0].children[1].textContent.includes("間隔"), "line 2 is 上限 only");
  assert(nagOpts[0].children[2].classList.contains("alarm-nag-dnd") && nagOpts[0].children[2].textContent.includes("略過勿擾"), "line 3 is 略過勿擾 only");
  const banner = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-active-nag-banner")[0];
  assert(banner && !banner.hidden && banner.textContent.includes("催促提醒中"), "active nag banner shown");
  const ackBtn = findAll(banner, (n) => n.classList.contains("alarm-nag-ack-btn"))[0];
  await ackBtn.trigger("click");
  await new Promise((r) => setTimeout(r, 40));
  assert(banner.hidden, "manual ack hid active nag banner");

  // Create a nag alarm from footer inputs with empty label
  const mSel = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-mode")[0];
  const iInp = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-nag-interval")[0];
  const xInp = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-nag-max")[0];
  const dCb = findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-override-dnd")[0];
  mSel.value = "nag"; await mSel.trigger("change");
  iInp.value = "45"; xInp.value = "6"; dCb.checked = true;
  await findAll(nodes["box-alarms-panel"], (n) => n.id === "alarm-create-form")[0].trigger("submit");
  await new Promise((r) => setTimeout(r, 40));
  assert(findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-row")).length === 2, "created second nag alarm row");

  // Empty state renders colspan=7 matching 7 header columns
  globalThis.initBoxAlarms({ alarmsPanel: nodes["box-alarms-panel"], statusEl: nodes["box-controls-status"], apiJson: globalThis.BaoPortalCommon.apiJson, setBanner: globalThis.BaoPortalCommon.setBanner, runBusy: async (_b, _l, fn) => fn(), mapMqttErr: (e) => String(e), formatPushNote: () => "" }).renderAlarms([], []);
  const emptyCell = findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TD" && n.getAttribute("colspan") === "7")[0];
  assert(Boolean(emptyCell), "empty state row uses colspan=7");
  console.log("ALARM_MODES_UI_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
                proc = subprocess.run([node, "-e", driver, base_url, static_dir, json.dumps({"token": tok_o, "csrf": ctx_o.csrf_token}), devid], capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertIn("ALARM_MODES_UI_OK", proc.stdout)
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))
                all_als = rt.box_controls.list_alarms(user_id=owner.user_id, devid=devid)
                created_no_lbl = next(a for a in all_als if a["nag_interval_s"] == 45 and a["nag_max_attempts"] == 6 and a["override_dnd"])
                self.assertEqual(created_no_lbl["label"], "")
                self.assertEqual(build_nag_prompt_text(created_no_lbl), "時間到了，請說知道了關閉提醒。")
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
