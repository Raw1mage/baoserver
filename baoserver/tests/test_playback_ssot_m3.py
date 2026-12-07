"""Unit & integration tests for M3 SSOT deadline gate, interrupts, preview epochs, media_control, mqtt_routes, and DD-8."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import threading
import time
import unittest

from baoserver import main as srv_main
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.agent.ytlite_tool import YtliteTurnPolicy, execute_play_audio_program
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.media_models import MediaTrack
from baoserver.core.turns import TurnRequest
from baoserver.core.voice_bridge import VoiceTurnResponse
from baoserver.edge import h2asr, h2tts, http1, nlu
from baoserver.edge.http1 import Request
from baoserver.portal.alarm_scheduler import AlarmNagScheduler
from baoserver.portal.mqtt_routes import send_device_mqtt_control
from baoserver.portal.runtime import PortalRuntime
from baoserver.providers.media.range_proxy import UpstreamSegmentResponse


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-ssot-m3-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _tracks(n: int = 3) -> list[MediaTrack]:
    return [MediaTrack(video_id=f"vidM3Test0{i}", title=f"Track {i}", author="Artist", length_seconds=90 + i) for i in range(n)]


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
        self.published: list[tuple[str, str, str, dict]] = []

    def is_listening(self) -> bool:
        return True

    def is_device_online(self, _devid: str) -> bool:
        return self.online

    def is_device_subscribed(self, _devid: str) -> bool:
        return self.online

    def publish_push_protocol(self, devid: str, *, domain: str, intent: str, data: dict) -> dict:
        self.published.append((devid, domain, intent, data))
        return {"delivered": True, "message_id": f"m3-{len(self.published)}", "qos": 1}


class _FakeYtClient:
    def __init__(self, tracks: list[MediaTrack] | None = None, *, delay_s: float = 0.0, seg_body: bytes = b"AUDIO_BYTES") -> None:
        self._tracks = tracks if tracks is not None else _tracks(2)
        self._delay_s = delay_s
        self._seg_body = seg_body
        self.search_calls = 0

    def configure_runtime(self, **_kw) -> None:
        return None

    def is_enabled(self) -> bool:
        return True

    @property
    def enabled(self) -> bool:
        return True

    def search(self, _query: str, **_kw):
        self.search_calls += 1
        if self._delay_s > 0:
            time.sleep(self._delay_s)
        return list(self._tracks)

    def open_audio_stream(self, video_id: str, *, method: str = "GET", range_header: str | None = None, **_kw):
        del video_id, method, range_header
        body = self._seg_body

        class _FakeStream:
            status = 200
            content_type = "audio/mp4"
            content_length = len(body)

            def response_headers(self) -> dict[str, str]:
                return {"Content-Type": "audio/mp4", "Content-Length": str(len(body)), "Accept-Ranges": "bytes"}

            def iter_chunks(self):
                if body:
                    yield body

            def close(self) -> None:
                return None

        return _FakeStream()


class PlaybackSsotM3Tests(unittest.TestCase):
    def test_m31_voice_deadline_cancel_ev_abort_before_commit(self) -> None:
        td = _scratch_dir("m31-deadline")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            try:
                owner = rt.auth.create_user("m31_own", "StrongPass!123", role="owner")
                devid = "dev-m31"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                actor = rt.playback_actor
                # Pre-existing paused queue must remain completely untouched after aborted commit
                actor.set_queue(devid, _tracks(1), playlist_title="KeepMe", play_state="paused", source="portal")
                before_snap = actor.get_snapshot(devid)
                bus_events: list[tuple[str, dict]] = []
                orig_publish = actor.event_bus.publish

                def _spy_pub(d: str, p: dict) -> int:
                    bus_events.append((d, dict(p)))
                    return orig_publish(d, p)

                actor.event_bus.publish = _spy_pub
                try:
                    ev_cancelled = threading.Event()
                    ev_cancelled.set()
                    pol = YtliteTurnPolicy(enabled=True, access_allowed=True, owner_user_id=owner.user_id)
                    rep_abort = execute_play_audio_program(
                        {"query": "test song"}, device_id=devid, policy=pol, ytlite_client=_FakeYtClient(),
                        media_queue=rt.media_queue, cancel_ev=ev_cancelled, playback_actor=actor,
                    )
                    self.assertIn("逾時", rep_abort.speak_text)
                    self.assertEqual(rep_abort.audio_url, None)
                    self.assertEqual(actor.get_snapshot(devid)["state_seq"], before_snap["state_seq"])
                    self.assertEqual(actor.get_snapshot(devid)["playlist_title"], "KeepMe")
                    self.assertEqual(bus_events, [])

                    # ConversationManager deadline timeout sets cancel_ev and aborts late commit inside RLock
                    conv = ConversationManager(final_time_out_ms=500, send_margin_ms=0, filler_text="請稍候")
                    conv_cancel = threading.Event()
                    late_done = threading.Event()
                    late_holder: dict[str, object] = {}

                    def _slow_handler():
                        time.sleep(0.65)
                        res = execute_play_audio_program(
                            {"query": "slow song"}, device_id=devid, policy=pol, ytlite_client=_FakeYtClient(),
                            media_queue=rt.media_queue, cancel_ev=conv_cancel, playback_actor=actor,
                        )
                        late_holder["reply"] = res
                        late_done.set()
                        return res

                    outcome = conv.execute_turn(device_id=devid, user_text="播放慢歌", handler=_slow_handler, cancel_event=conv_cancel)
                    self.assertEqual(outcome.status, "deadline_filler")
                    self.assertTrue(conv_cancel.is_set())
                    self.assertTrue(late_done.wait(timeout=2.0))
                    self.assertIn("逾時", late_holder["reply"].speak_text)
                    self.assertEqual(actor.get_snapshot(devid)["state_seq"], before_snap["state_seq"])
                    self.assertEqual(bus_events, [])
                finally:
                    actor.event_bus.publish = orig_publish
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_m32_dual_channel_interrupts_wakeup_closure_and_preview_epoch(self) -> None:
        td = _scratch_dir("m32-intr")
        orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)
        orig_tts_portal = h2tts.PORTAL
        orig_win = (h2tts.TTS_BROADCAST_WINDOW_MIN_S, h2tts.TTS_BROADCAST_WINDOW_MAX_S, h2tts.TTS_BROADCAST_WINDOW_SCALE_S)
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            try:
                owner = rt.auth.create_user("m32_own", "StrongPass!123", role="owner")
                devid = "dev-m32"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                broker = _FakeBroker(online=True)
                rt.set_mqtt_broker(broker)
                actor = rt.playback_actor
                nlu.configure(portal=rt, media_queue=rt.media_queue, device_id=devid)
                h2tts.PORTAL = rt

                # 1) Wakeup ptc="200" -> silent/empty follow-up ASR -> wakeup closes and resumes playing
                actor.set_queue(devid, _tracks(3), play_state="playing", source="portal")
                h2asr.respond_packets([{"header": {"sid": "sw1", "protocol": "200", "deviceid": devid, "idx": -1}, "header_err": None, "audio": b"", "audio_len": 0}])
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("interrupted", "wakeup"))

                h2asr.respond_packets([{"header": {"sid": "sw2", "protocol": "300", "deviceid": devid, "idx": -1}, "header_err": None, "audio": b"", "audio_len": 0}])
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("playing", "none"))

                # Wakeup -> non-media turn ("現在幾點") -> resumes playing
                h2asr.respond_packets([{"header": {"sid": "sw3", "protocol": "200", "deviceid": devid, "idx": -1}, "header_err": None, "audio": b"", "audio_len": 0}])
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "interrupted")
                nlu.dispatch_turn(sid="st1", source="asr", text="現在幾點", device_id=devid)
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("playing", "none"))

                # 2) mcp_voice takeover matrix: pause by default, resume_media=True resumes, play_url starts new queue
                class _FakeBridge:
                    def __init__(self, reply_obj):
                        self._reply = reply_obj
                    def has_active_lease(self, _d: str) -> bool:
                        return True
                    def dispatch_turn(self, _req, timeout_s: float = 8.0):
                        del timeout_s
                        return self._reply

                ag = LlmDirectAgent(api="openai", openai_base_url="http://127.0.0.1:9999/v1", playback_actor=actor)
                # Case A: plain MCP TTS -> paused
                ag.set_voice_bridge(_FakeBridge(VoiceTurnResponse(turn_id="m1", speak_text="已記錄")))
                ag.handle(TurnRequest.new(text="幫我記帳", session_id="s-mcp1", device_id=devid))
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("paused", "none"))

                # Case B: resume_media=True -> resumes playing
                actor.play(devid, source="portal")
                class _ResumeResp(VoiceTurnResponse):
                    resume_media = True
                ag.set_voice_bridge(_FakeBridge(_ResumeResp(turn_id="m2", speak_text="繼續")))
                ag.handle(TurnRequest.new(text="查詢行程", session_id="s-mcp2", device_id=devid))
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("playing", "none"))

                # Case C: play_url -> new queue playing + audio_url preserved
                ag.set_voice_bridge(_FakeBridge(VoiceTurnResponse(turn_id="m3", speak_text="Podcast", play_url="http://cdn.example/pod.m4a")))
                rep_mcp_play = ag.handle(TurnRequest.new(text="放Podcast", session_id="s-mcp3", device_id=devid))
                self.assertEqual(rep_mcp_play.audio_url, "http://cdn.example/pod.m4a")
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["playlist_title"]), ("playing", "MCP Voice"))

                # 3) _PENDING_YT_PREVIEWS stale-epoch drop
                actor.set_queue(devid, _tracks(2), play_state="playing", source="portal")
                ep_old = actor.current_epoch_id(devid)
                sent_stale = f"{h2tts.YT_PREVIEW_SENTINEL_PREFIX}stale1"
                sent_fresh = f"{h2tts.YT_PREVIEW_SENTINEL_PREFIX}fresh1"
                h2tts.register_pending_yt_preview(sent_stale, "http://192.168.50.12/ainirobot/yt/s.m4a", devid=devid, epoch_id=ep_old)
                actor.next_track(devid, source="portal")
                ep_new = actor.current_epoch_id(devid)
                self.assertGreater(ep_new, ep_old)
                h2tts.register_pending_yt_preview(sent_fresh, "http://192.168.50.12/ainirobot/yt/f.m4a", devid=devid, epoch_id=ep_new)

                req_stale = Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s1", "text": sent_stale}).encode(), "", {})
                h2tts.text_asr(req_stale)
                self.assertEqual(req_stale.note["reply_kind"], "yt_preview_stale")
                req_fresh = Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s2", "text": sent_fresh}).encode(), "", {})
                h2tts.text_asr(req_fresh)
                self.assertEqual(req_fresh.note["reply_kind"], "yt_preview")

                # 4) tts_broadcast interrupt_start -> automatic interrupt_end resume
                h2tts.TTS_BROADCAST_WINDOW_MIN_S = 0.05
                h2tts.TTS_BROADCAST_WINDOW_MAX_S = 0.05
                h2tts.TTS_BROADCAST_WINDOW_SCALE_S = 0.0
                h2tts.register_pending_tts_broadcast("提醒事項", devid=devid, source_kind="tts_broadcast")
                h2tts.text_asr(Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "s3", "text": "提醒事項"}).encode(), "", {}))
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("interrupted", "tts_broadcast"))
                time.sleep(0.15)
                self.assertEqual((actor.get_snapshot(devid)["media_state"], actor.get_snapshot(devid)["interrupt_state"]), ("playing", "none"))
            finally:
                rt.close()
        finally:
            h2tts.TTS_BROADCAST_WINDOW_MIN_S, h2tts.TTS_BROADCAST_WINDOW_MAX_S, h2tts.TTS_BROADCAST_WINDOW_SCALE_S = orig_win
            h2tts.PORTAL = orig_tts_portal
            nlu.configure(agent=orig_nlu[0], turn_store=orig_nlu[1], conversation=orig_nlu[2], hook=orig_nlu[3], portal=orig_nlu[4], media_queue=orig_nlu[5], device_id=orig_nlu[6])
            shutil.rmtree(td, ignore_errors=True)

    def test_m33_llm_media_control_zero_ai_and_nlu_auto_next(self) -> None:
        td = _scratch_dir("m33-mc")
        orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            try:
                owner = rt.auth.create_user("m33_own", "StrongPass!123", role="owner")
                devid = "dev-m33"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                actor = rt.playback_actor
                actor.set_queue(devid, _tracks(2), play_state="playing", source="portal")
                nlu.configure(portal=rt, media_queue=rt.media_queue, device_id=devid)

                # Gemini media_control(next / previous) returns real audio_url and steps actor
                def _fake_oai(url, body, headers, timeout_s):
                    del url, headers, timeout_s
                    payload = json.loads(body.decode("utf-8"))
                    msg = payload["messages"][-1]["content"]
                    act = "next" if "下一首" in msg else ("previous" if "上一首" in msg else "pause")
                    return 200, json.dumps({
                        "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                            {"id": "tc1", "type": "function", "function": {"name": "media_control", "arguments": json.dumps({"action": act})}}
                        ]}}]
                    }).encode("utf-8")

                key_file = os.path.join(td, "llm.key")
                with open(key_file, "w", encoding="utf-8") as kf:
                    kf.write("test-openai-key\n")
                os.chmod(key_file, 0o600)
                ag = LlmDirectAgent(
                    api="openai", openai_base_url="http://127.0.0.1:9999/v1", openai_api_key_file=key_file,
                    openai_http_post=_fake_oai, ytlite_client=_FakeYtClient(), media_queue=rt.media_queue, playback_actor=actor,
                )
                # Also verify Gemini Vertex path routes media_control through _execute_media_control
                class _FakeVertex:
                    def generate_content(self, _payload, **_kw):
                        return {"candidates": [{"content": {"role": "model", "parts": [{"functionCall": {"name": "media_control", "args": {"action": "next"}}}]}}]}
                    def probe(self):
                        return True, None
                ag_gem = LlmDirectAgent(
                    api="vertex", vertex_client=_FakeVertex(),
                    ytlite_client=_FakeYtClient(), media_queue=rt.media_queue, playback_actor=actor,
                )
                rep_gem_next = ag_gem.handle(TurnRequest.new(text="換下一首歌", session_id="s-gem1", device_id=devid))
                self.assertEqual((rep_gem_next.domain, rep_gem_next.intent), ("music", "play_audio"))
                self.assertIn("/ainirobot/yt/", rep_gem_next.audio_url or "")
                self.assertEqual(actor.get_snapshot(devid)["current_index"], 1)
                actor.jump_to(devid, 0, source="portal")

                rep_next = ag.handle(TurnRequest.new(text="播放下一首", session_id="s-mc1", device_id=devid))
                self.assertEqual((rep_next.domain, rep_next.intent), ("music", "play_audio"))
                self.assertIn("/ainirobot/yt/", rep_next.audio_url or "")
                self.assertEqual(actor.get_snapshot(devid)["current_index"], 1)

                rep_prev = ag.handle(TurnRequest.new(text="播放上一首", session_id="s-mc2", device_id=devid))
                self.assertIn("/ainirobot/yt/", rep_prev.audio_url or "")
                self.assertEqual(actor.get_snapshot(devid)["current_index"], 0)

                rep_pause = ag.handle(TurnRequest.new(text="暫停一下", session_id="s-mc3", device_id=devid))
                self.assertEqual(rep_pause.commands[0].name, "pause")
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "paused")

                # Zero-AI resume & stop route through actor
                nlu.dispatch_turn(sid="sz1", source="asr", text="繼續播放", device_id=devid)
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "playing")

                # NLU key_next -> index 1; auto_next at last track (sequential) -> stopped!
                ip_kn, meta_kn = nlu.dispatch_turn(sid="sk1", source="invoke", text="", intent_raw=json.dumps([{"intent": "key_next"}]), device_id=devid)
                self.assertEqual(meta_kn["turn_status"], "media_queue")
                self.assertIn("/ainirobot/yt/", ip_kn["answer"]["audio"])
                self.assertEqual(actor.get_snapshot(devid)["current_index"], 1)

                _, meta_an = nlu.dispatch_turn(sid="sa1", source="invoke", text="", intent_raw=json.dumps([{"intent": "auto_next"}]), device_id=devid)
                self.assertEqual(meta_an["turn_status"], "auto_next")
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "stopped")
            finally:
                rt.close()
        finally:
            nlu.configure(agent=orig_nlu[0], turn_store=orig_nlu[1], conversation=orig_nlu[2], hook=orig_nlu[3], portal=orig_nlu[4], media_queue=orig_nlu[5], device_id=orig_nlu[6])
            shutil.rmtree(td, ignore_errors=True)

    def test_m34_mqtt_control_unifies_playback_and_tts_broadcast(self) -> None:
        td = _scratch_dir("m34-mqtt")
        try:
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32))
            broker = _FakeBroker(online=True)
            rt.set_mqtt_broker(broker)
            try:
                owner = rt.auth.create_user("m34_own", "StrongPass!123", role="owner")
                devid = "dev-m34"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.playback_actor.set_queue(devid, _tracks(3), play_state="playing", source="portal")

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="pause")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "paused")

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="play")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="next")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["current_index"], 1)

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="prev")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["current_index"], 0)

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="tts_broadcast", payload={"text": "早安您好"})
                self.assertEqual((rt.playback_actor.get_snapshot(devid)["media_state"], rt.playback_actor.get_snapshot(devid)["interrupt_state"]), ("interrupted", "tts_broadcast"))

                res_vol = send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="vol_set", payload={"volume": 7})
                self.assertEqual(res_vol["volume"], 7)

                send_device_mqtt_control(rt, user_id=owner.user_id, devid=devid, command="stop")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "stopped")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_m32b_m32c_dd8_play_then_open_mic_and_closed_loop_nag(self) -> None:
        td = _scratch_dir("m32-dd8")
        orig_main = (srv_main.PORTAL_RUNTIME, srv_main.YTLITE_CLIENT, srv_main.MEDIA_QUEUE)
        orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)
        orig_logs = (http1.LOG, h2tts.LOG)
        log_events: list[dict] = []

        class _CapLog:
            def write(self, ev: dict) -> None:
                log_events.append(dict(ev))

        try:
            cap = _CapLog()
            http1.LOG = cap
            h2tts.LOG = cap
            rt = PortalRuntime(_make_cfg(td), master_key=os.urandom(32), ytlite_client=_FakeYtClient())
            sched_logs: list[dict] = []
            rt.alarm_scheduler = AlarmNagScheduler(rt, log_fn=sched_logs.append, audio_followup_delay_s=0.0, default_audio_playback_s=15.0)
            broker = _FakeBroker(online=True)
            rt.set_mqtt_broker(broker)
            srv_main.PORTAL_RUNTIME, srv_main.YTLITE_CLIENT, srv_main.MEDIA_QUEUE = rt, rt.ytlite_client, rt.media_queue
            nlu.configure(portal=rt, media_queue=rt.media_queue)
            try:
                owner = rt.auth.create_user("dd8_own", "StrongPass!123", role="owner")
                devid = "062201830002658"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.playback_actor.set_queue(devid, _tracks(2), play_state="playing", source="portal")

                al_yt = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:00", repeat_mask="daily",
                    label="晨跑", ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ",
                    alarm_mode="nag", nag_interval_s=15, nag_max_attempts=4,
                )
                t0 = datetime(2026, 5, 11, 23, 0, 0, tzinfo=timezone.utc)  # 07:00 Taipei
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t0)["dispatched"], 1)
                self.assertEqual((rt.playback_actor.get_snapshot(devid)["media_state"], rt.playback_actor.get_snapshot(devid)["interrupt_state"]), ("interrupted", "alarm_nag"))

                # Step 1 (DD-8a): answer.type="A" must NEVER carry is_middle_result / is_timeout
                yt_sent = broker.published[-1][3]["value"]["text"]
                resp_a = h2tts.text_asr(Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "sa", "text": yt_sent}).encode(), "", {}))
                ip_a = json.loads(json.loads(resp_a.body)["asr_content"]["resource"])
                self.assertEqual((ip_a["answer"]["type"], ip_a.get("is_middle_result"), ip_a.get("is_timeout")), ("A", None, None))

                # Defensive guard: even open_mic=True preview NEVER attaches open_mic flags to answer.type="A"
                h2tts.register_pending_yt_preview(f"{h2tts.YT_PREVIEW_SENTINEL_PREFIX}forceA", "http://192.168.50.12/ainirobot/yt/x.m4a", open_mic=True)
                resp_a2 = h2tts.text_asr(Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "sa2", "text": f"{h2tts.YT_PREVIEW_SENTINEL_PREFIX}forceA"}).encode(), "", {}))
                ip_a2 = json.loads(json.loads(resp_a2.body)["asr_content"]["resource"])
                self.assertEqual((ip_a2["answer"]["type"], ip_a2.get("is_middle_result"), ip_a2.get("is_timeout")), ("A", None, None))

                # Step 2 (DD-8a): /ainirobot/alarm/{id}.m4a EOF triggers follow-up TTS prompt (type="T", 1, 1)
                media_resp = srv_main.alarm_ringtone_proxy(Request("media", "127.0.0.1", "GET", f"/ainirobot/alarm/{al_yt['alarm_id']}.m4a", {}, {}, b"", "", {}))
                b"".join(media_resp.stream)
                tts_prompt = broker.published[-1][3]["value"]["text"]
                self.assertIn("請說知道了關閉提醒", tts_prompt)
                resp_t = h2tts.text_asr(Request("tts", "127.0.0.1", "POST", "/text-asr/v1", {}, {}, json.dumps({"sid": "st", "text": tts_prompt}).encode(), "", {}))
                ip_t = json.loads(json.loads(resp_t.body)["asr_content"]["resource"])
                self.assertEqual((ip_t["answer"]["type"], ip_t.get("is_middle_result"), ip_t.get("is_timeout")), ("T", 1, 1))

                # DD-8b: effective cooldown floor >= playback (15s) + listen_window (12s) = 27s (> nag_interval_s=15)
                self.assertEqual(rt.alarm_scheduler.tick(now_dt=t0 + timedelta(seconds=20))["dispatched"], 0)
                # Another due alarm during active nag_listening window is deferred with NAG_LISTEN_WINDOW_ACTIVE
                rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:00", repeat_mask="daily",
                    label="第二鬧鐘", ringtone_type="tts", ringtone_source="喝水", alarm_mode="nag", nag_interval_s=15,
                )
                defer_res = rt.alarm_scheduler.tick(now_dt=t0 + timedelta(seconds=10))
                self.assertEqual(defer_res["deferred_listen_window"], 1)
                self.assertTrue(any(e.get("outcome") == "NAG_LISTEN_WINDOW_ACTIVE" for e in sched_logs))

                # DD-8c: ASR wakeup acks nag, keeps music paused (resume_eligible=False), emits structured observability log
                _, h_summ = h2asr.respond_packets([{"header": {"sid": "sw", "protocol": "200", "deviceid": devid, "idx": -1}, "header_err": None, "audio": b"", "audio_len": 0}])
                self.assertEqual((h_summ["ptc"], h_summ["nag_ack_count"], h_summ["nag_ack_reason"]), ("200", 1, "wake_ptc_200"))
                self.assertFalse(rt.alarm_scheduler.has_active_nags(devid))
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "paused")

                # Late EOF after ack or epoch change must not re-fire
                self.assertFalse(rt.alarm_scheduler.on_alarm_audio_eof(al_yt["alarm_id"]))
                # Epoch bump also fences stale pending audio nag follow-up cleanly
                al_ep = rt.box_controls.create_alarm(
                    user_id=owner.user_id, devid=devid, time_hhmm="07:05", repeat_mask="daily",
                    label="測試Epoch", ringtone_type="youtube", ringtone_source="dQw4w9WgXcQ", alarm_mode="nag",
                )
                rt.alarm_scheduler.tick(now_dt=datetime(2026, 5, 11, 23, 5, 0, tzinfo=timezone.utc))
                rt.playback_actor.stop(devid, source="portal")  # bumps epoch_id
                self.assertFalse(rt.alarm_scheduler.on_alarm_audio_eof(al_ep["alarm_id"]))
                self.assertTrue(any(e.get("kind") == "h2asr_nag_observability" and e.get("nag_ack_count") == 1 for e in log_events))
                self.assertTrue(any(e.get("kind") == "text_asr_open_mic" and e.get("answer_type") == "A" and e.get("open_mic") is False for e in log_events))
                self.assertTrue(any(e.get("kind") == "text_asr_open_mic" and e.get("answer_type") == "T" and e.get("open_mic") is True for e in log_events))
            finally:
                rt.close()
        finally:
            http1.LOG, h2tts.LOG = orig_logs
            srv_main.PORTAL_RUNTIME, srv_main.YTLITE_CLIENT, srv_main.MEDIA_QUEUE = orig_main
            nlu.configure(agent=orig_nlu[0], turn_store=orig_nlu[1], conversation=orig_nlu[2], hook=orig_nlu[3], portal=orig_nlu[4], media_queue=orig_nlu[5], device_id=orig_nlu[6])
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
