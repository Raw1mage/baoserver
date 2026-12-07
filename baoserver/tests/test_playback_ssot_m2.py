"""Unit & integration tests for M2 SSOT telemetry pipeline, debounce/EOF, RangeAudioProxy error hook, and MQTT CONNECT reset."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import struct
import threading
import time
import unittest

from baoserver import main as srv_main
from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.core.playback_actor import DevicePlaybackActor
from baoserver.edge import h2asr, nlu
from baoserver.edge.http1 import Request
from baoserver.edge.mqtt_broker import MqttDownlinkBroker, encode_mqtt_str, encode_remaining_length, read_mqtt_packet
from baoserver.edge.nlu_transport import extract_playback_status_report, ingest_business_status_notification
from baoserver.portal.mqtt_store import compute_aliyun_hmacsha1_password
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.range_proxy import RangeAudioProxy, ResolvedStreamUrl, UpstreamSegmentResponse, stream_ytlite_video
from baoserver.providers.media.ytlite import YtliteError


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-ssot-m2-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _tracks(n: int = 3) -> list[MediaTrack]:
    return [MediaTrack(video_id=f"vidM2Test0{i}", title=f"Song {i}", author="Artist", length_seconds=120 + i) for i in range(n)]


def _build_mqtt_connect(client_id: str, username: str, password: str) -> bytes:
    var = encode_mqtt_str("MQTT") + bytes([0x04, 0xC2]) + struct.pack("!H", 60)
    payload = encode_mqtt_str(client_id) + encode_mqtt_str(username) + encode_mqtt_str(password)
    body = var + payload
    return bytes([0x10]) + encode_remaining_length(len(body)) + body


def _make_seg(status: int, body: bytes, *, headers: dict[str, str] | None = None, read_limit: int | None = None) -> UpstreamSegmentResponse:
    state = {"pos": 0, "emitted": 0}

    def _read(n: int = -1) -> bytes:
        if read_limit is not None and state["emitted"] >= read_limit:
            return b""
        if state["pos"] >= len(body):
            return b""
        take = len(body) - state["pos"] if (n is None or n < 0) else min(int(n), len(body) - state["pos"])
        if read_limit is not None:
            take = min(take, read_limit - state["emitted"])
        if take <= 0:
            return b""
        out = body[state["pos"] : state["pos"] + take]
        state["pos"] += take
        state["emitted"] += take
        return out

    return UpstreamSegmentResponse(status=status, headers=headers or {}, read_fn=_read, close_fn=lambda: None)


class PlaybackSsotM2Test(unittest.TestCase):
    def test_m21_business_label_extracts_exact_method_on_non_ascii_text(self) -> None:
        raw_rep = json.dumps([{"intent": "BizInverseControl.reportStatus", "slots": [{"action": "0"}]}], ensure_ascii=False)
        raw_upd = json.dumps([{"intent": "BizSpeaker.updateStatus", "slots": [{"action": "0"}]}], ensure_ascii=False)
        raw_split = json.dumps({"domain": "BizInverseControl", "intent": "reportStatus"}, ensure_ascii=False)
        raw_unk = json.dumps([{"domain": "BizCustom", "intent": "foo bar"}], ensure_ascii=False)
        raw_user = json.dumps([{"domain": "music", "intent": "play"}], ensure_ascii=False)

        self.assertEqual(nlu.business_label("音箱", raw_rep), "BizInverseControl.reportStatus")
        self.assertEqual(nlu.business_label("音箱", raw_upd), "BizSpeaker.updateStatus")
        self.assertEqual(nlu.business_label("音箱", raw_split), "BizInverseControl.reportStatus")
        self.assertEqual(nlu.business_label("音箱", raw_unk), "BizCustom.*")
        self.assertIsNone(nlu.business_label("播放周杰倫的歌", raw_user))
        self.assertIsNone(nlu.business_label("no_TTS", ""))

    def test_m22_m23_slots_telemetry_debounce_suppression_wakeup_and_update_status_eof(self) -> None:
        td = _scratch_dir("m2-tele")
        old_portal = nlu.PORTAL
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            now_box = [100.0]
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            rt.playback_actor._clock = lambda: now_box[0]
            rt.playback_actor._debounce_s = 0.05
            rt.playback_actor._wakeup_suppress_s = 3.0
            try:
                owner = rt.auth.create_user("m2_owner", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                nlu.PORTAL = rt

                # 1) Parse slots[0] reportStatus action="0" + volume/mic/bt/action_vod
                raw_pause = json.dumps([{
                    "intent": "BizInverseControl.reportStatus",
                    "slots": [{
                        "action": "0",
                        "action_key": "play_pause",
                        "volume": "7",
                        "mic_status": "1",
                        "bluetooth_status": "0",
                        "action_vod": "vod-xyz",
                    }],
                }])
                rep = extract_playback_status_report("BizInverseControl.reportStatus", raw_pause)
                self.assertIsNotNone(rep)
                self.assertEqual(rep["action"], "0")
                self.assertEqual(rep["play_state"], "paused")
                self.assertEqual(rep["action_key"], "play_pause")
                self.assertEqual(rep["volume"], 7)
                self.assertEqual(rep["mic_status"], "1")
                self.assertEqual(rep["bluetooth_status"], "0")
                self.assertEqual(rep["action_vod"], "vod-xyz")
                self.assertFalse(rep["is_update_status"])

                # Start 2-track queue via actor
                rt.playback_actor.set_queue(devid, _tracks(2), play_state="playing", source="portal")

                # 2) Preload suppression blocks action="0" debounce & pauses nothing
                rt.playback_actor.mark_preload_window(devid, duration_s=3.0)
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_pause)
                time.sleep(0.08)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")
                ctrl = rt.mqtt_store.get_control_state(devid)
                self.assertEqual(ctrl["volume"], 7)
                self.assertTrue(ctrl["mic_muted"])

                # 3) Outside suppress windows, action="0" debounces before transitioning to paused; action="1" cancels debounce
                now_box[0] = 110.0
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_pause)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")  # not yet expired
                raw_play = json.dumps([{"intent": "BizInverseControl.reportStatus", "slots": [{"action": "1", "mic_status": "0", "volume": 5}]}])
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_play)
                time.sleep(0.08)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")
                self.assertEqual(rt.mqtt_store.get_control_state(devid)["volume"], 5)
                self.assertFalse(rt.mqtt_store.get_control_state(devid)["mic_muted"])

                # Now let action="0" debounce fire completely -> paused in RAM & SQLite
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_pause)
                time.sleep(0.09)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "paused")
                self.assertEqual(rt.playlists.get_playback_state(devid)["media_state"], "paused")

                # action="1" immediately resumes playing
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_play)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")

                # 4) h2asr wakeup ptc="200" invokes interrupt_start(devid, "wakeup") + suppresses action="0"
                pkt = {"header": {"deviceid": devid, "protocol": "200", "sid": "wake-s1", "idx": -1}, "audio": b"", "audio_len": 0, "header_err": None}
                _res_ip, res_w = h2asr.respond_packets([pkt])
                self.assertEqual(res_w["reply_kind"], "wakeup_ack")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "interrupted")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["interrupt_state"], "wakeup")
                self.assertEqual(rt.playback_actor.interrupt_end(devid, "wakeup")["media_state"], "playing")
                # During 3s wakeup window, transient action="0" is suppressed
                now_box[0] = 111.0
                ingest_business_status_notification(rt, devid, "BizInverseControl.reportStatus", raw_pause)
                time.sleep(0.08)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "playing")

                # 5) 60s BizSpeaker.updateStatus(action="0"): paused if has_next, stopped if at last track
                now_box[0] = 120.0
                raw_upd0 = json.dumps([{"intent": "BizSpeaker.updateStatus", "slots": [{"action": "0"}]}])
                ingest_business_status_notification(rt, devid, "BizSpeaker.updateStatus", raw_upd0)
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["media_state"], "paused")

                # Jump to last track (has_next=False) -> updateStatus(action="0") transitions to stopped
                rt.playback_actor.jump_to(devid, 1)
                ingest_business_status_notification(rt, devid, "BizSpeaker.updateStatus", raw_upd0)
                snap_end = rt.playback_actor.get_snapshot(devid)
                self.assertEqual(snap_end["media_state"], "stopped")
                self.assertEqual(snap_end["play_state"], "stopped")
            finally:
                rt.close()
        finally:
            nlu.PORTAL = old_portal
            shutil.rmtree(td, ignore_errors=True)

    def test_m24_range_proxy_error_callback_epoch_isolation_and_eof_hook(self) -> None:
        td = _scratch_dir("m2-proxy")
        old_main = (srv_main.MEDIA_QUEUE, srv_main.YTLITE_CLIENT, srv_main.PORTAL_RUNTIME)
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt.auth.create_user("m2_px", "StrongPass!123", role="owner")
                devid = "062201830002658"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                actor = rt.playback_actor

                r_q = actor.set_queue(devid, _tracks(2), play_state="playing")
                ep1, tok1 = r_q.snapshot["epoch_id"], r_q.token
                # Token bound to (devid, epoch_id)
                self.assertEqual(rt.media_queue.resolve_token_context(tok1), (_tracks(2)[0].video_id, devid, ep1))

                eof_events: list[dict] = []
                err_events: list[dict] = []
                payload = b"ABCD" * 32

                # Clean full stream triggers on_stream_eof with devid/epoch/token metadata
                proxy_ok = RangeAudioProxy(
                    lambda vid: ResolvedStreamUrl(video_id=vid, url="https://cdn.example/ok.m4a", content_length=len(payload)),
                    open_segment_fn=lambda *_a, **_kw: _make_seg(200, payload),
                    on_stream_error=err_events.append,
                    on_stream_eof=eof_events.append,
                )
                stream_ok = proxy_ok.open_audio_stream(_tracks(2)[0].video_id, devid=devid, epoch_id=ep1, stream_token=tok1)
                self.assertEqual(b"".join(stream_ok.iter_chunks()), payload)
                self.assertEqual(err_events, [])
                self.assertEqual(len(eof_events), 1)
                self.assertEqual((eof_events[0]["devid"], eof_events[0]["epoch_id"], eof_events[0]["token"]), (devid, ep1, tok1))

                # Step to epoch 2; stale epoch 1 error must be ignored cleanly
                r_n = actor.next_track(devid)
                ep2, tok2 = r_n.snapshot["epoch_id"], r_n.token
                self.assertGreater(ep2, ep1)

                proxy_504 = RangeAudioProxy(
                    lambda vid: ResolvedStreamUrl(video_id=vid, url="https://cdn.example/to.m4a", content_length=len(payload)),
                    open_segment_fn=lambda *_a, **_kw: (_ for _ in ()).throw(YtliteError("timeout", "upstream 504", http_status=504)),
                    on_stream_error=lambda ev: actor.report_stream_error(ev["devid"], epoch_id=ev["epoch_id"], error_code=ev["error_code"]),
                )
                with self.assertRaises(YtliteError):
                    proxy_504.open_audio_stream(_tracks(2)[0].video_id, devid=devid, epoch_id=ep1, stream_token=tok1)
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "playing")

                # Active epoch 2 terminal short-read 502 error transitions playing -> error
                proxy_mid_fail = RangeAudioProxy(
                    lambda vid: ResolvedStreamUrl(video_id=vid, url="https://cdn.example/fail.m4a", content_length=len(payload)),
                    open_segment_fn=lambda _u, s, e, *_a: _make_seg(
                        206,
                        payload[s or 0 :],
                        headers={"content-range": f"bytes {s or 0}-{len(payload)-1}/{len(payload)}"},
                        read_limit=16 if (s or 0) == 0 else 0,
                    ),
                    on_stream_error=lambda ev: actor.report_stream_error(ev["devid"], epoch_id=ev["epoch_id"], error_code=ev["error_code"]),
                )
                s_fail = proxy_mid_fail.open_audio_stream(_tracks(2)[1].video_id, devid=devid, epoch_id=ep2, stream_token=tok2)
                with self.assertRaises(YtliteError):
                    list(s_fail.iter_chunks())
                snap_err = actor.get_snapshot(devid)
                self.assertEqual(snap_err["media_state"], "error")
                self.assertEqual(snap_err["play_state"], "stopped")
                self.assertEqual(snap_err["error_code"], "upstream_short_read")

                # main.ytlite_media_proxy forwards (devid, epoch_id, playback_actor) cleanly on 504
                r_q3 = actor.set_queue(devid, _tracks(1), play_state="playing")
                tok3 = r_q3.token

                class _Client504:
                    def is_enabled(self): return True
                    def open_audio_stream(self, video_id, **_kw):
                        raise YtliteError("timeout", "cdn timeout", http_status=504)

                srv_main.MEDIA_QUEUE = rt.media_queue
                srv_main.YTLITE_CLIENT = _Client504()
                srv_main.PORTAL_RUNTIME = rt
                req = Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{tok3}.m4a", {}, {}, b"", "", {})
                resp = srv_main.ytlite_media_proxy(req)
                self.assertEqual(resp.status, 504)
                self.assertEqual(actor.get_snapshot(devid)["media_state"], "error")
                self.assertEqual(actor.get_snapshot(devid)["error_code"], "timeout")
            finally:
                rt.close()
        finally:
            srv_main.MEDIA_QUEUE, srv_main.YTLITE_CLIENT, srv_main.PORTAL_RUNTIME = old_main
            shutil.rmtree(td, ignore_errors=True)

    def test_m25_mqtt_fresh_connect_resets_playing_preserving_queue_and_index(self) -> None:
        td = _scratch_dir("m2-mqtt")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt.auth.create_user("m2_mq", "StrongPass!123", role="owner")
                devid = "062201830002659"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                cred = rt.mqtt_store.provision_device(devid)

                # Device at track index 1 in playing state, then interrupted -> fresh CONNECT resets -> stopped & preserves queue/index
                rt.playback_actor.set_queue(devid, _tracks(3), current_index=1, play_state="playing")
                self.assertEqual(rt.playback_actor.get_snapshot(devid)["current_index"], 1)

                reset_ev = threading.Event()

                def _on_connect(d: str) -> None:
                    rt.playback_actor.handle_mqtt_connect_reset(d)
                    reset_ev.set()

                broker = MqttDownlinkBroker(
                    bind="127.0.0.1",
                    port=0,
                    allow_insecure_dev=True,
                    store_port=rt.mqtt_store,
                    on_device_connect_fn=_on_connect,
                )
                ts = str(int(time.time() * 1000))
                cid = f"{cred['device_name']}&{cred['product_key']}|securemode=3,signmethod=hmacsha1,timestamp={ts}|"
                uname = f"{cred['device_name']}&{cred['product_key']}"
                pwd = compute_aliyun_hmacsha1_password(
                    product_key=cred["product_key"],
                    device_name=cred["device_name"],
                    device_secret=cred["device_secret"],
                    timestamp=ts,
                )
                port = broker.start()
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
                        sock.sendall(_build_mqtt_connect(cid, uname, pwd))
                        ptype, _flags, body = read_mqtt_packet(sock)
                        self.assertEqual(ptype, 2)
                        self.assertEqual(body, b"\x00\x00")
                    self.assertTrue(reset_ev.wait(timeout=3.0))
                finally:
                    broker.close()

                snap = rt.playback_actor.get_snapshot(devid)
                self.assertEqual(snap["media_state"], "stopped")
                self.assertEqual(snap["play_state"], "stopped")
                self.assertEqual(snap["current_index"], 1)
                self.assertEqual(snap["track_count"], 3)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_m26_bluetooth_status_propagates_to_mqtt_store_status_and_sse(self) -> None:
        td = _scratch_dir("m2-bt")
        try:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt.auth.create_user("m2_bt", "StrongPass!123", role="owner")
                tok, _sctx = rt.sessions.create_session(owner.user_id)
                devid = "062201830002659"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                router = PortalRouter(rt)
                hdrs = {"Cookie": f"bao_sid={tok}"}

                stop_ev = threading.Event()
                sse_events: list[dict] = []
                got_bt_on = threading.Event()
                got_bt_off = threading.Event()

                def _consume() -> None:
                    for chunk in rt.playback_event_bus.subscribe(devid, stop_event=stop_ev, keepalive_s=0.05):
                        text = chunk.decode("utf-8", errors="ignore")
                        for line in text.splitlines():
                            if line.startswith("data: "):
                                obj = json.loads(line[6:])
                                sse_events.append(obj)
                                bt = (obj.get("mqtt") or {}).get("bluetooth_connected")
                                if bt is True:
                                    got_bt_on.set()
                                elif bt is False and got_bt_on.is_set():
                                    got_bt_off.set()

                th = threading.Thread(target=_consume, daemon=True)
                th.start()
                try:
                    time.sleep(0.05)
                    ingest_business_status_notification(
                        rt,
                        devid,
                        "BizInverseControl.reportStatus",
                        json.dumps([{"intent": "BizInverseControl.reportStatus", "slots": [{"volume": "7", "mic_status": "0", "bluetooth_status": "1"}]}]),
                    )
                    self.assertTrue(got_bt_on.wait(timeout=3.0), f"expected BT connected in SSE bus: {sse_events}")
                    r1 = router.handle("GET", f"/api/portal/devices/{devid}/mqtt/status", hdrs, b"")
                    self.assertEqual(r1.status, 200)
                    mq1 = json.loads(r1.body)["mqtt"]
                    self.assertTrue(mq1["bluetooth_connected"])
                    self.assertEqual(mq1["bluetooth_status"], "1")
                    self.assertEqual(mq1["volume"], 7)

                    ingest_business_status_notification(
                        rt,
                        devid,
                        "BizInverseControl.reportStatus",
                        json.dumps([{"intent": "BizInverseControl.reportStatus", "slots": [{"bluetooth_status": "0"}]}]),
                    )
                    self.assertTrue(got_bt_off.wait(timeout=3.0), f"expected BT disconnected in SSE bus: {sse_events}")
                    r2 = router.handle("GET", f"/api/portal/devices/{devid}/mqtt/status", hdrs, b"")
                    self.assertEqual(r2.status, 200)
                    mq2 = json.loads(r2.body)["mqtt"]
                    self.assertFalse(mq2["bluetooth_connected"])
                    self.assertEqual(mq2["bluetooth_status"], "0")
                finally:
                    stop_ev.set()
                    th.join(timeout=2.0)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
