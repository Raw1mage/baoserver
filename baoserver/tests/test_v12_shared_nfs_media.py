"""Tests for Shared NFS Media Library: TV-1..TV-8 (file_range, shared_store, ingest, GC, routes)."""

from __future__ import annotations

import ast
import email.parser
import http.client
import io
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import unittest
from dataclasses import dataclass, field
from typing import Any
from unittest import mock

from baoserver.core.config import ConfigError, load_config
from baoserver.edge import http1
from baoserver.portal.db import PortalDatabase, run_migrations
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.file_range import serve_file_range
from baoserver.providers.media.media_gc import MediaGarbageCollector
from baoserver.providers.media.media_ingest import MediaIngestWorker, _default_ffmpeg_remux
from baoserver.providers.media.range_proxy import serve_static_media_file, stream_ytlite_video
from baoserver.providers.media.shared_store import SharedMediaStore, SharedStoreError, validate_meta_v1


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-v12-shared-media", f"{name}-{os.getpid()}")
    if os.path.exists(root):
        shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


@dataclass
class _FakeReq:
    method: str = "GET"
    path: str = "/"
    headers: dict[str, str] = field(default_factory=dict)
    note: dict[str, Any] = field(default_factory=dict)


class _StubYtliteClient:
    def __init__(self, *, enabled: bool = True, body: bytes = b"tier2-live-m4a") -> None:
        self._enabled = enabled
        self._body = body
        self.calls: list[str] = []

    def is_enabled(self) -> bool:
        return self._enabled

    def open_audio_stream(self, video_id: str, *, method: str = "GET", range_header: str | None = None) -> Any:
        self.calls.append(f"{method}:{video_id}:{range_header or ''}")

        class _LiveStream:
            def __init__(self, data: bytes, m: str) -> None:
                self.status = 200
                self.content_type = "audio/mp4"
                self.content_length = len(data)
                self._data = data
                self._m = m
                self._resp = io.BytesIO(data)

            def response_headers(self) -> dict[str, str]:
                return {"Accept-Ranges": "bytes"}

            def iter_chunks(self) -> Any:
                if self._m != "HEAD":
                    yield self._data

            def close(self) -> None:
                self._resp.close()

        return _LiveStream(self._body, method)


