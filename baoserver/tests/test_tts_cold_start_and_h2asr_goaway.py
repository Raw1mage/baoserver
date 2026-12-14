"""Unit tests for cold-start leading silence padding and h2asr idle HTTP/2 GOAWAY."""
from __future__ import annotations

import contextlib
import json
import math
import os
import socket
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

from baoserver.codec.kratos_opus import decode_kratos_opus, parse_kratos_frames
from baoserver.core.config import BaoConfig, load_config
from baoserver.edge import h2asr, h2tts, http1
from baoserver.edge.http1 import JsonlLog, Request
from baoserver.providers.tts.base import BaseTtsProvider, TtsResult


class _ToneBackend(BaseTtsProvider):
    name = "tone_cold_test"

    def synthesize_pcm(self, text: str, *, voice=None, speed=None, bypass_cache=False) -> TtsResult:
        del text, voice, speed, bypass_cache
        n = 3200  # 200 ms = 10 Opus frames at 16 kHz
        samples = [int(round(7500 * math.sin(2.0 * math.pi * 440.0 * i / 16000))) for i in range(n)]
        return TtsResult(ok=True, pcm_s16le_16k=struct.pack(f"<{n}h", *samples), engine=self.name)


def _post_tts(sn: str, devid: str, tex: str | None, *, idx: str = "1", aue: str = "2"):
    form = {"sn": sn, "deviceid": devid, "idx": idx}
    if idx == "1" and tex is not None:
        form.update({"tex": tex, "cod": "2", "aue": aue})
    req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, form, b"", "", {})
    return h2tts.text2audio(req), req


def _trigger_open_mic_asr(text: str, devid: str) -> None:
    h2tts.register_pending_tts_broadcast(text, open_mic=True, devid=devid, source_kind="alarm_nag")
    req_asr = Request(
        "tts", "xb.asr.ainirobot.com", "POST", "/text-asr/v1", {}, {},
        json.dumps({"sid": f"sid-{devid}", "text": text, "deviceid": devid}).encode("utf-8"),
        "application/json", {},
    )
    resp = h2tts.text_asr(req_asr)
    assert resp.status == 200


class TtsColdStartLeadingSilenceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = (
            h2tts.BACKEND,
            h2tts.POLICY_RESOLVER,
            h2tts.PORTAL,
            h2tts.COLD_START_LEADING_SILENCE_MS,
            h2tts.COLD_START_IDLE_S,
        )

    def tearDown(self) -> None:
        h2tts.configure(
            self._orig[0],
            policy_resolver=self._orig[1],
            portal=self._orig[2],
            cold_start_leading_silence_ms=self._orig[3],
            cold_start_idle_s=self._orig[4],
        )

    def test_config_defaults_toml_and_env_override(self) -> None:
        cfg_def = BaoConfig()
        self.assertEqual(cfg_def.tts.cold_start_leading_silence_ms, 1200)
        self.assertAlmostEqual(cfg_def.tts.cold_start_idle_s, 3.0)

        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write("[tts]\ncold_start_leading_silence_ms = 900\ncold_start_idle_s = 4.5\n")
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.tts.cold_start_leading_silence_ms, 900)
            self.assertAlmostEqual(cfg.tts.cold_start_idle_s, 4.5)

            with mock.patch.dict(os.environ, {"BAOSERVER_TTS_COLD_START_PAD_MS": "0", "BAOSERVER_TTS_COLD_START_IDLE_S": "5.0"}):
                cfg_env = load_config(toml_path, require_config=True)
                self.assertEqual(cfg_env.tts.cold_start_leading_silence_ms, 0)
                self.assertAlmostEqual(cfg_env.tts.cold_start_idle_s, 5.0)

    def test_cold_start_pads_first_chunk_only_skips_warm_and_preserves_open_mic_trailing(self) -> None:
        clock = [100.0]

        with mock.patch("baoserver.edge.tts_silence.time.monotonic", side_effect=lambda: clock[0]):
            h2tts.configure(_ToneBackend(), cold_start_leading_silence_ms=1200, cold_start_idle_s=3.0)

            # 1. Cold start single-chunk -> +60 silent leading frames (+1200 ms)
            r1, req1 = _post_tts("sn-c1", "dev-cold", "你好小豹")
            blob1 = r1.body.split(h2tts.SEP)[2]
            self.assertEqual(req1.note.get("leading_silence_ms"), 1200)
            self.assertIsNone(req1.note.get("trailing_silence_ms"))
            self.assertEqual(len(parse_kratos_frames(blob1)), 10 + 60)
            pcm1, _ = decode_kratos_opus(blob1)
            head_samples = struct.unpack(f"<{60 * 320}h", pcm1[: 60 * 320 * 2])
            self.assertEqual(max(abs(s) for s in head_samples), 0)

            # 2. Warm back-to-back (< 3.0s) -> 0 leading pad (10 frames)
            clock[0] = 101.0
            r2, req2 = _post_tts("sn-w1", "dev-cold", "你好小豹")
            blob2 = r2.body.split(h2tts.SEP)[2]
            self.assertIsNone(req2.note.get("leading_silence_ms"))
            self.assertEqual(len(parse_kratos_frames(blob2)), 10)

            # 3. After >= 3.0s idle -> cold again, and hits the cold-padded cache entry!
            clock[0] = 104.5
            r3, req3 = _post_tts("sn-c2", "dev-cold", "你好小豹")
            blob3 = r3.body.split(h2tts.SEP)[2]
            self.assertTrue(req3.note.get("tts_cached"))
            self.assertEqual(req3.note.get("leading_silence_ms"), 1200)
            self.assertEqual(len(parse_kratos_frames(blob3)), 10 + 60)

            # 4. Multi-chunk cold start + open_mic=True:
            #    chunk 1 gets leading pad (+60) ONLY; chunk 2 gets trailing pad (+35) ONLY
            clock[0] = 110.0
            long_nag = "駱品希，準備洗澡睡覺囉，書包和便當盒都已經收拾好了沒有？請說知道了關閉提醒。"
            _trigger_open_mic_asr(long_nag, "dev-cold")
            rc1, reqc1 = _post_tts("sn-mc-c1", "dev-cold", long_nag, idx="1")
            rc2, reqc2 = _post_tts("sn-mc-c1", "dev-cold", None, idx="2")
            self.assertEqual(reqc1.note.get("leading_silence_ms"), 1200)
            self.assertIsNone(reqc1.note.get("trailing_silence_ms"))
            self.assertEqual(len(parse_kratos_frames(rc1.body.split(h2tts.SEP)[2])), 10 + 60)
            self.assertIsNone(reqc2.note.get("leading_silence_ms"))
            self.assertEqual(reqc2.note.get("trailing_silence_ms"), 700)
            self.assertEqual(len(parse_kratos_frames(rc2.body.split(h2tts.SEP)[2])), 10 + 35)

            # 5. Cold start + single-chunk open_mic=True -> BOTH +60 leading AND +35 trailing (+95 frames)
            clock[0] = 120.0
            short_nag = "喝杯水，請說知道了關閉提醒。"
            _trigger_open_mic_asr(short_nag, "dev-cold")
            rs, reqs = _post_tts("sn-sc-om", "dev-cold", short_nag, idx="1")
            self.assertEqual(reqs.note.get("leading_silence_ms"), 1200)
            self.assertEqual(reqs.note.get("trailing_silence_ms"), 700)
            self.assertEqual(len(parse_kratos_frames(rs.body.split(h2tts.SEP)[2])), 10 + 60 + 35)

            # 6. cold_start_leading_silence_ms=0 disables leading pad completely
            h2tts.configure(_ToneBackend(), cold_start_leading_silence_ms=0, cold_start_idle_s=3.0)
            r_dis, req_dis = _post_tts("sn-dis", "dev-dis", "測試關閉前導靜音")
            self.assertIsNone(req_dis.note.get("leading_silence_ms"))
            self.assertEqual(len(parse_kratos_frames(r_dis.body.split(h2tts.SEP)[2])), 10)


