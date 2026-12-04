"""Offline unit tests for A3 standalone pure-Python RangeAudioProxy, RssChannelClient, and MediaRouterClient."""
from __future__ import annotations

import threading
import time
import unittest

from baoserver.providers.media.range_proxy import (
    READ_CHUNK,
    RangeAudioProxy,
    RangeUnsatisfiableError,
    ResolvedStreamUrl,
    ResolvedUrlCache,
    UPSTREAM_CHUNK,
    UpstreamSegmentResponse,
    parse_range,
)
from baoserver.providers.media.rss_channels import ResolvedChannel, RssChannelClient, parse_atom_feed
from baoserver.providers.media.standalone import MediaRouterClient, StandaloneMediaClient
from baoserver.providers.media.ytlite import MediaTrack, YtliteError


class _FakeSegmentHandle:
    """Thread-safe fake upstream CDN responding per byte range, simulating 403 or short reads."""

    def __init__(self, payload: bytes, *, status_fn=None, truncate_after: int | None = None):
        self.payload = payload
        self.status_fn = status_fn
        self.truncate_after = truncate_after
        self.calls: list[tuple[str, str, int | None, int | None]] = []

    def open_segment(self, url, byte_start, byte_end, http_headers, method, timeout_s):
        del http_headers, timeout_s
        self.calls.append((method, url, byte_start, byte_end))
        if self.status_fn is not None:
            override = self.status_fn(url, method, byte_start, byte_end)
            if override is not None:
                return UpstreamSegmentResponse(
                    status=override,
                    headers={},
                    read_fn=lambda _n=READ_CHUNK: b"",
                    close_fn=lambda: None,
                )
        total = len(self.payload)
        if method.upper() == "HEAD":
            return UpstreamSegmentResponse(
                status=200,
                headers={"content-length": str(total), "content-type": "audio/mp4"},
                read_fn=lambda _n=READ_CHUNK: b"",
                close_fn=lambda: None,
            )
        s = 0 if byte_start is None else byte_start
        e = total - 1 if byte_end is None else min(total - 1, byte_end)
        chunk_data = self.payload[s : e + 1]
        if self.truncate_after is not None:
            chunk_data = chunk_data[: self.truncate_after]
        pos = [0]

        def _read(n=READ_CHUNK):
            cur = pos[0]
            if cur >= len(chunk_data):
                return b""
            nxt = min(len(chunk_data), cur + n)
            pos[0] = nxt
            return chunk_data[cur:nxt]

        return UpstreamSegmentResponse(
            status=206,
            headers={
                "content-range": f"bytes {s}-{e}/{total}",
                "content-length": str(e - s + 1),
                "content-type": "audio/mp4",
            },
            read_fn=_read,
            close_fn=lambda: None,
        )