class V12SharedNfsMediaTests(unittest.TestCase):
    def test_tv1_chunked_file_range_head_200_206_416(self) -> None:
        td = _scratch_dir("tv1")
        try:
            payload = bytes((i % 251) for i in range(262_144))
            fp = os.path.join(td, "sample.m4a")
            with open(fp, "wb") as f:
                f.write(payload)

            # HEAD / -> 200 with Content-Length and empty body
            r_head = serve_file_range(_FakeReq(method="HEAD", path="/sample.m4a"), fp)
            self.assertEqual(r_head.status, 200)
            self.assertEqual(r_head.content_length, 262_144)
            self.assertIsNone(r_head.stream)
            self.assertEqual(r_head.body, b"")

            # Full GET -> chunks capped at 65536
            r_full = serve_file_range(_FakeReq(method="GET", path="/sample.m4a"), fp)
            self.assertEqual(r_full.status, 200)
            chunks_full = list(r_full.stream)
            self.assertTrue(all(len(c) <= 65536 for c in chunks_full))
            self.assertEqual(b"".join(chunks_full), payload)

            # Partial bytes=0-65535 -> 206
            r_p1 = serve_file_range(_FakeReq(headers={"Range": "bytes=0-65535"}), fp)
            self.assertEqual(r_p1.status, 206)
            self.assertEqual(r_p1.headers.get("Content-Range"), "bytes 0-65535/262144")
            self.assertEqual(b"".join(r_p1.stream), payload[:65536])

            # Open-ended suffix range bytes=65536- -> 206
            r_p2 = serve_file_range(_FakeReq(headers={"Range": "bytes=65536-"}), fp)
            self.assertEqual(r_p2.status, 206)
            self.assertEqual(r_p2.headers.get("Content-Range"), "bytes 65536-262143/262144")
            self.assertEqual(b"".join(r_p2.stream), payload[65536:])

            # Unsatisfiable -> 416
            r_416 = serve_file_range(_FakeReq(headers={"Range": "bytes=999999-1000000"}), fp)
            self.assertEqual(r_416.status, 416)
            self.assertEqual(r_416.headers.get("Content-Range"), "bytes */262144")

            # serve_static_media_file delegates via file_range cleanly
            r_static = serve_static_media_file(_FakeReq(path="/ainirobot/sample.m4a", headers={"Range": "bytes=0-15"}), td)
            self.assertEqual(r_static.status, 206)
            self.assertEqual(b"".join(r_static.stream), payload[:16])
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv2_atomic_commit_permissions_zero_pii_and_partial_guard(self) -> None:
        td = _scratch_dir("tv2")
        try:
            store = SharedMediaStore(td)
            self.assertTrue(store.probe_mount(reason="test"))

            # Reject path traversal / malformed IDs
            for bad_id in ("", "../etc/passwd", "short", "bad id!!", "a" * 40):
                with self.assertRaises(SharedStoreError) as ctx:
                    store.get_ready_paths(bad_id)
                self.assertEqual(ctx.exception.code, "SHARED_MEDIA_INVALID_ID")

            # Partial dir containing only audio.m4a (no meta.json) MUST NOT be treated as ready
            tdir = store.ensure_v1_tree("dQw4w9WgXcQ")
            with open(os.path.join(tdir, "audio.m4a"), "wb") as f:
                f.write(b"partial-audio")
            self.assertFalse(store.is_ready("dQw4w9WgXcQ"))
            self.assertIsNone(store.get_ready_paths("dQw4w9WgXcQ"))

            # Full atomic commit -> 0644 files, 0755 dirs, schema-valid MetaJsonV1 without PII
            meta = store.commit_track(
                "dQw4w9WgXcQ",
                audio_bytes_data=b"fake-m4a-faststart-data",
                cover_bytes_data=b"fake-jpeg",
                title="Track",
                channel_title="Artist",
                duration_sec=213,
                codec="m4a_copy",
                source_itag=140,
            )
            self.assertTrue(store.is_ready("dQw4w9WgXcQ"))
            meta_file = os.path.join(td, "v1", "dQ", "dQw4w9WgXcQ", "meta.json")
            audio_file = os.path.join(td, "v1", "dQ", "dQw4w9WgXcQ", "audio.m4a")
            self.assertTrue(os.path.isfile(meta_file))
            self.assertEqual(stat.S_IMODE(os.stat(meta_file).st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(audio_file).st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(meta_file)).st_mode), 0o755)

            with open(meta_file, encoding="utf-8") as f:
                raw_meta = json.load(f)
            self.assertIsNotNone(validate_meta_v1(raw_meta, "dQw4w9WgXcQ"))
            for pii_key in ("user_id", "email", "devid", "owner_user_id"):
                self.assertNotIn(pii_key, raw_meta)
            self.assertEqual(meta["audio_bytes"], len(b"fake-m4a-faststart-data"))
            self.assertTrue(meta["has_cover"])
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv3_tier1_hit_bypasses_upstream_ytlite_client(self) -> None:
        td = _scratch_dir("tv3")
        try:
            store = SharedMediaStore(td)
            audio = b"0123456789ABCDEF" * 128  # 2048 bytes
            store.commit_track("dQw4w9WgXcQ", audio_bytes_data=audio, title="Cached", duration_sec=10)
            client = _StubYtliteClient(enabled=False)  # Disabled live client MUST still serve Tier-1
            req = _FakeReq(method="GET", headers={"Range": "bytes=0-1023"})
            resp = stream_ytlite_video(req, "dQw4w9WgXcQ", ytlite_client=client, shared_store=store)
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.ctype, "audio/mp4")
            self.assertEqual(req.note.get("tier"), "tier1_nfs")
            self.assertEqual(b"".join(resp.stream), audio[:1024])
            self.assertEqual(client.calls, [])
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv4_unmounted_or_oserror_graceful_tier2_fallback(self) -> None:
        unmounted = "/nonexistent/unmounted-nfs-baoserver-test"
        store = SharedMediaStore(unmounted)
        self.assertTrue(store.is_configured())
        self.assertFalse(store.probe_mount(reason="test_unmounted"))
        self.assertIsNone(store.get_ready_paths("dQw4w9WgXcQ"))

        client = _StubYtliteClient(enabled=True, body=b"live-fallback-bytes")
        req = _FakeReq(method="GET")
        resp = stream_ytlite_video(req, "dQw4w9WgXcQ", ytlite_client=client, shared_store=store)
        self.assertEqual(resp.status, 200)
        self.assertEqual(req.note.get("tier"), "tier2_live")
        self.assertEqual(b"".join(resp.stream), b"live-fallback-bytes")
        self.assertEqual(len(client.calls), 1)

    def test_tv5_ingest_deduplication_and_faststart_flags(self) -> None:
        td = _scratch_dir("tv5")
        try:
            store = SharedMediaStore(td)
            gate = threading.Event()
            started = threading.Event()
            invocations: list[str] = []

            def _fake_download(vid: str, work_dir: str) -> dict[str, Any]:
                started.set()
                gate.wait(timeout=3.0)
                src = os.path.join(work_dir, "raw.m4a")
                with open(src, "wb") as f:
                    f.write(b"raw-audio")
                return {"audio_path": src, "cover_bytes": b"jpg", "title": "Song", "duration_sec": 42}

            def _fake_tx(src_path: str, dst_path: str, _ffmpeg_bin: str) -> dict[str, Any]:
                invocations.append(src_path)
                with open(dst_path, "wb") as f:
                    f.write(b"faststart-m4a-bytes")
                return {"codec": "aac"}

            worker = MediaIngestWorker(store, concurrency=2, download_fn=_fake_download, transcode_fn=_fake_tx)
            try:
                r1 = worker.enqueue("dQw4w9WgXcQ", trigger="playlist")
                started.wait(timeout=2.0)
                r2 = worker.enqueue("dQw4w9WgXcQ", trigger="playlist")
                r3 = worker.enqueue("dQw4w9WgXcQ", trigger="pin")
                self.assertEqual(r1["status"], "queued")
                self.assertEqual(r2["status"], "already_inflight")
                self.assertEqual(r3["status"], "already_inflight")
                fut = worker.get_future("dQw4w9WgXcQ")
                self.assertIsNotNone(fut)
                gate.set()
                assert fut is not None
                out = fut.result(timeout=5.0)
                self.assertEqual(out["status"], "ready")
                self.assertEqual(len(invocations), 1)
                self.assertTrue(store.is_ready("dQw4w9WgXcQ"))
            finally:
                gate.set()
                worker.shutdown(wait=True)

            # Verify default ffmpeg remux passes -movflags +faststart
            src_dummy = os.path.join(td, "in.webm")
            dst_dummy = os.path.join(td, "out.m4a")
            with open(src_dummy, "wb") as f:
                f.write(b"in")
            cmds: list[list[str]] = []

            def _mock_run(cmd: list[str], **_kwargs: Any) -> Any:
                cmds.append(list(cmd))
                with open(dst_dummy, "wb") as out:
                    out.write(b"remuxed")
                return mock.Mock(returncode=0, stderr="")

            with mock.patch("baoserver.providers.media.media_ingest.subprocess.run", side_effect=_mock_run):
                tx_res = _default_ffmpeg_remux(src_dummy, dst_dummy, "ffmpeg")
            self.assertEqual(tx_res["codec"], "m4a_copy")
            self.assertIn("-movflags", cmds[0])
            self.assertIn("+faststart", cmds[0])
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv1_config_loader_and_tv6_tv7_routes_gc_pin_protection(self) -> None:
        td = _scratch_dir("tv6-tv7")
        try:
            shared_dir = os.path.join(td, "shared-nfs")
            os.makedirs(shared_dir, mode=0o755, exist_ok=True)
            toml_path = os.path.join(td, "bao.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    f'[media]\nhost = "127.0.0.1"\ndir = "{td}/local-media"\n'
                    f'shared_dir = "{shared_dir}"\ncache_max_unpinned_gb = 12.5\n'
                    f'cache_ingest_concurrency = 3\ncache_on_play = true\nffmpeg_bin = "/usr/bin/ffmpeg"\n'
                    f'[portal]\ndb_path = "{td}/portal.db"\nallow_insecure_http_dev = true\n'
                    f'[ytlite]\nenabled = false\n'
                )
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.media.shared_dir, shared_dir)
            self.assertAlmostEqual(cfg.media.cache_max_unpinned_gb, 12.5)
            self.assertEqual(cfg.media.cache_ingest_concurrency, 3)
            self.assertTrue(cfg.media.cache_on_play)
            self.assertEqual(cfg.media.ffmpeg_bin, "/usr/bin/ffmpeg")

            # Invalid concurrency range raises ConfigError
            bad_toml = os.path.join(td, "bad.toml")
            with open(bad_toml, "w", encoding="utf-8") as f:
                f.write(f'[media]\ncache_ingest_concurrency = 99\n[portal]\ndb_path = "{td}/bad.db"\n')
            with self.assertRaises(ConfigError):
                load_config(bad_toml, require_config=True)

            # Build PortalRuntime + fake ingest worker
            db_pre = PortalDatabase(cfg.portal.db_path)
            run_migrations(db_pre)
            db_pre.close()
            store = SharedMediaStore(shared_dir)
            enq_calls: list[tuple[str, str]] = []

            class _RecWorker:
                def enqueue(self, video_id: str, **kwargs: Any) -> dict[str, Any]:
                    enq_calls.append((video_id, str(kwargs.get("trigger") or "")))
                    return {"ok": True, "video_id": video_id, "status": "ready" if store.is_ready(video_id) else "queued"}

                def inflight_count(self) -> int:
                    return 0

                def shutdown(self, wait: bool = False) -> None:
                    pass

            runtime = PortalRuntime(cfg, shared_media_store=store, media_ingest=_RecWorker())  # type: ignore[arg-type]
            try:
                owner = runtime.auth.create_user("owner1", "Password123!", role="owner")
                tok, sctx = runtime.sessions.create_session(owner.user_id)
                dev_id = "000000000000001"
                runtime.registry.bind_device(dev_id, user_id=owner.user_id)

                # Seed store before playlist/alarm creation
                store.commit_track("plVid000001", audio_bytes_data=b"A" * 600, title="PL1")
                store.commit_track("alVid000002", audio_bytes_data=b"B" * 600, title="AL2")
                store.commit_track("oldUnpin001", audio_bytes_data=b"C" * 700, title="OLD")
                store.commit_track("newUnpin002", audio_bytes_data=b"D" * 700, title="NEW")
                # Force deterministic LRU mtime order
                old_mp = store.meta_path("oldUnpin001")
                new_mp = store.meta_path("newUnpin002")
                os.utime(old_mp, (time.time() - 500, time.time() - 500))
                os.utime(new_mp, (time.time() - 50, time.time() - 50))
                # Stale .tmp.* (> 3600s old) inside newUnpin002
                stale_tmp = os.path.join(store.track_dir("newUnpin002"), ".tmp.host.1.deadbeef")
                with open(stale_tmp, "wb") as tf:
                    tf.write(b"stale")
                os.utime(stale_tmp, (time.time() - 4000, time.time() - 4000))

                pl = runtime.playlists.create_playlist(owner.user_id, name="P1")
                router = PortalRouter(runtime)
                hdrs = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": sctx.csrf_token, "Content-Type": "application/json"}

                # Adding item triggers enqueue & sets cached_offline=True
                r_add = router.handle(
                    "POST", f"/api/portal/playlists/{pl['playlist_id']}/items", hdrs,
                    json.dumps({"items": [{"video_id": "plVid000001", "title": "PL1"}]}).encode("utf-8"),
                )
                self.assertEqual(r_add.status, 201)
                add_json = json.loads(r_add.body)
                self.assertTrue(add_json["items"][0]["cached_offline"])
                self.assertIn(("plVid000001", "playlist"), enq_calls)

                # Creating YouTube alarm triggers enqueue & sets cached_offline=True
                r_al = router.handle(
                    "POST", f"/api/portal/devices/{dev_id}/alarms", hdrs,
                    json.dumps({"time_hhmm": "07:00", "ringtone_type": "youtube", "ringtone_source": "alVid000002"}).encode("utf-8"),
                )
                self.assertEqual(r_al.status, 201)
                al_json = json.loads(r_al.body)
                self.assertTrue(al_json["alarm"]["cached_offline"])
                self.assertIn(("alVid000002", "alarm"), enq_calls)

                # TV-6: GC protects playlist + alarm IDs, evicts oldUnpin001 & stale tmp, keeps newUnpin002
                gc = MediaGarbageCollector(store, max_unpinned_bytes=1024, pinned_ids_fn=runtime.collect_pinned_video_ids)
                sw = gc.sweep_once()
                self.assertTrue(sw["mounted"])
                self.assertEqual(sw["evicted_count"], 1)
                self.assertGreaterEqual(sw["stale_tmp_removed"], 1)
                self.assertTrue(store.is_ready("plVid000001"))
                self.assertTrue(store.is_ready("alVid000002"))
                self.assertTrue(store.is_ready("newUnpin002"))
                self.assertFalse(store.is_ready("oldUnpin001"))
                self.assertFalse(os.path.exists(stale_tmp))

                # TV-7: GET /api/portal/media/cache/status & POST /api/portal/media/cache/pin
                r_stat = router.handle("GET", "/api/portal/media/cache/status", hdrs, b"")
                self.assertEqual(r_stat.status, 200)
                st_json = json.loads(r_stat.body)
                self.assertTrue(st_json["configured"] and st_json["mounted"])
                self.assertEqual(st_json["ready_count"], 3)
                self.assertEqual(st_json["pinned_count"], 2)

                r_pin = router.handle(
                    "POST", "/api/portal/media/cache/pin", hdrs,
                    json.dumps({"video_id": "pinNewVid99", "title": "Pin Me"}).encode("utf-8"),
                )
                self.assertEqual(r_pin.status, 200)
                self.assertEqual(json.loads(r_pin.body)["status"], "queued")
                self.assertIn(("pinNewVid99", "pin"), enq_calls)

                r_bad = router.handle(
                    "POST", "/api/portal/media/cache/pin", hdrs,
                    json.dumps({"video_id": "../bad"}).encode("utf-8"),
                )
                self.assertEqual(r_bad.status, 400)

                # Tier-1 browser preview works even with ytlite disabled
                r_prev = router.handle("GET", "/api/portal/media/preview/plVid000001", hdrs, b"")
                self.assertEqual(r_prev.status, 206)
                self.assertEqual(r_prev.body, b"A" * 600)
            finally:
                runtime.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv8_static_js_xss_loc_and_layer_dag_gate(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        static_dir = os.path.join(root, "baoserver", "portal", "static")
        sink_rx = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write")
        for fn in os.listdir(static_dir):
            if fn.endswith(".js"):
                with open(os.path.join(static_dir, fn), encoding="utf-8") as f:
                    self.assertIsNone(sink_rx.search(f.read()), f"forbidden DOM sink in {fn}")

        loc_caps = {
            "baoserver/providers/media/file_range.py": 220,
            "baoserver/providers/media/shared_store.py": 400,
            "baoserver/providers/media/media_ingest.py": 380,
            "baoserver/providers/media/media_gc.py": 240,
            "baoserver/providers/media/range_proxy.py": 720,
        }
        ranks = {"core": 0, "edge": 1, "providers": 2, "agent": 3, "portal": 4}
        for rel, cap in loc_caps.items():
            abspath = os.path.join(root, rel)
            with open(abspath, encoding="utf-8") as f:
                src = f.read()
            self.assertLessEqual(len(src.splitlines()), cap, f"{rel} exceeded {cap} LOC")
            tree = ast.parse(src, filename=rel)
            my_rank = ranks[rel.split("/")[1]]
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("baoserver."):
                    parts = node.module.split(".")
                    if len(parts) > 1 and parts[1] in ranks:
                        self.assertLessEqual(ranks[parts[1]], my_rank, f"upward import in {rel}: {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("baoserver."):
                            parts = alias.name.split(".")
                            if len(parts) > 1 and parts[1] in ranks:
                                self.assertLessEqual(ranks[parts[1]], my_rank, f"upward import in {rel}: {alias.name}")

    def test_tv9_http1_httpmessage_range_header_returns_206(self) -> None:
        td = _scratch_dir("tv9-http1-range")
        try:
            mp3_path = os.path.join(td, "sample.mp3")
            payload = bytes((i % 251) for i in range(4096))
            with open(mp3_path, "wb") as f:
                f.write(payload)

            msg = email.parser.Parser(_class=http.client.HTTPMessage).parsestr("Range: bytes=0-1023\r\nHost: localhost\r\n\r\n")
            req_obj = http1.Request("media", "127.0.0.1", "GET", "/test-tv9-range.mp3", {}, {}, b"", "", msg)
            resp = serve_file_range(req_obj, mp3_path, content_type="audio/mpeg")
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.headers.get("Content-Range"), "bytes 0-1023/4096")
            self.assertEqual(resp.content_length, 1024)
            body = b"".join(resp.stream) if resp.stream is not None else resp.body
            if resp.on_close is not None:
                resp.on_close()
            self.assertEqual(body, payload[:1024])

            old_routes = list(http1.ROUTES)
            srv = None
            try:
                http1.ROUTES.insert(
                    0,
                    ("media", "GET", re.compile(r"^/test-tv9-range\.mp3$"), lambda req: serve_file_range(req, mp3_path, content_type="audio/mpeg")),
                )
                srv = http1.serve("media", "127.0.0.1", 0)
                port = srv.server_address[1]
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                try:
                    conn.request("GET", "/test-tv9-range.mp3", headers={"Range": "bytes=0-1023"})
                    r = conn.getresponse()
                    got = r.read()
                    self.assertEqual(r.status, 206)
                    self.assertEqual(r.getheader("Content-Range"), "bytes 0-1023/4096")
                    self.assertEqual(len(got), 1024)
                    self.assertEqual(got, payload[:1024])
                finally:
                    conn.close()
            finally:
                http1.ROUTES[:] = old_routes
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