def _install_fake_h2_modules():
    """Provide an RFC-7540-faithful h2 stub when system python3 lacks the h2 package."""
    h2_mod = types.ModuleType("h2")
    cfg_mod = types.ModuleType("h2.config")
    conn_mod = types.ModuleType("h2.connection")
    err_mod = types.ModuleType("h2.errors")
    ev_mod = types.ModuleType("h2.events")

    class ErrorCodes:
        NO_ERROR = 0

    class H2Configuration:
        def __init__(self, client_side: bool = False, header_encoding: str | None = None):
            self.client_side = client_side
            self.header_encoding = header_encoding

    class H2Connection:
        def __init__(self, config=None):
            self.config = config
            self._out = bytearray()
            self.closed_error_codes: list[int] = []

        def initiate_connection(self) -> None:
            # Server SETTINGS frame (empty, type=0x04, flags=0, stream=0)
            self._out.extend(b"\x00\x00\x00\x04\x00\x00\x00\x00\x00")

        def receive_data(self, data: bytes):
            del data
            return []

        def close_connection(self, error_code: int = 0) -> None:
            self.closed_error_codes.append(int(error_code))
            payload = struct.pack(">II", 0, int(error_code))
            # RFC 7540 §6.8 GOAWAY frame: length=8, type=0x07, flags=0x00, stream_id=0
            frame_hdr = struct.pack(">I", len(payload))[1:] + struct.pack(">BBI", 0x07, 0x00, 0)
            self._out.extend(frame_hdr + payload)

        def data_to_send(self) -> bytes:
            data = bytes(self._out)
            self._out.clear()
            return data

    cfg_mod.H2Configuration = H2Configuration
    conn_mod.H2Connection = H2Connection
    err_mod.ErrorCodes = ErrorCodes
    for name in ("RequestReceived", "DataReceived", "StreamEnded", "StreamReset"):
        setattr(ev_mod, name, type(name, (), {}))
    h2_mod.config = cfg_mod
    h2_mod.connection = conn_mod
    h2_mod.errors = err_mod
    h2_mod.events = ev_mod
    return {
        "h2": h2_mod,
        "h2.config": cfg_mod,
        "h2.connection": conn_mod,
        "h2.errors": err_mod,
        "h2.events": ev_mod,
    }


def _parse_h2_frames(raw: bytes) -> list[tuple[int, int, int, bytes]]:
    frames = []
    off = 0
    while off + 9 <= len(raw):
        flen = int.from_bytes(raw[off : off + 3], "big")
        ftype, flags = raw[off + 3], raw[off + 4]
        sid = struct.unpack(">I", raw[off + 5 : off + 9])[0] & 0x7FFFFFFF
        payload = raw[off + 9 : off + 9 + flen]
        frames.append((ftype, flags, sid, payload))
        off += 9 + flen
    return frames


class _IdleTimeoutSocket:
    def __init__(self, *, send_error: BaseException | None = None) -> None:
        self._timeout: float | None = None
        self.sent = bytearray()
        self.closed = False
        self.send_error = send_error
        self.send_count = 0

    def selected_alpn_protocol(self) -> str:
        return "h2"

    def gettimeout(self) -> float | None:
        return self._timeout

    def settimeout(self, val: float | None) -> None:
        self._timeout = val

    def recv(self, n: int) -> bytes:
        del n
        raise socket.timeout("timed out")

    def sendall(self, data: bytes) -> None:
        self.send_count += 1
        if self.send_count > 1 and self.send_error is not None:
            raise self.send_error
        self.sent.extend(data)


class H2AsrIdleGoawayTest(unittest.TestCase):
    def _run_serve_conn(self, sock: _IdleTimeoutSocket):
        logs: list[dict] = []
        log = JsonlLog(None, on_record=logs.append)
        try:
            __import__("h2.config")
            __import__("h2.connection")
            __import__("h2.errors")
            __import__("h2.events")
            patch_ctx = contextlib.nullcontext()
        except ImportError:
            patch_ctx = mock.patch.dict(sys.modules, _install_fake_h2_modules())
        with patch_ctx:
            h2asr.serve_conn(sock, log, idle_timeout_s=0.05)
        return logs

    def test_idle_timeout_sends_goaway_no_error_before_closing(self) -> None:
        sock = _IdleTimeoutSocket()
        logs = self._run_serve_conn(sock)

        frames = _parse_h2_frames(bytes(sock.sent))
        goaways = [fr for fr in frames if fr[0] == 0x07]
        self.assertEqual(len(goaways), 1, f"expected GOAWAY frame, got frames={frames!r}")
        _, _, sid, payload = goaways[0]
        self.assertEqual(sid, 0)
        _, error_code = struct.unpack(">II", payload[:8])
        self.assertEqual(error_code, 0)  # NO_ERROR

        self.assertFalse(any(e.get("kind") == "replica-error" for e in logs), f"unexpected error logs: {logs!r}")
        self.assertTrue(any(e.get("event") == "conn-idle-goaway" and e.get("goaway_sent") is True for e in logs))
        self.assertTrue(any(e.get("event") == "conn-closed" and e.get("idle_closed") is True for e in logs))

    def test_idle_timeout_handles_broken_pipe_during_goaway_gracefully(self) -> None:
        sock = _IdleTimeoutSocket(send_error=BrokenPipeError("peer gone"))
        logs = self._run_serve_conn(sock)
        self.assertFalse(any(e.get("kind") == "replica-error" for e in logs))
        self.assertTrue(any(e.get("event") == "conn-idle-goaway" and e.get("goaway_sent") is False for e in logs))
        self.assertTrue(any(e.get("event") == "conn-closed" for e in logs))


