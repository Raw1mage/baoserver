"""Offline unit and HTTP integration tests for ytlite LAN audio client, proxy, and queue."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent import LlmDirectAgent
from baoserver.core.config import BaoConfig, ConfigError, SecretPermissionError, load_config
from baoserver.core.mapper import ReplyMapper
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore
from baoserver.edge import http1, nlu
from baoserver.edge.http1 import Request
import baoserver.main as bao_main
from baoserver.providers.media import MediaTrack, YtliteClient, YtliteError
from baoserver.providers.vertex_transport import VertexGenerateContentClient


def _write_token(td: str, name: str = "ytlite.token", val: str = "yt-secret-token-001", mode: int = 0o600) -> str:
    p = os.path.join(td, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(val + "\n")
    os.chmod(p, mode)
    return p


def _write_ed25519_key(td: str) -> str:
    priv = Ed25519PrivateKey.generate()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    p = os.path.join(td, "cmsgw-ed25519.key")
    with open(p, "wb") as f:
        f.write(pem)
    os.chmod(p, 0o600)
    return p


class _MockYtliteServer:
    def __init__(self, expected_token: str = "yt-secret-token-001"):
        self.expected_token = expected_token
        self.search_requests: list[dict] = []
        self.audio_requests: list[dict] = []
        self.mode: str = "ok"  # "ok" | "live_only" | "401" | "502" | "504" | "404_audio" | "422_audio"
        self.m4a_bytes = (b"\x00\x00\x00\x18ftypM4A " + b"\xab\xcd\xef\x01" * 4096)
        self.lock = threading.Lock()
        self.srv = self._start()
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"

    def _start(self) -> ThreadingHTTPServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if parent.mode == "401" or auth != f"Bearer {parent.expected_token}":
                    body = b'{"error":"unauthorized"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.wfile.write(body)
                    return False
                return True

            def _handle_audio(self, method: str) -> None:
                if not self._check_auth():
                    return
                vid = urllib.parse.unquote(self.path.split("/api/audio/", 1)[1].split("?", 1)[0])
                rng = self.headers.get("Range", "")
                with parent.lock:
                    parent.audio_requests.append({"method": method, "video_id": vid, "range": rng})
                if parent.mode == "404_audio" or vid == "missing_404":
                    body = b'{"error":"no itag 140"}'
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(body)
                    return
                if parent.mode == "422_audio" or vid == "live_422":
                    body = b'{"error":"live stream not supported"}'
                    self.send_response(422)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(body)
                    return

                data = parent.m4a_bytes
                total = len(data)
                if rng.startswith("bytes="):
                    a_s, _, b_s = rng[6:].partition("-")
                    start = int(a_s or 0)
                    end = int(b_s) if b_s else total - 1
                    if start >= total or end < start:
                        self.send_response(416)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, total - 1)
                    part = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "audio/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(part)))
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(part)
                    return

                self.send_response(200)
                self.send_header("Content-Type", "audio/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(data)

            def do_HEAD(self):
                if self.path.startswith("/api/audio/"):
                    self._handle_audio("HEAD")
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/api/audio/search"):
                    if not self._check_auth():
                        return
                    u = urllib.parse.urlsplit(self.path)
                    qs = dict(urllib.parse.parse_qsl(u.query))
                    with parent.lock:
                        parent.search_requests.append(
                            {
                                "raw_query": u.query,
                                "q": qs.get("q"),
                                "limit": qs.get("limit"),
                                "auth": self.headers.get("Authorization"),
                            }
                        )
                    if parent.mode == "502":
                        body = b'{"error":"bad gateway"}'
                        self.send_response(502)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if parent.mode == "504":
                        body = b'{"error":"gateway timeout"}'
                        self.send_response(504)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if parent.mode == "live_only":
                        results = [
                            {
                                "videoId": "liveVid01",
                                "title": "24小時新聞直播",
                                "author": "LiveNews",
                                "authorId": "ch0",
                                "lengthSeconds": 0,
                                "liveNow": True,
                                "thumbnail": "",
                            }
                        ]
                    else:
                        results = [
                            {
                                "videoId": "liveSkip0",
                                "title": "LIVE stream",
                                "author": "Live",
                                "authorId": "chL",
                                "lengthSeconds": 0,
                                "liveNow": True,
                                "thumbnail": "",
                            },
                            {
                                "videoId": "vidTrack01",
                                "title": "稻香",
                                "author": "周杰倫",
                                "authorId": "ch1",
                                "lengthSeconds": 223,
                                "liveNow": False,
                                "thumbnail": "https://img.local/1.jpg",
                            },
                            {
                                "videoId": "vidTrack02",
                                "title": "晴天",
                                "author": "周杰倫",
                                "authorId": "ch1",
                                "lengthSeconds": 269,
                                "liveNow": False,
                                "thumbnail": "https://img.local/2.jpg",
                            },
                        ]
                    body = json.dumps({"results": results}, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith("/api/audio/"):
                    self._handle_audio("GET")
                    return

                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


class YtliteMediaIntegrationTest(unittest.TestCase):
    def test_config_defaults_disabled_and_token_permission_guard(self):
        bare = BaoConfig()
        self.assertFalse(bare.ytlite.enabled)
        self.assertEqual(bare.ytlite.base_url, "http://192.168.50.41:1214")
        self.assertEqual(bare.ytlite.public_base_url, "http://192.168.50.12")

        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        ex_cfg = load_config(os.path.join(repo_root, "baoserver", "config", "example.toml"), require_config=True)
        self.assertFalse(ex_cfg.ytlite.enabled)

        with tempfile.TemporaryDirectory() as td:
            tok = _write_token(td, mode=0o644)
            toml_path = os.path.join(td, "bao.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(f'[ytlite]\nenabled = true\ntoken_file = "{tok}"\n')

            with self.assertRaises(SecretPermissionError):
                load_config(toml_path, require_config=True)

            os.chmod(tok, 0o640)
            cfg = load_config(toml_path, require_config=True)
            self.assertTrue(cfg.ytlite.enabled)
            self.assertEqual(cfg.secret_files.get("ytlite.token_file"), tok)

            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nenabled = true\nengine_mode = "standalone"\ntoken_file = ""\n')
            standalone_cfg = load_config(toml_path, require_config=True)
            self.assertTrue(standalone_cfg.ytlite.enabled)
            self.assertEqual(standalone_cfg.ytlite.engine_mode, "standalone")

            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nenabled = true\nengine_mode = "external_ytlite"\ntoken_file = ""\n')
            with self.assertRaises(ConfigError):
                load_config(toml_path, require_config=True)

    def test_client_search_filtering_and_loud_errors(self):
        srv = _MockYtliteServer()
        try:
            with tempfile.TemporaryDirectory() as td:
                tok = _write_token(td, mode=0o640)
                client = YtliteClient(base_url=srv.base_url, token_file=tok, timeout_s=5.0, search_limit=5)

                tracks = client.search("周杰倫 稻香", limit=4)
                self.assertEqual(len(tracks), 2)
                self.assertEqual(tracks[0].video_id, "vidTrack01")
                self.assertEqual(tracks[0].title, "稻香")
                self.assertEqual(tracks[1].video_id, "vidTrack02")
                self.assertEqual(srv.search_requests[-1]["q"], "周杰倫 稻香")
                self.assertEqual(srv.search_requests[-1]["limit"], "4")
                self.assertEqual(srv.search_requests[-1]["auth"], "Bearer yt-secret-token-001")
                self.assertIn("%E5%91%A8%E6%9D%B0%E5%80%AB", srv.search_requests[-1]["raw_query"])

                srv.mode = "live_only"
                with self.assertRaises(YtliteError) as ctx_live:
                    client.search("新聞直播")
                self.assertEqual(ctx_live.exception.code, "live_only")
                self.assertEqual(ctx_live.exception.http_status, 422)

                for mode, want_status in (("401", 401), ("502", 502), ("504", 504)):
                    srv.mode = mode
                    with self.assertRaises(YtliteError) as ctx_err:
                        client.search("test")
                    self.assertEqual(ctx_err.exception.http_status, want_status)
                    self.assertNotIn("yt-secret-token-001", str(ctx_err.exception))
        finally:
            srv.close()

    def test_http_proxy_head_get_and_two_concurrent_range_requests(self):
        srv = _MockYtliteServer()
        old_client = bao_main.YTLITE_CLIENT
        old_queue = bao_main.MEDIA_QUEUE
        old_log = http1.LOG
        http1.LOG = http1.JsonlLog(None)
        try:
            with tempfile.TemporaryDirectory() as td:
                tok = _write_token(td, mode=0o640)
                client = YtliteClient(base_url=srv.base_url, token_file=tok, timeout_s=5.0)
                mq = MediaQueueManager(ttl_s=7200)
                bao_main.YTLITE_CLIENT = client
                bao_main.MEDIA_QUEUE = mq

                _, tok_ok, has_next = mq.set_queue(
                    "bao-01",
                    [
                        MediaTrack(video_id="vidTrack01", title="稻香"),
                        MediaTrack(video_id="live_422", title="直播異常"),
                        MediaTrack(video_id="missing_404", title="缺檔"),
                    ],
                )
                self.assertTrue(has_next)
                _, tok_422, _ = mq.next_track("bao-01")
                _, tok_404, _ = mq.next_track("bao-01")

                proxy_srv = http1.serve("media", "127.0.0.1", 0)
                proxy_port = proxy_srv.server_address[1]
                try:
                    # 1. HEAD request with Range: bytes=0-
                    req_head = urllib.request.Request(
                        f"http://127.0.0.1:{proxy_port}/ainirobot/yt/{tok_ok}.m4a",
                        method="HEAD",
                        headers={"Range": "bytes=0-"},
                    )
                    with urllib.request.urlopen(req_head, timeout=5) as r_head:
                        self.assertEqual(r_head.status, 206)
                        self.assertEqual(r_head.headers.get("Content-Type"), "audio/mp4")
                        self.assertEqual(r_head.headers.get("Accept-Ranges"), "bytes")
                        self.assertEqual(
                            r_head.headers.get("Content-Range"),
                            f"bytes 0-{len(srv.m4a_bytes) - 1}/{len(srv.m4a_bytes)}",
                        )
                        self.assertEqual(int(r_head.headers.get("Content-Length")), len(srv.m4a_bytes))
                        self.assertEqual(r_head.read(), b"")

                    # 2. Two concurrent GET requests with Range: bytes=0- (RockFFPlayer behavior)
                    def _fetch_range(rng_val: str) -> tuple[int, dict, bytes]:
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{proxy_port}/ainirobot/yt/{tok_ok}.m4a",
                            method="GET",
                            headers={"Range": rng_val},
                        )
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()

                    with ThreadPoolExecutor(max_workers=2) as pool:
                        f1 = pool.submit(_fetch_range, "bytes=0-")
                        f2 = pool.submit(_fetch_range, "bytes=0-")
                        st1, hdr1, body1 = f1.result(timeout=5)
                        st2, hdr2, body2 = f2.result(timeout=5)

                    for st, hdr, body in ((st1, hdr1, body1), (st2, hdr2, body2)):
                        self.assertEqual(st, 206)
                        self.assertEqual(hdr.get("content-type"), "audio/mp4")
                        self.assertEqual(hdr.get("accept-ranges"), "bytes")
                        self.assertEqual(
                            hdr.get("content-range"),
                            f"bytes 0-{len(srv.m4a_bytes) - 1}/{len(srv.m4a_bytes)}",
                        )
                        self.assertEqual(int(hdr.get("content-length")), len(srv.m4a_bytes))
                        self.assertEqual(body, srv.m4a_bytes)

                    # 3. Unknown token -> 404; upstream 422 / 404 propagated cleanly
                    for path_tok, want_code in (
                        ("unknown-token-999", 404),
                        (tok_422, 422),
                        (tok_404, 404),
                    ):
                        req_err = urllib.request.Request(
                            f"http://127.0.0.1:{proxy_port}/ainirobot/yt/{path_tok}.m4a",
                            method="GET",
                        )
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            urllib.request.urlopen(req_err, timeout=5)
                        self.assertEqual(ctx.exception.code, want_code)
                        ctx.exception.close()
                finally:
                    proxy_srv.shutdown()
                    proxy_srv.server_close()
        finally:
            bao_main.YTLITE_CLIENT = old_client
            bao_main.MEDIA_QUEUE = old_queue
            http1.LOG = old_log
            srv.close()

    def test_llm_direct_play_audio_program_queue_nav_and_auto_next(self):
        srv = _MockYtliteServer()
        old_agent, old_store, old_conv = nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION
        old_hook, old_deadline = nlu.HOOK, nlu.AGENT_DEADLINE_MS
        old_mq, old_pub = nlu.MEDIA_QUEUE, nlu.YTLITE_PUBLIC_BASE_URL
        old_log = http1.LOG
        http1.LOG = http1.JsonlLog(None)
        try:
            with tempfile.TemporaryDirectory() as td:
                tok = _write_token(td, mode=0o640)
                key_path = _write_ed25519_key(td)
                client = YtliteClient(base_url=srv.base_url, token_file=tok, timeout_s=5.0)
                mq = MediaQueueManager(ttl_s=7200)

                def fake_vertex_post(url, body, headers, timeout_s, max_bytes):
                    del url, headers, timeout_s, max_bytes
                    payload = json.loads(body.decode("utf-8"))["body"]
                    tool_names = [d["name"] for d in payload["tools"][0]["functionDeclarations"]]
                    self.assertIn("play_audio_program", tool_names)
                    self.assertIn("play_audio_program", payload["systemInstruction"]["parts"][0]["text"])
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
                                                    "args": {"query": "周杰倫 稻香"},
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
                    http_post=fake_vertex_post,
                )
                agent = LlmDirectAgent(
                    api="vertex",
                    vertex_client=vtx,
                    weather_key_file="",
                    ytlite_client=client,
                    media_queue=mq,
                    ytlite_public_base_url="http://192.168.50.12",
                )
                store = TurnStore()
                nlu.configure(
                    agent=agent,
                    turn_store=store,
                    media_queue=mq,
                    ytlite_public_base_url="http://192.168.50.12",
                )

                # 1. Voice request invokes play_audio_program -> music/play_audio, A (silent start), data={"next": True}
                req1 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "播放周杰倫的稻香", "intent": "[]", "sid": "sid-yt-1", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body1 = json.loads(nlu.intent_invoke(req1).body.decode("utf-8"))
                self.assertEqual(body1["domain"], "music")
                self.assertEqual(body1["english_domain"], "music")
                self.assertEqual(body1["intent"], "play_audio")
                self.assertEqual(body1["answer"]["type"], "A")
                self.assertEqual(body1["answer"]["text"], "")
                self.assertFalse(body1["answer"]["needHistoryReport"])
                self.assertTrue(body1["answer"]["audio"].startswith("http://192.168.50.12/ainirobot/yt/"))
                self.assertTrue(body1["answer"]["audio"].endswith(".m4a"))
                self.assertEqual(body1["data"], {"next": True})

                # 2. Voice "下一首" advances to track 2 (silent start, last track -> no data.next)
                req2 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "下一首", "intent": "[]", "sid": "sid-yt-2", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body2 = json.loads(nlu.intent_invoke(req2).body.decode("utf-8"))
                self.assertEqual(body2["domain"], "music")
                self.assertEqual(body2["intent"], "play_audio")
                self.assertEqual(body2["answer"]["type"], "A")
                self.assertEqual(body2["answer"]["text"], "")
                self.assertNotIn("data", body2)

                # 3. At end of queue, "下一首" speaks honest boundary message
                req3 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "下一首", "intent": "[]", "sid": "sid-yt-3", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body3 = json.loads(nlu.intent_invoke(req3).body.decode("utf-8"))
                self.assertEqual(body3["answer"]["type"], "T")
                self.assertEqual(body3["answer"]["text"], "已經是最後一首了")

                # 4. Voice "上一首" goes back to track 1 (silent start, with data={"next": True})
                req4 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "上一首", "intent": "[]", "sid": "sid-yt-4", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body4 = json.loads(nlu.intent_invoke(req4).body.decode("utf-8"))
                self.assertEqual(body4["domain"], "music")
                self.assertEqual(body4["intent"], "play_audio")
                self.assertEqual(body4["answer"]["type"], "A")
                self.assertEqual(body4["answer"]["text"], "")
                self.assertEqual(body4["data"], {"next": True})

                # 5. At first track, "上一首" speaks honest boundary message
                req5 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "上一首", "intent": "[]", "sid": "sid-yt-5", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body5 = json.loads(nlu.intent_invoke(req5).body.decode("utf-8"))
                self.assertEqual(body5["answer"]["type"], "T")
                self.assertEqual(body5["answer"]["text"], "已經是第一首了")

                # 6. Speaker auto_next callback (text="" and intent=[{"english_domain":"general_command","intent":"auto_next"}])
                auto_intent = json.dumps([{"english_domain": "general_command", "domain": "", "intent": "auto_next", "slots": [{}]}])
                req6 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"text": "", "intent": auto_intent, "sid": "sid-yt-auto", "sign": "x"},
                    b"",
                    "",
                    {},
                )
                body6 = json.loads(nlu.intent_invoke(req6).body.decode("utf-8"))
                self.assertEqual(body6["domain"], "music")
                self.assertEqual(body6["intent"], "play_audio")
                self.assertEqual(body6["answer"]["type"], "A")
                self.assertEqual(body6["answer"]["text"], "")

                # 7. Live-only error speaks honest error without faking playback
                srv.mode = "live_only"
                rep_live = agent.handle(TurnRequest.new(text="播放新聞直播", session_id="sid-live"))
                self.assertIsNone(rep_live.audio_url)
                self.assertIn("直播", rep_live.speak_text)

                # 8. Mapper direct check with has_next=True
                mapped_direct = ReplyMapper().map_with_meta(
                    TurnReply(
                        speak_text="為您播放測試",
                        audio_url="http://192.168.50.12/ainirobot/yt/abc.m4a",
                        domain="music",
                        intent="play_audio",
                        has_next=True,
                    ),
                    sid="sid-direct",
                )
                self.assertEqual(mapped_direct.intent_protocol["data"], {"next": True})
                self.assertEqual(mapped_direct.intent_protocol["answer"]["type"], "TA")
        finally:
            nlu.configure(
                agent=old_agent,
                turn_store=old_store,
                conversation=old_conv,
                hook=old_hook,
                deadline_ms=old_deadline,
                media_queue=old_mq,
                ytlite_public_base_url=old_pub,
            )
            http1.LOG = old_log
            srv.close()


if __name__ == "__main__":
    unittest.main()
