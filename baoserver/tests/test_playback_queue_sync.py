"""Regression tests for FIX-playback-queue-sync: timeout guard, shuffle reset, Zero-AI sync, voice history, and Range retry."""
from __future__ import annotations

import os
import secrets
import tempfile
import threading
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.agent.ytlite_tool import YtliteTurnPolicy, execute_play_audio_program
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.media_models import MediaTrack
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.rules import parse_device_command
from baoserver.core.turns import TurnRequest, TurnStore
from baoserver.edge import nlu
from baoserver.portal.runtime import PortalRuntime
from baoserver.providers.media.range_proxy import RangeAudioProxy, ResolvedStreamUrl, UpstreamSegmentResponse
from baoserver.providers.media.ytlite import YtliteError
from baoserver.providers.vertex_transport import VertexGenerateContentClient


class _FakeSlowSearchYtlite:
    def __init__(self, tracks: list[MediaTrack], *, delay_s: float = 0.0) -> None:
        self.tracks = list(tracks)
        self.delay_s = delay_s
        self.searched: list[str] = []
        self.search_done = threading.Event()

    def is_enabled(self) -> bool:
        return True

    def configure_runtime(self, **_kwargs) -> None:
        return None

    def search(self, query: str, **_kwargs):
        self.searched.append(query)
        if self.delay_s > 0:
            threading.Event().wait(self.delay_s)
        self.search_done.set()
        return list(self.tracks)


