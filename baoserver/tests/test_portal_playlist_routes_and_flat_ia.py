"""Offline unit tests for Wave 5a: 1-Level Flat IA, CSS split, and playlist/playback REST + SSE routes."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.playlist_ingest import PlaylistIngestor


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-wave5a-tests", name)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _FakeYtliteClient:
    enabled = True

    def __init__(self) -> None:
        self.search_calls: list[str] = []

    def configure_runtime(self, **kwargs: object) -> None:
        del kwargs

    def search(self, query: str, limit: int = 10) -> list[MediaTrack]:
        self.search_calls.append(query)
        return [
            MediaTrack(
                video_id="dQw4w9WgXcQ",
                title=f"{query} Track",
                author="DemoChannel",
                author_id="UCdemochannel1234567890",
                length_seconds=185,
                thumbnail="https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            )
        ][:limit]


class _FakeMqttBroker:
    def __init__(self, *, ready_devids: set[str] | None = None) -> None:
        self.ready = set(ready_devids or set())
        self.pushes: list[dict[str, object]] = []

    def is_device_online(self, devid: str) -> bool:
        return devid in self.ready

    def is_device_subscribed(self, devid: str) -> bool:
        return devid in self.ready

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        rec = {"devid": devid, "domain": domain, "intent": intent, "data": data}
        self.pushes.append(rec)
        return {"pushed": True, "messageId": f"msg-{len(self.pushes)}"}


class Wave5aPlaylistRoutesAndFlatIaTest(unittest.TestCase):
    def _make_runtime(self, td: str) -> tuple[PortalRuntime, PortalRouter]:
        cfg = BaoConfig()
        cfg.portal.enabled = True
        cfg.portal.db_path = os.path.join(td, "portal.db")
        cfg.portal.allow_insecure_http_dev = True
        cfg.ytlite.enabled = True
        cfg.ytlite.public_base_url = "http://192.168.50.12"
        yt_cli = _FakeYtliteClient()
        rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=yt_cli)
        rt.playlist_ingestor = PlaylistIngestor(
            playlist_extractor_fn=lambda url, lim: {
                "title": "Demo YT List",
                "entries": [
                    {"id": "dQw4w9WgXcQ", "title": "Good Track", "uploader": "GoodCh", "channel_id": "UCgood1234567890123456", "duration": 210},
                    {"id": "M7lc1UVf-VE", "title": "Blocked Track Ad", "uploader": "SpamCh", "channel_id": "UCspam1234567890123456", "duration": 90},
                ],
            }
        )
        return rt, PortalRouter(rt)

    def test_flat_1_level_ia_ssr_and_css_split(self) -> None:
        td = _scratch_dir("flat-ia")
        try:
            rt, router = self._make_runtime(td)
            try:
                owner = rt.auth.create_user("owner_ia", "OwnerPass!123", role="owner")
                member = rt.auth.create_user("member_ia", "MemberPass!123", role="member", ytlite_entitled=False)
                rt.registry.bind_device("box-ia-01", user_id=owner.user_id)
                tok_own, _ = rt.sessions.create_session(owner.user_id)
                tok_mem, _ = rt.sessions.create_session(member.user_id)

                dash_html = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertIn("portal-shell", dash_html)
                self.assertIn("sidebar-tree", dash_html)
                self.assertIn('<a class="brand active" href="/portal/">小豹音箱管理</a>', dash_html)
                self.assertNotIn(">首頁<", dash_html)
                self.assertNotIn("邀請家人一起使用（管理員專屬）", dash_html)
                self.assertIn('id="global-playback-dock"', dash_html)
                self.assertIn('data-ytlite-entitled="1"', dash_html)
                self.assertNotIn('id="playback-mini-player"', dash_html)
                for leaf in ("日常使用", "設定與系統", "我的音箱", "鬧鐘與排程", "音樂與歌單", "對話紀錄", "音箱與 AI 設定", "系統管理", "系統資訊"):
                    self.assertIn(leaf, dash_html)

                mem_html = router.handle("GET", "/portal/", {"Cookie": f"bao_sid={tok_mem}"}).body.decode("utf-8")
                self.assertIn('id="global-playback-dock"', mem_html)
                self.assertIn('data-ytlite-entitled="0"', mem_html)
                self.assertNotIn('id="playback-mini-player"', mem_html)
                self.assertNotIn("/portal/admin", mem_html)
                self.assertNotIn("/portal/media", mem_html)

                set_html = router.handle("GET", "/portal/settings", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for forbidden in ('id="portal-main-views"', 'id="portal-settings-tabs"', 'class="js-open-vault"', 'id="llm_provider"', 'id="box-playback-deck"', 'id="routing-card"'):
                    self.assertNotIn(forbidden, set_html)
                r_rem = router.handle("GET", "/portal/remote", {"Cookie": f"bao_sid={tok_own}"})
                self.assertEqual(r_rem.status, 302)
                self.assertEqual(r_rem.headers["Location"], "/portal/alarms")
                alm_html = router.handle("GET", "/portal/alarms", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                self.assertIn('id="box-alarms-panel"', alm_html)
                self.assertNotIn('id="box-playback-deck"', alm_html)
                self.assertNotIn('id="box-mqtt-remote-card"', alm_html)

                media_html = router.handle("GET", "/portal/media", {"Cookie": f"bao_sid={tok_own}"}).body.decode("utf-8")
                for sec in ('id="playlists"', 'id="discover"', 'id="play-history"', 'id="prefs"', 'id="media-tabs"', 'id="dock-dev-select"', 'id="dock-tts-input"', "佇列與歌單"):
                    self.assertIn(sec, media_html)
                self.assertNotIn('id="studio-device-select"', media_html)
                self.assertNotIn("播放操控請使用頂部播放列", media_html)

                for asset in ("style.css", "style_tokens.css", "style_base.css", "style_studio.css", "theme_preload.js", "portal_toast.js"):
                    resp = router.handle("GET", f"/portal/static/{asset}")
                    self.assertEqual(resp.status, 200)
                base_css = router.handle("GET", "/portal/static/style_base.css").body.decode("utf-8")
                studio_css = router.handle("GET", "/portal/static/style_studio.css").body.decode("utf-8")
                self.assertIn(".sidebar-tree", base_css)
                self.assertIn(".global-playback-dock", base_css)
                self.assertIn(".batch-action-bar", studio_css)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_playlist_crud_ingest_playback_sse_and_alarm_synergy_with_idor(self) -> None:
        td = _scratch_dir("playlist-e2e")
        try:
            rt, router = self._make_runtime(td)
            try:
                alice = rt.auth.create_user("alice_pl", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob_pl", "BobPass!123", role="member", ytlite_entitled=False)
                dev_a = "box-alice-01"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                broker = _FakeMqttBroker(ready_devids={dev_a})
                rt.set_mqtt_broker(broker)

                tok_a, ctx_a = rt.sessions.create_session(alice.user_id)
                tok_b, ctx_b = rt.sessions.create_session(bob.user_id)
                hdr_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                hdr_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # CSRF & entitlement guards
                r_nocsrf = router.handle("POST", "/api/portal/playlists", headers={"Cookie": f"bao_sid={tok_a}", "Content-Type": "application/json"}, body=b'{"name":"A"}')
                self.assertEqual(r_nocsrf.status, 403)
                r_unentitled = router.handle("POST", "/api/portal/media/import", headers=hdr_b, body=b'{"source":"dQw4w9WgXcQ"}')
                self.assertEqual(r_unentitled.status, 403)
                self.assertEqual(json.loads(r_unentitled.body)["error"]["code"], "YTLITE_PERMISSION_DENIED")

                # Block "Ad" keyword before ingest so blocklist filter strips it during /api/portal/media/import
                rt.media_prefs.add_block(alice.user_id, block_type="keyword", pattern="Blocked")
                r_imp = router.handle(
                    "POST",
                    "/api/portal/media/import",
                    headers=hdr_a,
                    body=json.dumps({"source": "https://www.youtube.com/playlist?list=PLdemo12345678", "create_playlist_name": "早晨精選"}).encode(),
                )
                self.assertEqual(r_imp.status, 200)
                imp_data = json.loads(r_imp.body)
                self.assertEqual(imp_data["skipped_blocked"], 1)
                self.assertEqual(len(imp_data["tracks"]), 1)
                pid = imp_data["playlist"]["playlist_id"]

                # Bob cannot read or delete Alice's playlist
                self.assertIn(router.handle("GET", f"/api/portal/playlists/{pid}", headers={"Cookie": f"bao_sid={tok_b}"}).status, (403, 404))
                self.assertIn(router.handle("DELETE", f"/api/portal/playlists/{pid}", headers=hdr_b).status, (403, 404))

                # Add a 2nd item, reorder, then rename
                r_add = router.handle(
                    "POST",
                    f"/api/portal/playlists/{pid}/items",
                    headers=hdr_a,
                    body=json.dumps({"items": [{"video_id": "jNQXAC9IVRw", "title": "Second Track"}]}).encode(),
                )
                self.assertEqual(r_add.status, 201)
                items = json.loads(r_add.body)["items"]
                self.assertEqual(len(items), 2)
                rev_ids = [items[1]["item_id"], items[0]["item_id"]]
                r_reord = router.handle("POST", f"/api/portal/playlists/{pid}/items/reorder", headers=hdr_a, body=json.dumps({"ordered_item_ids": rev_ids}).encode())
                self.assertEqual(r_reord.status, 200)
                self.assertEqual([it["video_id"] for it in json.loads(r_reord.body)["items"]], ["jNQXAC9IVRw", "dQw4w9WgXcQ"])

                # Play playlist on Alice's speaker + verify MQTT action=13 sentinel push & history
                r_play = router.handle("POST", f"/api/portal/devices/{dev_a}/playback/play", headers=hdr_a, body=json.dumps({"playlist_id": pid, "index": 0}).encode())
                self.assertEqual(r_play.status, 200)
                play_obj = json.loads(r_play.body)
                self.assertEqual(play_obj["track"]["video_id"], "jNQXAC9IVRw")
                self.assertTrue(play_obj["mqtt_push"]["pushed"])
                self.assertEqual(broker.pushes[-1]["domain"], "BizInverseControl")

                # Mode + Next + Pause + SSE snapshot
                self.assertEqual(router.handle("POST", f"/api/portal/devices/{dev_a}/playback/mode", headers=hdr_a, body=b'{"play_mode":"repeat_all"}').status, 200)
                r_next = router.handle("POST", f"/api/portal/devices/{dev_a}/playback/next", headers=hdr_a, body=b"{}")
                self.assertEqual(r_next.status, 200)
                self.assertEqual(json.loads(r_next.body)["track"]["video_id"], "dQw4w9WgXcQ")

                r_sse = router.handle("GET", f"/api/portal/devices/{dev_a}/playback/events?once=1", headers={"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_sse.status, 200)
                self.assertIn("text/event-stream", r_sse.content_type)
                sse_text = r_sse.body.decode("utf-8")
                self.assertIn("event: snapshot", sse_text)
                self.assertIn("repeat_all", sse_text)

                # Set-alarm synergy + search + history
                r_alarm = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/playback/set-alarm",
                    headers=hdr_a,
                    body=json.dumps({"video_id": "dQw4w9WgXcQ", "title": "Wake Track", "time_hhmm": "07:15", "repeat_mask": "weekdays", "label": "早安"}).encode(),
                )
                self.assertEqual(r_alarm.status, 200)
                self.assertEqual(json.loads(r_alarm.body)["alarm"]["ringtone_type"], "youtube")

                r_hist = router.handle("GET", "/api/portal/media/history", headers={"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(len(json.loads(r_hist.body)["items"]), 2)
                r_search = router.handle("POST", "/api/portal/media/search", headers=hdr_a, body=b'{"query":"jazz"}')
                self.assertEqual(r_search.status, 200)
                self.assertEqual(len(json.loads(r_search.body)["results"]), 1)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)
