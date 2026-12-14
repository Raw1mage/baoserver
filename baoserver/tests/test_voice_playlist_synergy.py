"""Offline unit tests for agent port decoupling & voice playlist/play-mode synergy (W3-4)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent.hook import RuleTableHook, utterance
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.agent.ytlite_tool import (
    YtliteTurnPolicy,
    execute_play_audio_program,
    filter_blocked_tracks,
    format_media_prefs_prompt_hint,
    match_play_mode_fast_path,
    normalize_play_mode,
)
from baoserver.core.media_models import MediaTrack
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.turns import TurnRequest
from baoserver.providers.vertex_transport import VertexGenerateContentClient


class _DummyYtliteClient:
    def __init__(self, tracks=None):
        self.tracks = list(tracks or [])
        self.searched: list[str] = []

    def is_enabled(self) -> bool:
        return True

    def search(self, query: str, **_kwargs):
        self.searched.append(query)
        return list(self.tracks)


def _write_ed25519_key(directory: str) -> str:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = os.path.join(directory, "cmsgw-ed25519.key")
    with open(path, "wb") as f:
        f.write(pem)
    os.chmod(path, 0o600)
    return path


class AgentDecouplingAndVoicePlaylistSynergyTest(unittest.TestCase):
    def test_rule_table_hook_injected_and_default_command_parser(self):
        with tempfile.TemporaryDirectory() as td:
            rp = os.path.join(td, "rules.json")
            with open(rp, "w", encoding="utf-8") as f:
                json.dump({"utterances": [], "asr_default": {"kind": "none"}}, f)

            hook_default = RuleTableHook(path=rp, media_base="http://127.0.0.1/ainirobot")
            res_vol = hook_default.handle(utterance("s1", "asr", text="音量調大一點"))
            self.assertEqual(res_vol.get("kind"), "command")

            seen: list[str] = []
            hook_custom = RuleTableHook(
                path=rp,
                media_base="http://127.0.0.1/ainirobot",
                command_parser_fn=lambda txt: (seen.append(txt) or {"kind": "say", "text": "custom", "audio_url": "@media/ok.mp3"}),
            )
            res_custom = hook_custom.handle(utterance("s2", "asr", text="測試口令"))
            self.assertEqual(seen, ["測試口令"])
            self.assertEqual(res_custom["audio_url"], "http://127.0.0.1/ainirobot/ok.mp3")

    def test_play_mode_normalization_and_deterministic_fast_path(self):
        self.assertEqual(normalize_play_mode("單曲循環"), "repeat_one")
        self.assertEqual(normalize_play_mode("隨機播放"), "shuffle")
        self.assertEqual(normalize_play_mode("全部循環"), "repeat_all")
        self.assertEqual(normalize_play_mode("順序播放"), "sequential")
        self.assertEqual(match_play_mode_fast_path("切換成單曲循環"), "repeat_one")
        self.assertEqual(match_play_mode_fast_path("開啟隨機播放模式"), "shuffle")
        self.assertIsNone(match_play_mode_fast_path("隨機播放周杰倫的歌"))

    def test_saved_playlist_launch_filtering_and_mode_ports(self):
        mq = MediaQueueManager(ttl_s=3600)
        yt = _DummyYtliteClient()
        mode_events: list[tuple[str, str]] = []
        provider_calls: list[tuple[str, str]] = []

        pl_tracks = [
            MediaTrack(video_id="dQw4w9WgXc1", title="好聽故事一", author="說書人", author_id="UC_GOOD"),
            MediaTrack(video_id="dQw4w9WgXc2", title="廣告業配片段", author="贊助商", author_id="UC_AD"),
            MediaTrack(video_id="dQw4w9WgXc3", title="好聽故事二", author="說書人", author_id="UC_GOOD"),
        ]

        def playlist_provider(playlist_id: str = "", owner_user_id: str = "", device_id: str = ""):
            del owner_user_id, device_id
            provider_calls.append((playlist_id, "tracks"))
            if playlist_id == "pl-story":
                return pl_tracks
            return []

        policy = YtliteTurnPolicy(
            enabled=True,
            access_allowed=True,
            announce_track_title=True,
            owner_user_id="u-owner",
            blocked_rules=({"block_type": "keyword", "pattern": "廣告"},),
            saved_playlists=(
                {"playlist_id": "pl-story", "name": "睡前故事精選", "alias": "故事"},
            ),
        )
        hint = format_media_prefs_prompt_hint(policy)
        self.assertIn("故事(睡前故事精選)", hint)

        # Pure filter works without portal import
        kept, blocked = filter_blocked_tracks(pl_tracks, policy.blocked_rules)
        self.assertEqual(len(kept), 2)
        self.assertEqual(blocked, 1)

        # Launch saved playlist by alias + shuffle mode
        reply = execute_play_audio_program(
            {"query": "故事", "play_mode": "隨機播放"},
            device_id="bao-01",
            policy=policy,
            ytlite_client=yt,
            media_queue=mq,
            playlist_provider_fn=playlist_provider,
            play_mode_fn=lambda dev, mode: mode_events.append((dev, mode)),
        )
        self.assertEqual(reply.domain, "music")
        self.assertEqual(reply.intent, "play_audio")
        self.assertTrue(reply.has_next)
        self.assertIn("隨機播放", reply.speak_text)
        self.assertEqual(yt.searched, [])
        self.assertEqual(provider_calls, [("pl-story", "tracks")])
        self.assertEqual(mode_events, [("bao-01", "shuffle")])

        snap = mq.snapshot("bao-01")
        self.assertEqual(snap["playlist_id"], "pl-story")
        self.assertEqual(snap["playlist_title"], "睡前故事精選")
        self.assertEqual(snap["play_mode"], "shuffle")
        self.assertEqual(len(snap["tracks"]), 2)

        # Mode switch only call preserves queue and invokes play_mode_fn
        reply_mode = execute_play_audio_program(
            {"play_mode": "單曲循環"},
            device_id="bao-01",
            policy=policy,
            ytlite_client=yt,
            media_queue=mq,
            play_mode_fn=lambda dev, mode: mode_events.append((dev, mode)),
        )
        self.assertEqual(reply_mode.intent, "set_play_mode")
        self.assertIn("單曲循環", reply_mode.speak_text)
        self.assertEqual(mq.snapshot("bao-01")["play_mode"], "repeat_one")
        self.assertEqual(mode_events[-1], ("bao-01", "repeat_one"))

    def test_llm_direct_prompt_injection_llm_tool_and_deterministic_mode_toggle(self):
        mq = MediaQueueManager(ttl_s=3600)
        yt = _DummyYtliteClient()
        captured_prompts: list[str] = []
        mode_updates: list[tuple[str, str]] = []

        with tempfile.TemporaryDirectory() as td:
            key_path = _write_ed25519_key(td)

            def fake_post(url, body, headers, timeout_s, max_bytes):
                del url, headers, timeout_s, max_bytes
                payload = json.loads(body.decode("utf-8"))["body"]
                captured_prompts.append(payload["systemInstruction"]["parts"][0]["text"])
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": "play_audio_program",
                                                "args": {"playlist_name": "通勤音樂", "play_mode": "repeat_all"},
                                            }
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            vtx = VertexGenerateContentClient(
                mode="cmsgw_relay",
                base_url="http://cmsgw.local:1080",
                client_id="baoserver",
                auth_mode="ed25519",
                ed25519_key_file=key_path,
                location="global",
                model="gemini-3-flash-preview",
                http_post=fake_post,
            )

            sample_playlists = [
                {
                    "playlist_id": "pl-commute",
                    "name": "通勤清單",
                    "alias": "通勤音樂",
                    "tracks": [
                        MediaTrack(video_id="abc12345678", title="Morning Ride", author="DJ"),
                        MediaTrack(video_id="def12345678", title="City Lights", author="DJ"),
                    ],
                }
            ]

            def playlist_provider(target=None, owner_user_id="", device_id=""):
                del owner_user_id, device_id
                if not target:
                    return sample_playlists
                for p in sample_playlists:
                    if target in (p["playlist_id"], p["name"], p["alias"]):
                        return p["tracks"]
                return []

            agent = LlmDirectAgent(
                api="vertex",
                vertex_client=vtx,
                weather_key_file="",
                ytlite_client=yt,
                media_queue=mq,
                ytlite_policy_fn=lambda _req: YtliteTurnPolicy(
                    enabled=True, access_allowed=True, announce_track_title=True, owner_user_id="u1"
                ),
                ytlite_playlist_provider_fn=playlist_provider,
                ytlite_play_mode_fn=lambda dev, mode: mode_updates.append((dev, mode)),
            )

            req1 = TurnRequest.new(text="播放通勤音樂", session_id="s1", device_id="bao-01")
            rep1 = agent.handle(req1)
            self.assertEqual(rep1.domain, "music")
            self.assertEqual(rep1.intent, "play_audio")
            self.assertEqual(len(captured_prompts), 1)
            self.assertIn("通勤音樂(通勤清單)", captured_prompts[0])
            self.assertEqual(mq.snapshot("bao-01")["playlist_id"], "pl-commute")
            self.assertEqual(mq.snapshot("bao-01")["play_mode"], "repeat_all")

            # Deterministic mode toggle without hitting Vertex
            for phrase, expected in (("單曲循環", "repeat_one"), ("隨機播放", "shuffle"), ("順序播放", "sequential"), ("全部循環", "repeat_all")):
                req_m = TurnRequest.new(text=phrase, session_id="s1", device_id="bao-01")
                rep_m = agent.handle(req_m)
                self.assertEqual(rep_m.intent, "set_play_mode")
                self.assertEqual(mq.snapshot("bao-01")["play_mode"], expected)

            self.assertEqual(len(captured_prompts), 1)  # Vertex was NOT called for deterministic toggles
            self.assertEqual(mode_updates[-1], ("bao-01", "repeat_all"))

    def test_silent_playback_populates_history_summary_and_logs_query(self):
        from baoserver.agent.llm_prompts import YTLITE_PROMPT_INSTRUCTION

        mq = MediaQueueManager(ttl_s=3600)
        yt = _DummyYtliteClient(tracks=[MediaTrack(video_id="rUcyQ1oeO70", title="成語任務 第二季 11 老馬識途", author="Ch")])
        logged: list[dict] = []
        policy = YtliteTurnPolicy(
            enabled=True,
            access_allowed=True,
            announce_track_title=False,
            owner_user_id="u-owner",
        )
        rep = execute_play_audio_program(
            {"query": "成語任務"},
            device_id="bao-01",
            policy=policy,
            ytlite_client=yt,
            media_queue=mq,
            log_fn=logged.append,
        )
        self.assertEqual(rep.speak_text, "")
        self.assertIn("成語任務", rep.history_summary)
        p_logs = [e for e in logged if e.get("kind") == "ytlite.voice.personalized"]
        self.assertEqual(len(p_logs), 1)
        self.assertEqual(p_logs[0].get("query"), "成語任務")
        self.assertIn("最新一輪", YTLITE_PROMPT_INSTRUCTION)


if __name__ == "__main__":
    unittest.main()
