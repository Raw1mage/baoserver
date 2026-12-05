"""Offline unit tests for Wave 2b (A3): PlaylistIngestor (PL/RD/M3U/channel) & next-track pre-warm."""
from __future__ import annotations

import threading
import unittest

from baoserver.edge.http1 import Request
from baoserver.providers.media.playlist_ingest import PlaylistIngestor, normalize_youtube_thumbnail
from baoserver.providers.media.range_proxy import ResolvedStreamUrl, StandaloneAudioStream, stream_ytlite_video
from baoserver.providers.media.ytdlp_client import StandaloneMediaClient


def _vid(idx: int) -> str:
    return f"vid{idx:08d}"[:11]


class PlaylistIngestAndPrewarmTest(unittest.TestCase):
    def test_pl_continuation_over_100_dedup_normalize_live_no140_and_blocklist(self):
        # 125 valid tracks across >100 continuation + 1 dup + 1 live + 1 no-140 + 1 blocked
        raw_entries = [
            {"videoId": _vid(0), "title": "Song 0", "author": "ChanA", "duration": 215.7, "thumbnail": "http://bad.thumb/x.jpg"},
            {"videoId": _vid(0), "title": "Song 0 Dup", "author": "ChanA", "duration": 215},
            {"videoId": "live1234567", "title": "Live Stream", "live_status": "is_live"},
            {"videoId": "no140vid123", "title": "Video Only", "formats": [{"format_id": "137", "ext": "mp4", "vcodec": "avc1", "acodec": "none"}]},
            {"videoId": "blocked1234", "title": "Blocked Track", "author": "BadActor", "duration": 90},
        ]
        for i in range(1, 125):
            raw_entries.append({"id": _vid(i), "title": f"Song {i}", "uploader": "ChanB", "lengthSeconds": 100 + i})

        ingestor = PlaylistIngestor(
            playlist_extractor_fn=lambda url, cap: {"title": "Big Playlist", "entries": raw_entries[:cap]},
            max_playlist_items=200,
        )
        res = ingestor.ingest(
            "https://www.youtube.com/playlist?list=PLabcdef123456",
            blocked_check=lambda tr: tr.author == "BadActor" or tr.video_id == "blocked1234",
        )
        self.assertEqual(res.source_kind, "playlist")
        self.assertEqual(res.title, "Big Playlist")
        self.assertEqual(len(res.tracks), 125)
        self.assertEqual(res.skipped_duplicates, 1)
        self.assertEqual(res.skipped_live, 1)
        self.assertEqual(res.skipped_invalid, 1)
        self.assertEqual(res.skipped_blocked, 1)
        self.assertFalse(res.truncated)
        self.assertEqual(res.tracks[0].length_seconds, 215)
        self.assertEqual(res.tracks[0].thumbnail, normalize_youtube_thumbnail(_vid(0)))
        self.assertTrue(res.tracks[0].thumbnail.startswith("https://i.ytimg.com/vi/"))

    def test_rd_mix_cap_m3u_batch_and_channel_playlists(self):
        mix_entries = [{"videoId": _vid(i), "title": f"Mix {i}", "duration": 60} for i in range(80)]
        ingestor = PlaylistIngestor(
            playlist_extractor_fn=lambda url, cap: {"title": "My Mix", "entries": mix_entries},
            channel_playlists_fn=lambda url, cap: [
                {"id": "PLchanOne111", "title": "Chan PL 1", "playlist_count": 12},
                {"url": "https://www.youtube.com/playlist?list=PLchanTwo222", "title": "Chan PL 2", "item_count": 7},
            ],
            max_mix_items=50,
        )
        mix_res = ingestor.ingest("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ")
        self.assertEqual(mix_res.source_kind, "mix")
        self.assertEqual(len(mix_res.tracks), 50)
        self.assertTrue(mix_res.truncated)

        m3u_text = "\n".join([
            "#EXTM3U",
            "#EXTINF:180,First Song",
            "https://youtu.be/dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=9bZkp7q19f0&t=12",
            "3JZ_D3ELwOQ",
            "https://youtu.be/dQw4w9WgXcQ",  # dup skipped
        ])
        m3u_res = ingestor.ingest(m3u_text)
        self.assertEqual(m3u_res.source_kind, "m3u")
        self.assertEqual([t.video_id for t in m3u_res.tracks], ["dQw4w9WgXcQ", "9bZkp7q19f0", "3JZ_D3ELwOQ"])
        self.assertEqual(m3u_res.tracks[0].title, "First Song")
        self.assertEqual(m3u_res.skipped_duplicates, 1)

        ch_res = ingestor.ingest("https://www.youtube.com/@BaoChannel/playlists")
        self.assertEqual(ch_res.source_kind, "channel_playlists")
        self.assertEqual(len(ch_res.channel_playlists), 2)
        self.assertEqual(ch_res.channel_playlists[0]["playlist_id"], "PLchanOne111")
        self.assertEqual(ch_res.channel_playlists[1]["playlist_id"], "PLchanTwo222")

    def test_next_track_prewarm_in_client_and_range_proxy_hook(self):
        resolved: list[str] = []
        done_ev = threading.Event()

        def _fake_resolve(vid: str) -> ResolvedStreamUrl:
            resolved.append(vid)
            done_ev.set()
            return ResolvedStreamUrl(video_id=vid, url="https://cdn.example/a.m4a", content_length=1024, expires_at_epoch=9999999999.0)

        client = StandaloneMediaClient(enabled=True, resolve_backend_fn=_fake_resolve)
        self.assertTrue(client.prewarm_track_url("9bZkp7q19f0", async_bg=True))
        self.assertTrue(done_ev.wait(timeout=2.0))
        self.assertEqual(resolved, ["9bZkp7q19f0"])
        # Already warm in cache -> returns True without spawning another resolve
        self.assertTrue(client.prewarm_track_url("9bZkp7q19f0", async_bg=False))
        self.assertEqual(resolved, ["9bZkp7q19f0"])

        prewarmed_from_stream: list[str] = []

        class _StubMedia:
            def is_enabled(self) -> bool:
                return True

            def open_audio_stream(self, vid: str, *, method: str = "GET", range_header: str | None = None):
                del vid, method, range_header
                return StandaloneAudioStream(
                    status=206, content_type="audio/mp4", content_length=10, content_range="bytes 0-9/100",
                    accept_ranges="bytes", method="GET", chunk_iter_fn=lambda _: iter([b"0123456789"]),
                )

            def prewarm_track_url(self, vid: str) -> bool:
                prewarmed_from_stream.append(vid)
                return True

        req = Request("media", "127.0.0.1", "GET", "/ainirobot/yt/tok.m4a", {}, {}, b"", "", {"Range": "bytes=0-9"})
        resp = stream_ytlite_video(req, "dQw4w9WgXcQ", ytlite_client=_StubMedia(), next_video_id="3JZ_D3ELwOQ")
        self.assertEqual(resp.status, 206)
        self.assertEqual(prewarmed_from_stream, ["3JZ_D3ELwOQ"])


if __name__ == "__main__":
    unittest.main()
