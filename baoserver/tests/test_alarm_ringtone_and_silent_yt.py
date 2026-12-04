"""Offline tests for v9 schema, YouTube alarm ringtones (setBigMaster + audio endpoint), and silent YT start."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import sqlite3
import tempfile
import unittest

from baoserver.agent.ytlite_tool import YtliteTurnPolicy, execute_play_audio_program
from baoserver.core.config import BaoConfig, YtliteConfig
from baoserver.core.mapper import ReplyMapper
from baoserver.core.media_queue import MediaQueueManager
from baoserver.edge import http1, nlu
from baoserver.edge.mqtt_broker import (
    build_alarm_push_sequence,
    build_bigmaster_alarm_push,
    build_push_protocol_envelope,
)
import baoserver.main as bao_main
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
                self.assertEqual(run_migrations(db), 9)
                self.assertEqual(run_migrations(db), 9)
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


if __name__ == "__main__":
    unittest.main()