class H2TtsFallbackObservabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL, http1.LOG, h2tts.LOG)

    def tearDown(self) -> None:
        http1.LOG = self._orig[3]
        h2tts.LOG = self._orig[4]
        h2tts.configure(self._orig[0], policy_resolver=self._orig[1], portal=self._orig[2])

    def test_slot_cmsgw_relay_fallback_to_sherpa_logs_provider_error_and_note(self) -> None:
        from baoserver.providers.tts.base import TtsProviderError

        class _SherpaStub(_ToneBackend):
            name = "sherpa_vits"

        class _SlotPortalStub:
            def __init__(self) -> None:
                self.cfg = BaoConfig()
                self.calls = 0

            def resolve_tts_execution(self, form: dict):
                del form
                pol = types.SimpleNamespace(
                    tts_voice="Kore", tts_speed=1.0, owner_user_id="u1", devid="dev-fb",
                    tts_provider="slot", tts_slot_id="slot-relay-1",
                )
                tgt = types.SimpleNamespace(
                    mode="slot_cmsgw_relay", owner_user_id="u1", provider_id="cmsgw_relay",
                    slot_id="slot-relay-1", sa_json="", ed25519_private_key_pem="k",
                    bearer_token="", oauth_cred_hash="", gcp_project="p", gcp_location="us-central1",
                    base_url="http://cmsgw.local", client_id="bao", auth_mode="ed25519",
                    account_mode="pinned", pinned_account_id="acc1",
                )
                return pol, tgt

            def synthesize_byok_gemini_tts(self, chunk_text: str, params: dict):
                del chunk_text, params
                self.calls += 1
                if self.calls == 1:
                    raise TtsProviderError("http_502", "cmsgw relay 502 bad gateway", provider="vertex_gemini", http_status=502)
                return _ToneBackend().synthesize_tts("ok", {"aue": "2"})

        logs: list[dict] = []
        test_log = JsonlLog(None, on_record=logs.append)
        http1.LOG = test_log
        h2tts.LOG = test_log
        portal = _SlotPortalStub()
        h2tts.configure(_SherpaStub(), policy_resolver=None, portal=portal, cold_start_leading_silence_ms=0)

        resp1, req1 = _post_tts("sn-fb-1", "dev-fb", "好的")
        self.assertEqual(resp1.status, 200)
        self.assertEqual(req1.note.get("tts_fallback_from"), "vertex_gemini")
        self.assertIn("http_502", str(req1.note.get("tts_fallback_error") or ""))
        self.assertIn("cmsgw relay 502", str(req1.note.get("tts_fallback_error") or ""))
        err_logs = [e for e in logs if e.get("kind") == "provider_error" and e.get("role") == "tts"]
        self.assertEqual(len(err_logs), 1)
        self.assertEqual(err_logs[0]["provider"], "vertex_gemini")
        self.assertEqual(err_logs[0]["code"], "http_502")
        self.assertEqual(err_logs[0]["sn"], "sn-fb-1")

        # Fallback response must NOT poison TTS cache for subsequent turn
        resp2, req2 = _post_tts("sn-fb-2", "dev-fb", "好的")
        self.assertEqual(resp2.status, 200)
        self.assertEqual(portal.calls, 2)
        self.assertIsNone(req2.note.get("tts_fallback_from"))


if __name__ == "__main__":
    unittest.main()