def _dummy_vertex_client(td: str) -> VertexGenerateContentClient:
    priv = Ed25519PrivateKey.generate()
    key_path = os.path.join(td, "ed25519.key")
    with open(key_path, "wb") as f:
        f.write(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(key_path, 0o600)
    return VertexGenerateContentClient(
        mode="cmsgw_relay",
        base_url="http://127.0.0.1:9999",
        client_id="test",
        auth_mode="ed25519",
        ed25519_key_file=key_path,
        location="global",
        model="gemini-3-flash-preview",
        http_post=lambda *_a, **_kw: (200, b"{}"),
    )


class _SlowPlayLlmAgent(LlmDirectAgent):
    def _handle_vertex(self, request: TurnRequest):
        return self._execute_play_audio_program({"query": request.transcript.text}, device_id=request.device.id, request=request)

    def _handle_gemini_ai_studio(self, request: TurnRequest, **_kwargs):
        return self._execute_play_audio_program({"query": request.transcript.text}, device_id=request.device.id, request=request)


def _make_fake_seg(status: int, body: bytes, *, headers: dict[str, str] | None = None, read_limit: int | None = None) -> UpstreamSegmentResponse:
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


class PlaybackQueueSyncRegressionTest(unittest.TestCase):
    def test_post_timeout_cancel_prevents_queue_state_and_history_mutation(self) -> None:
        old_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            yt = _FakeSlowSearchYtlite([MediaTrack(video_id="cow12345678", title="我是一只牛", author="Kids")], delay_s=0.7)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=yt)
            try:
                owner = rt.auth.create_user("owner_to", "StrongPass!123", role="owner", host_quota_entitled=True)
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                slot = rt.credentials.create_slot(user_id=owner.user_id, provider_kind="gemini_ai_studio", label="test-slot", api_key="test-placeholder-key")
                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"llm_slot_id": slot.slot_id})
                agent = _SlowPlayLlmAgent(
                    api="vertex",
                    vertex_client=_dummy_vertex_client(td),
                    ytlite_client=yt,
                    media_queue=rt.media_queue,
                    ytlite_policy_fn=rt.resolve_llm_ytlite_policy,
                    ytlite_playlist_provider_fn=rt.playlists.get_tracks_for_voice,
                    ytlite_play_mode_fn=rt.set_device_play_mode,
                    ytlite_record_history_fn=rt.playlists.record_history,
                )
                conv = ConversationManager(final_time_out_ms=1000, send_margin_ms=500, late_capture_timeout_s=3.0)
                store = TurnStore()
                nlu.configure(agent=agent, turn_store=store, conversation=conv, device_id=devid, portal=rt, media_queue=rt.media_queue)

                ip, meta = nlu.dispatch_turn(sid="s-timeout", source="asr", text="播放我是一只牛", device_id=devid, deadline_ms=500)
                self.assertEqual(meta["turn_status"], "timed_out")
                self.assertIn("這題我想一下", ip["answer"]["text"])

                # Wait until background search has definitely completed after D-2 deadline
                self.assertTrue(yt.search_done.wait(timeout=3.0))
                conv.wait_late_capture(meta["turn_id"], timeout_s=3.0)

                self.assertFalse(rt.media_queue.has_active_queue(devid))
                self.assertIsNone(rt.playlists.get_playback_state(devid))
                self.assertEqual(rt.playlists.list_history(owner.user_id), [])

                # Follow-up "剛剛呢" must not serve an orphaned/stale audio stream
                ip_rep, meta_rep = nlu.dispatch_turn(sid="s-replay", source="asr", text="剛剛呢", device_id=devid)
                self.assertTrue(meta_rep["replayed"])
                self.assertIsNone((ip_rep.get("answer") or {}).get("audio"))
                self.assertFalse(rt.media_queue.has_active_queue(devid))
            finally:
                rt.close()
                nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID = old_nlu

    def test_sticky_shuffle_reset_and_short_alias_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            cow_tracks = [
                MediaTrack(video_id="cow12345671", title="我是一只牛", author="Kids"),
                MediaTrack(video_id="cow12345672", title="牛牛第二首", author="Kids"),
                MediaTrack(video_id="cow12345673", title="牛牛第三首", author="Kids"),
            ]
            yt = _FakeSlowSearchYtlite(cow_tracks)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), ytlite_client=yt)
            try:
                owner = rt.auth.create_user("owner_shuf", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                pl = rt.playlists.create_playlist(owner.user_id, name="熱門音樂", alias="音樂")
                rt.playlists.add_items(owner.user_id, pl["playlist_id"], [MediaTrack(video_id="old99999999", title="Old Song")])

                # Seed sticky shuffle state across RAM and SQLite
                rt.media_queue.set_queue(devid, [MediaTrack(video_id="old99999999", title="Old Song")], playlist_id=pl["playlist_id"], playlist_title="熱門音樂", play_mode="shuffle")
                rt.set_device_play_mode(devid, "shuffle")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_mode"], "shuffle")

                pol = rt.resolve_ytlite_turn_policy(devid)
                rep = execute_play_audio_program(
                    {"query": "我是一只牛的音樂"},
                    device_id=devid,
                    policy=pol,
                    ytlite_client=yt,
                    media_queue=rt.media_queue,
                    playlist_provider_fn=rt.playlists.get_tracks_for_voice,
                    play_mode_fn=rt.set_device_play_mode,
                    record_history_fn=rt.playlists.record_history,
                )
                # 2-char alias "音樂" must NOT hijack long query "我是一只牛的音樂"
                self.assertEqual(yt.searched, ["我是一只牛的音樂"])
                self.assertIn("/ainirobot/yt/", rep.audio_url or "")
                self.assertEqual(rt.media_queue.snapshot(devid)["current_track"]["video_id"], "cow12345671")

                # play_mode MUST reset from sticky shuffle to sequential in both RAM and SQLite
                self.assertEqual(rt.media_queue.snapshot(devid)["play_mode"], "sequential")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_mode"], "sequential")
                self.assertEqual(rt.media_queue.next_track(devid)[0].video_id, "cow12345672")

                # Explicit exact alias + shuffle mode still launches saved playlist in shuffle
                rep_pl = execute_play_audio_program(
                    {"query": "音樂", "play_mode": "隨機播放"},
                    device_id=devid,
                    policy=pol,
                    ytlite_client=yt,
                    media_queue=rt.media_queue,
                    playlist_provider_fn=rt.playlists.get_tracks_for_voice,
                    play_mode_fn=rt.set_device_play_mode,
                    record_history_fn=rt.playlists.record_history,
                )
                self.assertEqual(rep_pl.intent, "play_audio")
                self.assertEqual(rt.media_queue.snapshot(devid)["play_mode"], "shuffle")
                self.assertEqual(rt.media_queue.snapshot(devid)["playlist_id"], pl["playlist_id"])
                hist = rt.playlists.list_history(owner.user_id)
                self.assertEqual({h["video_id"] for h in hist}, {"old99999999", "cow12345671"})
                self.assertTrue(all(h["source"] == "speaker" for h in hist))
            finally:
                rt.close()

    def test_zero_ai_playback_sync_and_anchored_play_mode_regexes(self) -> None:
        # Anchored play-mode regexes match bare toggles, never "隨機播放 + song"
        for bare, exp_mode in (("隨機播放", "random"), ("切換成隨機播放模式。", "random"), ("單曲循環", "single"), ("順序播放", "sequential"), ("全部循環", "loop")):
            c = parse_device_command(bare)
            self.assertIsNotNone(c, bare)
            self.assertEqual(c["intent"], "set_play_mode", bare)
            self.assertEqual(c["slots"]["play_mode"], exp_mode, bare)
        for play_query in ("隨機播放我是一只牛", "單曲循環稻香", "順序播放早安音樂", "全部循環播放睡前故事"):
            self.assertIsNone(parse_device_command(play_query), f"Zero-AI must not steal {play_query!r}")

        old_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID)
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.ytlite.enabled = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt.auth.create_user("owner_zai", "StrongPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                rt.media_queue.set_queue(devid, [MediaTrack(video_id="trkSync0001", title="Sync Track", author="Ch")], play_state="playing")
                nlu.configure(agent=None, portal=rt, media_queue=rt.media_queue, device_id=devid)

                # "暫停。" syncs paused state, then "播放。" resumes mid-track via general_command/play
                nlu.dispatch_turn(sid="s-p1", source="asr", text="暫停。", device_id=devid)
                self.assertEqual(rt.media_queue.snapshot(devid)["play_state"], "paused")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_state"], "paused")

                ip_res, _ = nlu.dispatch_turn(sid="s-p2", source="asr", text="播放。", device_id=devid)
                self.assertEqual(ip_res["domain"], "general_command")
                self.assertEqual(ip_res["intent"], "play")
                self.assertEqual(rt.media_queue.snapshot(devid)["play_state"], "playing")

                # "停止。" syncs stopped state, then "播放。" plays current synced MEDIA_QUEUE track URL (not stale RAM)
                nlu.dispatch_turn(sid="s-p3", source="asr", text="停止。", device_id=devid)
                self.assertEqual(rt.media_queue.snapshot(devid)["play_state"], "stopped")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_state"], "stopped")

                ip_play_q, _ = nlu.dispatch_turn(sid="s-p4", source="asr", text="播放。", device_id=devid)
                self.assertEqual(ip_play_q["domain"], "music")
                self.assertEqual(ip_play_q["intent"], "play_audio")
                self.assertIn("/ainirobot/yt/", (ip_play_q.get("answer") or {}).get("audio") or "")
                self.assertEqual(rt.media_queue.snapshot(devid)["play_state"], "playing")
                self.assertEqual(len(rt.playlists.list_history(owner.user_id)), 1)

                # Zero-AI play-mode toggles sync both RAM and SQLite
                nlu.dispatch_turn(sid="s-m1", source="asr", text="隨機播放", device_id=devid)
                self.assertEqual(rt.media_queue.snapshot(devid)["play_mode"], "shuffle")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_mode"], "shuffle")
                nlu.dispatch_turn(sid="s-m2", source="asr", text="順序播放", device_id=devid)
                self.assertEqual(rt.media_queue.snapshot(devid)["play_mode"], "sequential")
                self.assertEqual(rt.playlists.get_playback_state(devid)["play_mode"], "sequential")
            finally:
                rt.close()
                nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.DEVICE_ID = old_nlu

    def test_range_proxy_short_read_range_continuation_retry(self) -> None:
        payload = bytes((i * 17) % 251 for i in range(256))
        logs: list[dict] = []
        opens: list[tuple[int | None, int | None, str]] = []

        def resolve_fn(vid: str) -> ResolvedStreamUrl:
            return ResolvedStreamUrl(video_id=vid, url="https://cdn.example/audio.m4a", content_length=len(payload))

        def open_seg(_url: str, start: int | None, end: int | None, _hdrs, method: str, _timeout: float) -> UpstreamSegmentResponse:
            opens.append((start, end, method))
            s = 0 if start is None else start
            e = len(payload) - 1 if end is None else min(end, len(payload) - 1)
            sliced = payload[s : e + 1]
            # First open aborts mid-stream at 100 bytes; retry at offset 100 delivers remaining 156 bytes cleanly
            limit = 100 if len(opens) == 1 else None
            return _make_fake_seg(206, sliced, headers={"content-range": f"bytes {s}-{e}/{len(payload)}"}, read_limit=limit)

        proxy = RangeAudioProxy(resolve_fn, open_segment_fn=open_seg, log_fn=logs.append)
        stream = proxy.open_audio_stream("ld5ZjqqJH24", method="GET")
        out = b"".join(stream.iter_chunks())
        self.assertEqual(out, payload)
        self.assertEqual(opens, [(0, 255, "GET"), (100, 255, "GET")])
        self.assertEqual(proxy.stats()["stream_retries"], 1)
        self.assertEqual(proxy.stats()["short_read_aborts"], 0)
        self.assertTrue(any(e.get("kind") == "ytlite.standalone.short_read_retry" and e.get("offset") == 100 for e in logs))

        # Non-zero offset returning HTTP 200 instead of 206 must fail fast cleanly with bad_upstream_range
        bad_opens = [0]

        def open_bad_retry(_url: str, start: int | None, end: int | None, _hdrs, _m: str, _t: float) -> UpstreamSegmentResponse:
            bad_opens[0] += 1
            if bad_opens[0] == 1:
                return _make_fake_seg(206, payload, headers={"content-range": f"bytes 0-255/{len(payload)}"}, read_limit=64)
            return _make_fake_seg(200, payload, headers={})

        bad_proxy = RangeAudioProxy(resolve_fn, open_segment_fn=open_bad_retry)
        bad_stream = bad_proxy.open_audio_stream("ld5ZjqqJH24", method="GET")
        with self.assertRaises(YtliteError) as ctx:
            b"".join(bad_stream.iter_chunks())
        self.assertEqual(ctx.exception.code, "bad_upstream_range")


if __name__ == "__main__":
    unittest.main()
