"""Unit tests for Wave 2a (A2): transport prev/next, RAM-miss hydration, status sync, push_audio_to_speaker."""
from __future__ import annotations

import json
import unittest

from baoserver.core.media_models import MediaTrack
from baoserver.core.media_queue import MediaQueueManager
from baoserver.edge import h2tts, nlu
from baoserver.edge.http1 import Request
from baoserver.edge.mqtt_broker import push_audio_to_speaker
from baoserver.edge.nlu_transport import _extract_transport_intent


class EdgeTransportPrevNextTest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)

    def tearDown(self) -> None:
        nlu.configure(
            agent=self._orig_nlu[0], turn_store=self._orig_nlu[1], conversation=self._orig_nlu[2],
            hook=self._orig_nlu[3], portal=self._orig_nlu[4], media_queue=self._orig_nlu[5], device_id=self._orig_nlu[6],
        )

    def _make_tracks(self) -> list[MediaTrack]:
        return [
            MediaTrack(video_id="dQw4w9WgXcQ", title="Track One", author="A", length_seconds=120),
            MediaTrack(video_id="9bZkp7q19f0", title="Track Two", author="B", length_seconds=180),
            MediaTrack(video_id="3JZ_D3ELwOQ", title="Track Three", author="C", length_seconds=200),
        ]

    def test_extract_and_dispatch_all_prev_next_variants(self):
        mq = MediaQueueManager()
        tracks = self._make_tracks()
        mq.set_queue("dev-t1", tracks, playlist_title="Studio")
        nlu.configure(media_queue=mq, device_id="dev-t1")

        self.assertEqual(_extract_transport_intent(json.dumps([{"intent": "next_command"}])), "next")
        self.assertEqual(_extract_transport_intent(json.dumps([{"intent": "key_next"}])), "next")
        self.assertEqual(_extract_transport_intent(json.dumps([{"intent": "auto_next"}])), "next")
        self.assertEqual(_extract_transport_intent(json.dumps([{"intent": "previous_command"}])), "previous")
        self.assertEqual(_extract_transport_intent(json.dumps([{"intent": "key_previous"}])), "previous")

        # next_command -> Track Two
        ip_nxt, meta_nxt = nlu.dispatch_turn(
            sid="s1", source="invoke", text="", intent_raw=json.dumps([{"english_domain": "general_command", "intent": "next_command"}]), device_id="dev-t1",
        )
        self.assertEqual(meta_nxt["turn_status"], "media_queue")
        self.assertIn("/ainirobot/yt/", ip_nxt["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-t1")["current_index"], 1)

        # key_next -> Track Three
        ip_key_n, _ = nlu.dispatch_turn(
            sid="s2", source="invoke", text="", intent_raw=json.dumps([{"intent": "key_next"}]), device_id="dev-t1",
        )
        self.assertIn("/ainirobot/yt/", ip_key_n["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-t1")["current_index"], 2)

        # previous_command -> Track Two
        ip_prev, _ = nlu.dispatch_turn(
            sid="s3", source="invoke", text="", intent_raw=json.dumps([{"english_domain": "general_command", "intent": "previous_command"}]), device_id="dev-t1",
        )
        self.assertIn("/ainirobot/yt/", ip_prev["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-t1")["current_index"], 1)

        # key_previous -> Track One
        ip_key_p, _ = nlu.dispatch_turn(
            sid="s4", source="invoke", text="", intent_raw=json.dumps([{"intent": "key_previous"}]), device_id="dev-t1",
        )
        self.assertIn("/ainirobot/yt/", ip_key_p["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-t1")["current_index"], 0)

        # auto_next -> Track Two with turn_status=='auto_next'
        ip_auto, meta_auto = nlu.dispatch_turn(
            sid="s5", source="invoke", text="", intent_raw=json.dumps([{"intent": "auto_next"}]), device_id="dev-t1",
        )
        self.assertEqual(meta_auto["turn_status"], "auto_next")
        self.assertIn("/ainirobot/yt/", ip_auto["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-t1")["current_index"], 1)

    def test_ram_miss_hydration_and_status_sync_callbacks(self):
        mq = MediaQueueManager()
        tracks = self._make_tracks()
        hydrated_calls: list[str] = []
        status_events: list[tuple[str, dict]] = []

        class _FakePortal:
            ytlite_coordinator = None

            def record_business_heartbeat(self, *, device_id: str) -> None:
                del device_id

            def hydrate_device_queue(self, devid: str):
                hydrated_calls.append(devid)
                mq.set_queue(devid, tracks, current_index=0)
                return True

            def sync_playback_status(self, devid: str, report: dict) -> None:
                status_events.append((devid, report))

        class _FakeAgent:
            name = "fake"

            def handle_business(self, bi: str):
                return None

        nlu.configure(agent=_FakeAgent(), portal=_FakePortal(), media_queue=mq, device_id="dev-hyd")
        self.assertFalse(mq.has_active_queue("dev-hyd"))
        ip, meta = nlu.dispatch_turn(
            sid="sh1", source="invoke", text="", intent_raw=json.dumps([{"intent": "next_command"}]), device_id="dev-hyd",
        )
        self.assertEqual(hydrated_calls, ["dev-hyd"])
        self.assertEqual(meta["turn_status"], "media_queue")
        self.assertIn("/ainirobot/yt/", ip["answer"]["audio"])
        self.assertEqual(mq.snapshot("dev-hyd")["current_index"], 1)

        _, meta_bi = nlu.dispatch_turn(
            sid="sh2", source="invoke", business_intent="BizInverseControl.reportStatus",
            intent_raw=json.dumps([{"domain": "BizInverseControl", "data": {"play_state": "paused"}}]), device_id="dev-hyd",
        )
        self.assertEqual(meta_bi["turn_status"], "business")
        self.assertEqual(len(status_events), 1)
        self.assertEqual(status_events[0][0], "dev-hyd")
        self.assertEqual(status_events[0][1]["play_state"], "paused")

    def test_push_audio_to_speaker_triggers_action13_and_text_asr_sentinel(self):
        published: list[dict] = []

        class _FakeBroker:
            def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
                published.append({"devid": devid, "domain": domain, "intent": intent, "data": data})
                return {"delivered": True, "message_id": "mid-1"}

        out = push_audio_to_speaker(
            _FakeBroker(), "dev-p1", "http://192.168.50.12/ainirobot/yt/tok1.m4a", title="Studio Song", has_next=True,
        )
        self.assertTrue(out["pushed"])
        self.assertTrue(out["has_next"])
        self.assertEqual(len(published), 1)
        self.assertEqual((published[0]["domain"], published[0]["intent"]), ("BizInverseControl", "pushAction"))
        self.assertEqual(published[0]["data"]["action"], "13")
        sentinel = published[0]["data"]["value"]["text"]

        req = Request(
            "tts", "xb.asr.ainirobot.com", "POST", "/text-asr/v1", {}, {},
            json.dumps({"sid": "sp1", "text": sentinel}).encode("utf-8"), "application/json", {},
        )
        resp = h2tts.text_asr(req)
        self.assertEqual(resp.status, 200)
        res = json.loads(json.loads(resp.body)["asr_content"]["resource"])
        self.assertEqual(res["answer"]["type"], "A")
        self.assertEqual(res["answer"]["text"], "")
        self.assertEqual(res["answer"]["audio"], "http://192.168.50.12/ainirobot/yt/tok1.m4a")
        self.assertEqual(res.get("data"), {"next": True})


if __name__ == "__main__":
    unittest.main()