class StandaloneMediaCoreTest(unittest.TestCase):
    def test_tv6_rfc9110_parse_range(self):
        self.assertIsNone(parse_range(None, 10_000_000))
        self.assertEqual(parse_range("bytes=0-", 10_000_000), (0, 9_999_999))
        self.assertEqual(parse_range("bytes=1024-2047", 10_000_000), (1024, 2047))
        self.assertEqual(parse_range("bytes=-512", 10_000_000), (9_999_488, 9_999_999))
        with self.assertRaises(RangeUnsatisfiableError):
            parse_range("bytes=10000000-", 10_000_000)

    def test_tv7_parallel_rockffplayer_coalescing_and_expire_ttl_cap(self):
        total = 512 * 1024
        payload = bytes((i % 251 for i in range(total)))
        fake = _FakeSegmentHandle(payload)
        wall_now = [1_000_000.0]
        resolve_calls = [0]

        def slow_resolve(vid: str) -> ResolvedStreamUrl:
            resolve_calls[0] += 1
            time.sleep(0.05)
            return ResolvedStreamUrl(
                video_id=vid,
                url=f"https://cdn.example/audio?expire={int(wall_now[0] + 720)}",
                content_length=total,
            )

        cache = ResolvedUrlCache(ttl_s=600, wall_clock=lambda: wall_now[0])
        proxy = RangeAudioProxy(slow_resolve, open_segment_fn=fake.open_segment, cache=cache)

        results = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait(timeout=2.0)
            st = proxy.open_audio_stream("dQw4w9WgXcQ", method="GET", range_header="bytes=0-")
            data = b"".join(st.iter_chunks())
            results.append((st.status, st.content_range, data))

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(resolve_calls[0], 1)
        self.assertEqual(len(results), 2)
        for status, cr, body in results:
            self.assertEqual(status, 206)
            self.assertEqual(cr, f"bytes 0-{total - 1}/{total}")
            self.assertEqual(body, payload)

        # Verify TTL capped at expire - 300s (= 420s when delta=720s < 600s)
        info, hit, rem_ttl = cache.get_or_resolve("dQw4w9WgXcQ", slow_resolve)
        self.assertTrue(hit)
        self.assertLessEqual(rem_ttl, 420.5)
        self.assertGreater(rem_ttl, 418.0)
        self.assertEqual(info.content_length, total)
        self.assertGreaterEqual(cache.stats()["coalesced_waiters"], 1)

    def test_multi_8mib_segment_loop_and_416_response(self):
        total = UPSTREAM_CHUNK + 12345  # > 8 MiB forces 2 upstream segments cleanly
        payload = (b"ABCDEFGH" * ((total // 8) + 1))[:total]
        fake = _FakeSegmentHandle(payload)
        proxy = RangeAudioProxy(
            lambda vid: ResolvedStreamUrl(video_id=vid, url="https://cdn.example/big", content_length=total),
            open_segment_fn=fake.open_segment,
        )
        stream = proxy.open_audio_stream("bigVideo0001", method="GET")
        self.assertEqual(stream.status, 200)
        received = b"".join(stream.iter_chunks())
        self.assertEqual(len(received), total)
        self.assertEqual(received, payload)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0][2:], (0, UPSTREAM_CHUNK - 1))
        self.assertEqual(fake.calls[1][2:], (UPSTREAM_CHUNK, total - 1))

        # Unsatisfiable Range returns 416 with bytes */total
        bad_stream = proxy.open_audio_stream("bigVideo0001", method="GET", range_header=f"bytes={total + 10}-")
        self.assertEqual(bad_stream.status, 416)
        self.assertEqual(bad_stream.content_range, f"bytes */{total}")
        bad_stream.close()

    def test_tv8_403_cache_invalidation_single_retry_and_short_read_abort(self):
        payload = b"0123456789" * 500
        resolves = [0]

        def resolve_fn(vid: str) -> ResolvedStreamUrl:
            resolves[0] += 1
            return ResolvedStreamUrl(
                video_id=vid,
                url=f"https://cdn.example/v{resolves[0]}",
                content_length=len(payload),
            )

        fake = _FakeSegmentHandle(
            payload,
            status_fn=lambda url, _m, _s, _e: 403 if url.endswith("/v1") else None,
        )
        proxy = RangeAudioProxy(resolve_fn, open_segment_fn=fake.open_segment)
        st = proxy.open_audio_stream("vid403retry", method="GET", range_header="bytes=0-")
        self.assertEqual(st.status, 206)
        self.assertEqual(b"".join(st.iter_chunks()), payload)
        self.assertEqual(resolves[0], 2)
        self.assertEqual(proxy.stats()["stream_retries"], 1)

        # Persistent 403 fails before headers flush cleanly with 502 YtliteError
        always_403 = _FakeSegmentHandle(payload, status_fn=lambda *_args: 403)
        bad_proxy = RangeAudioProxy(resolve_fn, open_segment_fn=always_403.open_segment)
        with self.assertRaises(YtliteError) as ctx:
            bad_proxy.open_audio_stream("vidAlways403", method="GET")
        self.assertEqual(ctx.exception.http_status, 502)

        # Short-read abort mid-stream raises upstream_short_read cleanly instead of pretending EOF success
        short_fake = _FakeSegmentHandle(payload, truncate_after=100)
        short_proxy = RangeAudioProxy(resolve_fn, open_segment_fn=short_fake.open_segment)
        short_stream = short_proxy.open_audio_stream("vidShortRead", method="GET")
        with self.assertRaises(YtliteError) as sctx:
            b"".join(short_stream.iter_chunks())
        self.assertEqual(sctx.exception.code, "upstream_short_read")
        self.assertEqual(short_proxy.stats()["short_read_aborts"], 1)

    def test_atom_rss_parsing_ttl_cache_and_xxe_rejection(self):
        xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><feed/>'
        with self.assertRaises(YtliteError) as ctx:
            parse_atom_feed(xxe_xml)
        self.assertEqual(ctx.exception.code, "rss_unsafe_xml")

        valid_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            b"<title>My Channel</title>"
            b"<entry><yt:videoId>vidRss00001</yt:videoId><title>Latest News</title>"
            b"<author><name>My Channel</name></author><yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId></entry>"
            b"</feed>"
        )
        fetch_cnt = [0]
        now = [100.0]

        def http_get(url: str, _timeout: float) -> bytes:
            fetch_cnt[0] += 1
            self.assertIn("channel_id=UC_x5XG1OV2P6uZZ5FSM9Ttw", url)
            return valid_xml

        rss = RssChannelClient(cache_ttl_s=300, http_get_fn=http_get, clock=lambda: now[0])
        t1 = rss.fetch_channel_videos("UC_x5XG1OV2P6uZZ5FSM9Ttw")
        t2 = rss.fetch_channel_videos("UC_x5XG1OV2P6uZZ5FSM9Ttw")
        self.assertEqual(fetch_cnt[0], 1)
        self.assertEqual(len(t1), 1)
        self.assertEqual(t2[0].title, "Latest News")
        now[0] += 301.0
        rss.fetch_channel_videos("UC_x5XG1OV2P6uZZ5FSM9Ttw")
        self.assertEqual(fetch_cnt[0], 2)

    def test_engine_mode_routing_standalone_vs_hybrid_vs_external(self):
        st_failing = StandaloneMediaClient(
            enabled=True,
            search_backend_fn=lambda *_args: (_ for _ in ()).throw(YtliteError("search_failed", "boom", http_status=502)),
        )

        class _FakeExternal:
            token_file = ""
            _token_resolver = lambda self: "secret-tok"

            def __init__(self):
                self.calls = 0

            def search(self, q, **_kwargs):
                self.calls += 1
                return [MediaTrack(video_id="extTrack001", title=f"Ext:{q}")]

            def open_audio_stream(self, *_args, **_kwargs):
                raise YtliteError("not_impl", "unused")

            def probe_stream_head(self, *_args):
                return {"ok": True}

            def configure_runtime(self, **_kwargs):
                pass

        ext = _FakeExternal()
        router = MediaRouterClient(engine_mode="standalone", standalone=st_failing, external=ext, enabled=True)
        with self.assertRaises(YtliteError):
            router.search("test")
        self.assertEqual(ext.calls, 0)

        router.configure_runtime(engine_mode="hybrid")
        tracks = router.search("test")
        self.assertEqual(ext.calls, 1)
        self.assertEqual(tracks[0].video_id, "extTrack001")

        router.configure_runtime(engine_mode="external_ytlite")
        tracks2 = router.search("other")
        self.assertEqual(ext.calls, 2)
        self.assertEqual(tracks2[0].title, "Ext:other")

    def test_rss_channel_search_dedup_ranking_ttl_cache_and_validation(self):
        search_calls = []
        now = [200.0]

        def fake_search(q: str, fetch_limit: int, timeout_s: float):
            search_calls.append((q, fetch_limit, timeout_s))
            return [
                {
                    "_type": "url",
                    "ie_key": "YoutubeTab",
                    "id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "title": "理財達人秀 EBCmoneyshow",
                    "channel": "理財達人秀 EBCmoneyshow",
                    "uploader_id": "@EBCmoneyshow",
                    "channel_follower_count": 987000,
                    "description": "理財分析與盤後重點",
                    "thumbnails": [{"url": "//yt3.googleusercontent.com/ytc/avatar_eb=s176"}],
                },
                {
                    "_type": "url",
                    "ie_key": "Youtube",
                    "id": "vid11111111",
                    "title": "台股今日亮點",
                    "channel": "理財達人秀 EBCmoneyshow",
                    "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "uploader_id": "@EBCmoneyshow",
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/vid11111111/hqdefault.jpg"}],
                },
                {
                    "_type": "url",
                    "ie_key": "Youtube",
                    "id": "vid22222222",
                    "title": "歷史動畫 EP1",
                    "channel": "Taiwan Bar",
                    "channel_id": "UC_x5XG1OV2P6uZZ5FSM9Ttw",
                    "uploader_id": "@TaiwanBar",
                    "thumbnails": [{"url": "http://insecure.example/evil.jpg"}],
                },
                {
                    "_type": "url",
                    "ie_key": "YoutubeTab",
                    "id": "PLnotAchannelId",
                    "title": "Skip Me",
                },
            ]

        rss = RssChannelClient(search_channels_fn=fake_search, search_cache_ttl_s=180, clock=lambda: now[0])
        st = StandaloneMediaClient(enabled=True, rss_client=rss)
        mr = MediaRouterClient(engine_mode="standalone", standalone=st, enabled=True)

        hits = mr.search_channels("理財達人秀", limit=5)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].channel_id, "UCQvsuaih5lE0n_Ne54nNezg")
        self.assertEqual(hits[0].channel_handle, "@EBCmoneyshow")
        self.assertEqual(hits[0].subscriber_count, 987000)
        self.assertEqual(hits[0].sample_video_title, "台股今日亮點")
        self.assertEqual(hits[0].thumbnail, "https://yt3.googleusercontent.com/ytc/avatar_eb=s176")
        self.assertEqual(hits[1].channel_id, "UC_x5XG1OV2P6uZZ5FSM9Ttw")
        self.assertEqual(hits[1].thumbnail, "")
        self.assertEqual(len(search_calls), 1)
        self.assertGreaterEqual(search_calls[0][1], 12)

        # Cached inside 180s TTL window
        hits_cached = mr.search_channels("理財達人秀", limit=5)
        self.assertEqual(hits_cached, hits)
        self.assertEqual(len(search_calls), 1)

        # Cache expires cleanly after TTL
        now[0] += 181.0
        mr.search_channels("理財達人秀", limit=5)
        self.assertEqual(len(search_calls), 2)

        # Input validation
        for bad_q in ("", "   ", "hello\nworld", "x" * 101):
            with self.assertRaises(YtliteError) as ctx:
                mr.search_channels(bad_q)
            self.assertEqual(ctx.exception.code, "invalid_query")
            self.assertEqual(ctx.exception.http_status, 400)


if __name__ == "__main__":
    unittest.main()
