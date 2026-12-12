"""Offline tests for v9 schema, YouTube alarm ringtones (setBigMaster + audio endpoint), and silent YT start."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import unittest

from baoserver.agent.ytlite_tool import YtliteTurnPolicy, execute_play_audio_program
from baoserver.core.config import BaoConfig, YtliteConfig
from baoserver.core.mapper import ReplyMapper
from baoserver.core.media_queue import MediaQueueManager
from baoserver.edge import h2tts, http1, nlu
from baoserver.edge.mqtt_broker import (
    build_alarm_push_sequence,
    build_bigmaster_alarm_push,
    build_push_protocol_envelope,
)
import baoserver.main as bao_main
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.box_controls import parse_youtube_alarm_video_id
from baoserver.portal.db import PortalDatabase, PortalValidationError, run_migrations
from baoserver.portal.mqtt_routes import resync_device_alarms_on_ready
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.ytlite import MediaTrack, YtliteError


class _FakeStreamHandle:
    def __init__(self, payload: bytes, *, status: int = 200, content_type: str = "audio/mp4"):
        self.payload = payload
        self.status = status
        self.content_type = content_type
        self.content_length = len(payload)
        self.closed = False

    def response_headers(self) -> dict[str, str]:
        return {"Accept-Ranges": "bytes"}

    def iter_chunks(self, chunk_size: int = 4096):
        for i in range(0, len(self.payload), chunk_size):
            yield self.payload[i : i + chunk_size]

    def close(self) -> None:
        self.closed = True


class AlarmRingtoneAndSilentYtTest(unittest.TestCase):
    def test_v9_migration_adds_ringtone_columns_and_resets_announce_track_title(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "v8.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                    INSERT INTO schema_migrations VALUES (1,'t'),(2,'t'),(3,'t'),(4,'t'),(5,'t'),(6,'t'),(7,'t'),(8,'t');
                    CREATE TABLE users (
                        user_id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'owner', host_quota_entitled INTEGER NOT NULL DEFAULT 0,
                        ytlite_entitled INTEGER NOT NULL DEFAULT 1, disabled INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                    );
                    INSERT INTO users VALUES ('u1','own','h','owner',1,1,0,'t','t');
                    CREATE TABLE devices (
                        devid TEXT PRIMARY KEY, owner_user_id TEXT NULL, nickname TEXT NOT NULL DEFAULT '',
                        legacy_mode INTEGER NOT NULL DEFAULT 0, bound_at TEXT NOT NULL DEFAULT ''
                    );
                    INSERT INTO devices VALUES ('000000000000001','u1','',0,'t');
                    CREATE TABLE box_alarms (
                        alarm_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, devid TEXT NOT NULL,
                        time_hhmm TEXT NOT NULL, repeat_mask TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '',
                        enabled INTEGER NOT NULL DEFAULT 1, synced_at TEXT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                    );
                    INSERT INTO box_alarms VALUES ('old-a1','u1','000000000000001','07:00','','早起',1,NULL,'t','t');
                    CREATE TABLE ytlite_settings (
                        settings_key TEXT PRIMARY KEY, overrides_json TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL
                    );
                    INSERT INTO ytlite_settings VALUES ('default', '{"announce_track_title": true, "search_limit": 8}', 't', 'u1');
                    """
                )
                conn.commit()
            finally:
                conn.close()

            db = PortalDatabase(db_path)
            try:
                self.assertEqual(run_migrations(db), 14)
                self.assertEqual(run_migrations(db), 14)
                cols = {r["name"] for r in db.fetchall("PRAGMA table_info(box_alarms)")}
                self.assertTrue({"ringtone_type", "ringtone_source", "ringtone_title"}.issubset(cols))
                al = db.fetchone("SELECT ringtone_type, ringtone_source, ringtone_title FROM box_alarms WHERE alarm_id = 'old-a1'")
                self.assertEqual((al["ringtone_type"], al["ringtone_source"], al["ringtone_title"]), ("default", "", ""))
                yt = json.loads(db.fetchone("SELECT overrides_json FROM ytlite_settings WHERE settings_key = 'default'")["overrides_json"])
                self.assertIs(yt["announce_track_title"], False)
                self.assertEqual(yt["search_limit"], 8)
            finally:
                db.close()

    def test_youtube_url_parsing_validation_and_alarm_crud(self):
        for raw, exp in (
            ("dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12", "dQw4w9WgXcQ"),
            ("https://youtu.be/dQw4w9WgXcQ?si=abc", "dQw4w9WgXcQ"),
            ("https://m.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://youtube.com/live/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ):
            self.assertEqual(parse_youtube_alarm_video_id(raw), exp)

        for bad in ("", "https://evil.example/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=short", "not-a-video\nid"):
            with self.assertRaises(PortalValidationError):
                parse_youtube_alarm_video_id(bad)

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                u = rt.auth.create_user("own_ring", "OwnPass!123", role="owner")
                rt.registry.bind_device("000000000000001", user_id=u.user_id)
                al = rt.box_controls.create_alarm(
                    user_id=u.user_id,
                    devid="000000000000001",
                    time_hhmm="07:30",
                    repeat_mask="weekdays",
                    label="音樂鬧鐘",
                    ringtone_type="youtube",
                    ringtone_source="https://youtu.be/dQw4w9WgXcQ",
                    ringtone_title="晨間鋼琴",
                )
                self.assertEqual(al["ringtone_type"], "youtube")
                self.assertEqual(al["ringtone_video_id"], "dQw4w9WgXcQ")
                self.assertEqual(al["ringtone_source"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
                self.assertEqual(al["ringtone_title"], "晨間鋼琴")

                # Switching back to default clears stale YouTube source/title cleanly
                al2 = rt.box_controls.update_alarm(
                    user_id=u.user_id,
                    devid="000000000000001",
                    alarm_id=al["alarm_id"],
                    ringtone_type="default",
                )
                self.assertEqual(al2["ringtone_type"], "default")
                self.assertEqual(al2["ringtone_source"], "")
                self.assertEqual(al2["ringtone_video_id"], "")
                self.assertEqual(al2["ringtone_title"], "")
            finally:
                rt.close()

    def test_bigmaster_mqtt_envelopes_dual_cleanup_and_reboot_resync(self):
        # 2026-12-05 10:00 Taipei = 2026-12-05 02:00 UTC
        now_utc = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
        one_shot_past = {"alarm_id": "aid-1", "time_hhmm": "08:00", "repeat_mask": "", "ringtone_type": "youtube", "enabled": True}
        dom, intent, data = build_bigmaster_alarm_push(one_shot_past, public_base_url="http://192.168.50.12", now_dt=now_utc)
        self.assertEqual((dom, intent), ("BizSchedule", "setBigMaster"))
        self.assertIsInstance(data["alarmId"], int)
        self.assertEqual(data["soundUrl"], "http://192.168.50.12/ainirobot/alarm/aid-1.m4a")
        self.assertEqual(
            data["intentTime"],
            {"superType": 1, "subType": 0, "dateYear": 2026, "dateMonth": 12, "dateDay": 6, "dateHour": 8, "dateMinute": 0, "dateSecond": 0},
        )
        env = build_push_protocol_envelope(domain=dom, intent=intent, data=data)
        self.assertEqual(env["english_domain"], "BizSchedule")

        daily_al = {"alarm_id": "aid-2", "time_hhmm": "06:45", "repeat_mask": "daily", "ringtone_type": "youtube", "enabled": True}
        _, _, d_daily = build_bigmaster_alarm_push(daily_al, now_dt=now_utc)
        self.assertEqual((d_daily["intentTime"]["superType"], d_daily["intentTime"]["subType"]), (3, 3))

        wd_al = {"alarm_id": "aid-3", "time_hhmm": "07:15", "repeat_mask": "weekdays", "ringtone_type": "youtube", "enabled": True}
        _, _, d_wd = build_bigmaster_alarm_push(wd_al, now_dt=now_utc)
        self.assertEqual((d_wd["intentTime"]["superType"], d_wd["intentTime"]["subType"]), (3, 4))
        self.assertEqual(d_wd["intentTime"]["loopDates"], [{"loopWeek": "1,2,3,4,5", "loopHour": 7, "loopMinute": 15, "loopSecond": 0}])

        # Dual cleanup sequence before setBigMaster / switch back to default / delete
        seq_set = build_alarm_push_sequence("set_alarm", wd_al, now_dt=now_utc)
        self.assertEqual([x[1] for x in seq_set], ["cancelBigMaster", "delete_alarm", "setBigMaster"])
        seq_switch = build_alarm_push_sequence("modify_alarm", {**wd_al, "ringtone_type": "default"}, prev_ringtone_type="youtube", now_dt=now_utc)
        self.assertEqual([x[1] for x in seq_switch], ["cancelBigMaster", "delete_alarm", "set_alarm"])
        seq_del = build_alarm_push_sequence("delete_alarm", wd_al, prev_ringtone_type="youtube", now_dt=now_utc)
        self.assertEqual([x[1] for x in seq_del], ["cancelBigMaster", "delete_alarm"])

        # Reboot resync helper pushes enabled alarms over broker
        class _FakeBroker:
            def __init__(self):
                self.published = []
            def is_device_online(self, _d): return True
            def is_device_subscribed(self, _d): return True
            def publish_push_protocol(self, devid, *, domain, intent, data):
                self.published.append((devid, domain, intent, data))
                return {"message_id": f"m-{len(self.published)}"}

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                u = rt.auth.create_user("own_sync", "SyncPass!123", role="owner")
                rt.registry.bind_device("000000000000001", user_id=u.user_id)
                rt.box_controls.create_alarm(
                    user_id=u.user_id, devid="000000000000001", time_hhmm="07:00",
                    ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ",
                )
                rt.box_controls.create_alarm(user_id=u.user_id, devid="000000000000001", time_hhmm="08:00", enabled=False)
                fb = _FakeBroker()
                rt.set_mqtt_broker(fb)
                cnt = resync_device_alarms_on_ready(rt, "000000000000001")
                self.assertEqual(cnt, 3)
                self.assertEqual([x[2] for x in fb.published], ["cancelBigMaster", "delete_alarm", "setBigMaster"])
            finally:
                rt.close()

    def test_alarm_audio_endpoint_head_get_range_and_chime_fallback(self):
        orig_rt, orig_cli, orig_coord = bao_main.PORTAL_RUNTIME, bao_main.YTLITE_CLIENT, bao_main.YTLITE_COORDINATOR
        m4a_sample = b"\x00\x00\x00\x20ftypM4A " + b"Z" * 2048

        class _MockClient:
            def __init__(self, fail: bool = False):
                self.fail = fail
            def is_enabled(self): return True
            def open_audio_stream(self, video_id, *, method="GET", range_header=None):
                if self.fail:
                    raise YtliteError("extract_failed", f"blocked {video_id}", http_status=502)
                if range_header == "bytes=0-99":
                    return _FakeStreamHandle(m4a_sample[:100], status=206)
                return _FakeStreamHandle(m4a_sample, status=200)

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                u = rt.auth.create_user("own_aud", "AudPass!123", role="owner")
                rt.registry.bind_device("000000000000001", user_id=u.user_id)
                al_def = rt.box_controls.create_alarm(user_id=u.user_id, devid="000000000000001", time_hhmm="06:00")
                al_yt = rt.box_controls.create_alarm(
                    user_id=u.user_id, devid="000000000000001", time_hhmm="07:00",
                    ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ",
                )
                bao_main.PORTAL_RUNTIME = rt
                bao_main.YTLITE_COORDINATOR = None
                bao_main.YTLITE_CLIENT = _MockClient(fail=False)

                # Default ringtone & missing alarm -> 404
                r404 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", f"/ainirobot/alarm/{al_def['alarm_id']}.m4a", {}, {}, b"", "", {}))
                self.assertEqual(r404.status, 404)

                # Healthy upstream -> HEAD / GET 200 / GET 206
                p_yt = f"/ainirobot/alarm/{al_yt['alarm_id']}.m4a"
                r_head = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "HEAD", p_yt, {}, {}, b"", "", {}))
                self.assertEqual(r_head.status, 200)
                self.assertEqual(r_head.content_length, len(m4a_sample))
                self.assertEqual(r_head.headers.get("Accept-Ranges"), "bytes")

                r_206 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", p_yt, {}, {}, b"", "", {"Range": "bytes=0-99"}))
                self.assertEqual(r_206.status, 206)
                self.assertEqual(b"".join(r_206.stream), m4a_sample[:100])

                # Upstream failure -> audible RIFF/WAV chime fallback supporting HEAD / GET / 206 Range
                bao_main.YTLITE_CLIENT = _MockClient(fail=True)
                r_fb_head = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "HEAD", p_yt, {}, {}, b"", "", {}))
                self.assertEqual(r_fb_head.status, 200)
                self.assertEqual(r_fb_head.ctype, "audio/wav")
                self.assertEqual(r_fb_head.headers.get("Accept-Ranges"), "bytes")
                self.assertGreater(r_fb_head.content_length, 1000)

                r_fb_get = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", p_yt, {}, {}, b"", "", {}))
                self.assertEqual(r_fb_get.status, 200)
                self.assertTrue(r_fb_get.body.startswith(b"RIFF"))
                self.assertEqual(len(r_fb_get.body), r_fb_head.content_length)

                r_fb_206 = bao_main.alarm_ringtone_proxy(http1.Request("media", "127.0.0.1", "GET", p_yt, {}, {}, b"", "", {"Range": "bytes=0-63"}))
                self.assertEqual(r_fb_206.status, 206)
                self.assertEqual(r_fb_206.content_length, 64)
                self.assertEqual(r_fb_206.body, r_fb_get.body[:64])
            finally:
                bao_main.PORTAL_RUNTIME, bao_main.YTLITE_CLIENT, bao_main.YTLITE_COORDINATOR = orig_rt, orig_cli, orig_coord
                rt.close()

    def test_silent_youtube_playback_default_and_opt_in_announce(self):
        self.assertFalse(YtliteConfig().announce_track_title)
        self.assertFalse(YtliteTurnPolicy(enabled=True, access_allowed=True).announce_track_title)

        class _FakeCli:
            def search(self, q, **_kw):
                return [MediaTrack(video_id="dQw4w9WgXcQ", title=f"Track:{q}")]

        mq = MediaQueueManager()
        rep_silent = execute_play_audio_program(
            {"query": "鋼琴"},
            device_id="dev1",
            policy=YtliteTurnPolicy(enabled=True, access_allowed=True),
            ytlite_client=_FakeCli(),
            media_queue=mq,
        )
        self.assertEqual(rep_silent.speak_text, "")
        mapped_silent = ReplyMapper().map_with_meta(rep_silent, sid="s1").intent_protocol
        self.assertEqual(mapped_silent["answer"]["type"], "A")
        self.assertEqual(mapped_silent["answer"]["text"], "")
        self.assertFalse(mapped_silent["answer"]["needHistoryReport"])

        rep_ann = execute_play_audio_program(
            {"query": "鋼琴"},
            device_id="dev1",
            policy=YtliteTurnPolicy(enabled=True, access_allowed=True, announce_track_title=True),
            ytlite_client=_FakeCli(),
            media_queue=mq,
        )
        self.assertEqual(rep_ann.speak_text, "為您播放Track:鋼琴")
        mapped_ann = ReplyMapper().map_with_meta(rep_ann, sid="s2").intent_protocol
        self.assertEqual(mapped_ann["answer"]["type"], "TA")

    def test_alarm_preview_token_h2tts_sentinel_and_preflight_route(self):
        # 1) MediaQueueManager.issue_preview_token preserves existing device queue & validates video_id
        mq = MediaQueueManager()
        with self.assertRaises(ValueError):
            mq.issue_preview_token("not-valid-vid")
        _, q_tok, _ = mq.set_queue("000000000000001", [MediaTrack(video_id="existing001", title="Existing Track")])
        prev_tok = mq.issue_preview_token("dQw4w9WgXcQ", ttl_s=300.0)
        self.assertNotEqual(prev_tok, q_tok)
        self.assertEqual(mq.resolve_token(prev_tok), "dQw4w9WgXcQ")
        cur_track, cur_tok, _ = mq.current_track("000000000000001")
        self.assertEqual(cur_track.video_id, "existing001")
        self.assertEqual(cur_tok, q_tok)

        # 2) h2tts.text_asr handles registered sentinel cleanly & rejects expired sentinel without hitting LLM hook
        orig_hook = nlu.HOOK
        hook_calls: list[str] = []

        class _GuardHook:
            def handle(self, utt):
                hook_calls.append(getattr(utt, "text", ""))
                return {"kind": "speak", "text": "unexpected"}

        nlu.HOOK = _GuardHook()
        try:
            exp_req = http1.Request(
                "tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {},
                json.dumps({"sid": "s_exp", "text": "__bao_yt_preview__:expired_nonce"}).encode(), "", {},
            )
            r_exp = h2tts.text_asr(exp_req)
            self.assertEqual(exp_req.note["reply_kind"], "yt_preview_expired")
            self.assertEqual(len(hook_calls), 0)
            ip_exp = json.loads(json.loads(r_exp.body)["asr_content"]["resource"])
            self.assertNotIn("answer", ip_exp)

            # 3) Route pre-flight probe, offline guard, failure 502 (no MQTT push), and success round-trip
            class _PreviewYtlite:
                enabled = True
                def __init__(self):
                    self.fail_mode = ""
                    self.last_handle = None
                def configure_runtime(self, **_kw): return None
                def is_enabled(self): return self.enabled
                def open_audio_stream(self, vid, *, method="GET", range_header=None):
                    if self.fail_mode == "err":
                        raise YtliteError("extract_failed", f"blocked {vid}", http_status=502)
                    if self.fail_mode == "bad_status":
                        self.last_handle = _FakeStreamHandle(b"", status=503)
                        return self.last_handle
                    self.last_handle = _FakeStreamHandle(b"ftypM4A" + b"x" * 128, status=206)
                    return self.last_handle

            class _Broker:
                def __init__(self, online=True):
                    self.online = online
                    self.published = []
                def is_listening(self): return True
                def is_device_online(self, did): return self.online and did == "000000000000001"
                def is_device_subscribed(self, did): return self.online and did == "000000000000001"
                def publish_push_protocol(self, did, *, domain="", intent="", data=None):
                    self.published.append((did, domain, intent, data))
                    return {"message_id": "mid-prev-1"}

            with tempfile.TemporaryDirectory() as td:
                cfg = BaoConfig()
                cfg.portal.enabled = True
                cfg.portal.db_path = os.path.join(td, "portal.db")
                cfg.portal.allow_insecure_http_dev = True
                cfg.ytlite.public_base_url = "http://192.168.50.12"
                yt = _PreviewYtlite()
                rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_client=yt, media_queue=mq)
                try:
                    owner = rt.auth.create_user("own_p", "OwnPass!123", role="owner")
                    other = rt.auth.create_user("oth_p", "OthPass!123", role="member")
                    rt.registry.bind_device("000000000000001", user_id=owner.user_id)
                    tok, ctx = rt.sessions.create_session(owner.user_id)
                    tok2, ctx2 = rt.sessions.create_session(other.user_id)
                    h_own = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}
                    h_oth = {"Cookie": f"bao_sid={tok2}", "X-CSRF-Token": ctx2.csrf_token, "Content-Type": "application/json"}
                    router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))

                    broker = _Broker(online=False)
                    rt.set_mqtt_broker(broker)
                    r_off = router.handle("POST", "/api/portal/devices/000000000000001/alarms/preview-ringtone", headers=h_own, body=json.dumps({"ringtone_source": "https://youtu.be/9bZkp7q19f0"}).encode())
                    self.assertEqual(r_off.status, 409)
                    self.assertEqual(len(broker.published), 0)

                    broker.online = True
                    r_oth = router.handle("POST", "/api/portal/devices/000000000000001/alarms/preview-ringtone", headers=h_oth, body=json.dumps({"ringtone_source": "9bZkp7q19f0"}).encode())
                    self.assertEqual(r_oth.status, 403)

                    yt.fail_mode = "err"
                    r_fail = router.handle("POST", "/api/portal/devices/000000000000001/alarms/preview-ringtone", headers=h_own, body=json.dumps({"ringtone_source": "9bZkp7q19f0"}).encode())
                    self.assertEqual(r_fail.status, 502)
                    self.assertIn("無法取得該 YouTube 音訊串流", json.loads(r_fail.body)["error"]["message"])
                    self.assertEqual(len(broker.published), 0)

                    yt.fail_mode = "bad_status"
                    r_bad = router.handle("POST", "/api/portal/devices/000000000000001/alarms/preview-ringtone", headers=h_own, body=json.dumps({"ringtone_source": "9bZkp7q19f0"}).encode())
                    self.assertEqual(r_bad.status, 502)
                    self.assertTrue(yt.last_handle.closed)
                    self.assertEqual(len(broker.published), 0)

                    yt.fail_mode = ""
                    r_ok = router.handle("POST", "/api/portal/devices/000000000000001/alarms/preview-ringtone", headers=h_own, body=json.dumps({"ringtone_source": "https://youtube.com/shorts/9bZkp7q19f0?si=abc"}).encode())
                    self.assertEqual(r_ok.status, 200)
                    data = json.loads(r_ok.body)
                    self.assertEqual(data["video_id"], "9bZkp7q19f0")
                    self.assertTrue(yt.last_handle.closed)
                    self.assertEqual(len(broker.published), 1)
                    _, dom, intent, pdata = broker.published[0]
                    self.assertEqual((dom, intent), ("BizInverseControl", "pushAction"))
                    self.assertEqual(pdata["action"], "13")
                    sentinel = pdata["value"]["text"]
                    self.assertTrue(sentinel.startswith(h2tts.YT_PREVIEW_SENTINEL_PREFIX))

                    # Existing device playlist still intact
                    cur_after, _, _ = mq.current_track("000000000000001")
                    self.assertEqual(cur_after.video_id, "existing001")

                    # Speaker /text-asr/v1 round-trip
                    req_asr = http1.Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s_prev", "text": sentinel}).encode(), "", {})
                    r_asr = h2tts.text_asr(req_asr)
                    self.assertEqual(req_asr.note["reply_kind"], "yt_preview")
                    ip = json.loads(json.loads(r_asr.body)["asr_content"]["resource"])
                    self.assertEqual(ip["answer"]["type"], "A")
                    self.assertEqual(ip["answer"]["text"], "")
                    self.assertEqual(ip["answer"]["audio"], data["audio_url"])
                    self.assertNotIn("data", ip)
                    tok_issued = data["audio_url"].rsplit("/", 1)[1].split(".", 1)[0]
                    self.assertEqual(mq.resolve_token(tok_issued), "9bZkp7q19f0")
                finally:
                    rt.close()
        finally:
            nlu.HOOK = orig_hook

    def test_real_box_controls_js_inline_yt_preview_and_stop_e2e(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")
        static_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal", "static"))

        class _Yt:
            enabled = True
            fail = False
            def configure_runtime(self, **_kw): return None
            def is_enabled(self): return self.enabled
            def open_audio_stream(self, vid, *, method="GET", range_header=None):
                if self.fail:
                    raise YtliteError("extract_failed", f"unavailable {vid}", http_status=502)
                return _FakeStreamHandle(b"m4a", status=206)

        class _Broker:
            def __init__(self):
                self.published = []
            def is_listening(self): return True
            def is_device_online(self, _d): return True
            def is_device_subscribed(self, _d): return True
            def publish_push_protocol(self, did, *, domain="", intent="", data=None):
                self.published.append((did, domain, intent, data))
                return {"message_id": f"m{len(self.published)}"}

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            yt = _Yt()
            broker = _Broker()
            rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_client=yt, media_queue=MediaQueueManager())
            srv = None
            th = None
            try:
                rt.set_mqtt_broker(broker)
                owner = rt.auth.create_user("prev_u", "PrevPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:00",
                    ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ",
                )
                tok, ctx = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))

                class _Bridge(BaseHTTPRequestHandler):
                    def log_message(self, fmt, *args): return
                    def _dispatch(self):
                        clen = int(self.headers.get("Content-Length") or "0")
                        req_body = self.rfile.read(clen) if clen > 0 else b""
                        resp = router.handle(self.command, self.path, headers=dict(self.headers.items()), body=req_body)
                        self.send_response(resp.status)
                        self.send_header("Content-Type", resp.content_type)
                        self.send_header("Content-Length", str(len(resp.body)))
                        self.end_headers()
                        if self.command != "HEAD": self.wfile.write(resp.body)
                    do_GET = do_POST = do_PATCH = do_DELETE = _dispatch

                srv = ThreadingHTTPServer(("127.0.0.1", 0), _Bridge)
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                base_url = f"http://127.0.0.1:{srv.server_address[1]}"

                driver = r"""
const fs = require("fs");
const path = require("path");
const [baseUrl, staticDir, authRaw, devid] = process.argv.slice(1);
const auth = JSON.parse(authRaw);
const assert = (c, m) => { if (!c) throw new Error("ASSERT_FAIL: " + m); };
class MockClassList {
  constructor(n) { this.n = n; this.s = new Set(); }
  _syncFrom(v) { this.s = new Set(String(v || "").split(/\s+/).filter(Boolean)); }
  _syncTo() { this.n._cls = Array.from(this.s).join(" "); }
  add(...xs) { xs.forEach((x) => x && this.s.add(x)); this._syncTo(); }
  remove(...xs) { xs.forEach((x) => this.s.delete(x)); this._syncTo(); }
  contains(x) { return this.s.has(x); }
}
class MockEl {
  constructor(tag, id = "") {
    this.tagName = String(tag || "div").toUpperCase();
    this.id = id;
    this._a = {}; this._l = {}; this.children = [];
    this.classList = new MockClassList(this);
    this._cls = ""; this._txt = ""; this.value = ""; this.checked = false; this.disabled = false; this.hidden = false; this.type = "";
  }
  get className() { return this._cls; }
  set className(v) { this.classList._syncFrom(v); this._cls = String(v || ""); }
  get textContent() { return this.children.length ? this._txt + this.children.map((c) => c.textContent).join(" ") : this._txt; }
  set textContent(v) { this._txt = String(v ?? ""); }
  setAttribute(k, v) { this._a[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._a, k) ? this._a[k] : null; }
  removeAttribute(k) { delete this._a[k]; }
  appendChild(c) { if (c && typeof c === "object") this.children.push(c); return c; }
  replaceChildren(...ns) { this.children = []; this._txt = ""; ns.forEach((n) => this.appendChild(n)); }
  addEventListener(t, fn) { (this._l[t] ||= []).push(fn); }
  focus() { globalThis.document.activeElement = this; }
  querySelector() { return null; }
  async trigger(t, ev = { preventDefault() {} }) { for (const fn of (this._l[t] || [])) await fn(ev); }
}
globalThis.Option = function(label, val) { const o = new MockEl("option"); o.textContent = label; o.value = val; return o; };
const findAll = (root, pred) => { const out = []; (function w(n) { if (!n || typeof n !== "object") return; if (pred(n)) out.push(n); (n.children || []).forEach(w); })(root); return out; };
const nodes = {};
for (const [id, tag] of [["box-controls-status", "div"], ["box-alarms-panel", "div"], ["box-timers-panel", "div"]]) nodes[id] = new MockEl(tag, id);
globalThis.document = {
  body: new MockEl("body"), activeElement: null,
  createElement: (t) => new MockEl(t),
  createElementNS: (_ns, t) => new MockEl(t),
  createTextNode: (t) => { const n = new MockEl("#text"); n.textContent = t; return n; },
  getElementById: (id) => nodes[id] || findAll(nodes["box-alarms-panel"], (n) => n.id === id)[0] || null,
  querySelector: (s) => s === 'meta[name="csrf-token"]' ? { getAttribute: () => auth.csrf } : null,
  querySelectorAll: () => [],
};
globalThis.window = { location: { href: baseUrl + "/portal/settings" } };
const rf = globalThis.fetch;
globalThis.fetch = (u, opts = {}) => rf(String(u).startsWith("http") ? u : baseUrl + u, { ...opts, headers: { ...(opts.headers || {}), Cookie: "bao_sid=" + auth.token } });

(async () => {
  new Function(fs.readFileSync(path.join(staticDir, "portal_common.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "box_alarms.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "box_timers.js"), "utf8"))();
  new Function(fs.readFileSync(path.join(staticDir, "box_controls.js"), "utf8"))();
  const bc = globalThis.initBoxControls({
    apiJson: globalThis.BaoPortalCommon.apiJson,
    setBanner: globalThis.BaoPortalCommon.setBanner,
    formatMqttError: globalThis.BaoPortalCommon.formatMqttError,
    withButtonBusy: globalThis.BaoPortalCommon.withButtonBusy,
  });
  await bc.loadForDevice(devid);

  // Zero separate stop buttons anywhere; separated browser (網頁) + speaker (機臺) preview buttons per YouTube cell
  assert(findAll(nodes["box-alarms-panel"], (n) => n.classList.contains("alarm-yt-stop-btn")).length === 0, "no separate stop button");
  const row0 = findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TR" && n.classList.contains("alarm-row"))[0];
  const rowBrw = findAll(row0, (n) => n.getAttribute("data-preview-target") === "browser")[0];
  const rowPrev = findAll(row0, (n) => n.getAttribute("data-preview-target") === "speaker")[0];
  assert(!rowPrev.disabled && !rowPrev.classList.contains("hidden") && !rowBrw.disabled && !rowBrw.classList.contains("hidden"), "row browser & speaker preview btns visible & enabled");
  assert(rowPrev.getAttribute("aria-pressed") === "false" && rowPrev.textContent.trim() === "機臺" && findAll(rowPrev, (c) => c.tagName === "SVG").length === 1 && rowPrev.getAttribute("aria-label") === "機臺播放", "row speaker toggle starts idle");

  // Bottom add row starts default (hidden/disabled), reveals split toggles immediately on switching to youtube
  const addRow = findAll(nodes["box-alarms-panel"], (n) => n.tagName === "TR" && n.classList.contains("alarm-add-row"))[0];
  const addBrw = findAll(addRow, (n) => n.getAttribute("data-preview-target") === "browser")[0];
  const addPrev = findAll(addRow, (n) => n.getAttribute("data-preview-target") === "speaker")[0];
  const addRtype = findAll(addRow, (n) => n.id === "alarm-ringtone-type")[0];
  const addUrl = findAll(addRow, (n) => n.id === "alarm-yt-url")[0];
  assert(addPrev.disabled && addPrev.classList.contains("hidden") && addBrw.disabled && addBrw.classList.contains("hidden"), "add row preview toggles hidden when default");

  addRtype.value = "youtube";
  await addRtype.trigger("change");
  assert(!addPrev.disabled && !addPrev.classList.contains("hidden") && !addBrw.disabled && !addBrw.classList.contains("hidden"), "add row preview toggles revealed cleanly on youtube");

  // 1) Click addPrev -> switches addPrev to active/stop state
  addUrl.value = "https://youtu.be/9bZkp7q19f0";
  await addPrev.trigger("click");
  assert(nodes["box-controls-status"].textContent.includes("已傳送預聽至小豹"), "add row unsaved preview succeeded: " + nodes["box-controls-status"].textContent);
  assert(addPrev.getAttribute("aria-pressed") === "true" && addPrev.classList.contains("btn-danger") && addPrev.textContent.trim() === "停播" && addPrev.getAttribute("aria-label") === "停止機臺播放", "add toggle switched to stop state");

  // 2) Switch preview to rowPrev -> automatically resets addPrev to idle while rowPrev becomes active
  await rowPrev.trigger("click");
  assert(addPrev.getAttribute("aria-pressed") === "false" && !addPrev.classList.contains("btn-danger") && addPrev.textContent.trim() === "機臺" && addPrev.getAttribute("aria-label") === "機臺播放", "switching row resets previous toggle");
  assert(rowPrev.getAttribute("aria-pressed") === "true" && rowPrev.classList.contains("btn-danger") && rowPrev.textContent.trim() === "停播" && rowPrev.getAttribute("aria-label") === "停止機臺播放", "new row toggle becomes active");

  // 3) Click same rowPrev again -> sends pause & resets to idle
  await rowPrev.trigger("click");
  assert(nodes["box-controls-status"].textContent.includes("已送出停止預聽指令"), "same toggle button stops preview");
  assert(rowPrev.getAttribute("aria-pressed") === "false" && !rowPrev.classList.contains("btn-danger") && rowPrev.textContent.trim() === "機臺" && rowPrev.getAttribute("aria-label") === "機臺播放", "row toggle resets cleanly after stop");

  // 4) Re-trigger rowPrev and verify ended event auto-resets toggle back to idle
  await rowPrev.trigger("click");
  assert(rowPrev.getAttribute("aria-pressed") === "true", "row toggle active before ended");
  await rowPrev.trigger("ended");
  assert(rowPrev.getAttribute("aria-pressed") === "false" && !rowPrev.classList.contains("btn-danger") && rowPrev.textContent.trim() === "機臺" && rowPrev.getAttribute("aria-label") === "機臺播放", "ended event resets toggle back to idle");
  console.log("ALARM_PREVIEW_UI_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
                res = subprocess.run([node, "-e", driver, base_url, static_dir, json.dumps({"token": tok, "csrf": ctx.csrf_token}), devid], capture_output=True, text=True, check=False)
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
                self.assertIn("ALARM_PREVIEW_UI_OK", res.stdout)
                self.assertEqual(len(broker.published), 4)
                self.assertTrue(broker.published[0][3]["value"]["text"].startswith("__bao_yt_preview__:"))
                self.assertTrue(broker.published[1][3]["value"]["text"].startswith("__bao_yt_preview__:"))
                self.assertEqual(broker.published[2][3]["action"], "0")
                self.assertTrue(broker.published[3][3]["value"]["text"].startswith("__bao_yt_preview__:"))
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if th is not None:
                    th.join(timeout=2.0)
                rt.close()


if __name__ == "__main__":
    unittest.main()
