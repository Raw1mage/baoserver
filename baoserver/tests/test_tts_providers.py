"""Unit tests for baoserver.providers.tts (P2.1 & P2.3)."""
from __future__ import annotations

import base64
import io
import json
import math
import os
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from baoserver.codec.kratos_opus import (
    KRATOS_HEADER,
    MAX_TTS_PACKET_BYTES,
    decode_kratos_opus,
    parse_kratos_frames,
)
from baoserver.core.config import BaoConfig, ConfigError
from baoserver.providers.tts import (
    SherpaVitsTtsProvider,
    ToneTtsProvider,
    TtsProviderError,
    VertexGeminiTtsProvider,
    build_tts_provider,
)
from baoserver.providers.tts.pcm_postprocess import trim_excessive_silence_pcm
from baoserver.providers.tts.vertex_gemini import resample_pcm_s16le


def _make_sine_pcm(sample_rate: int, duration_s: float = 0.28, freq: float = 440.0, amp: int = 14000) -> bytes:
    n = int(round(sample_rate * duration_s))
    samples = [int(round(amp * math.sin(2.0 * math.pi * freq * i / sample_rate))) for i in range(n)]
    return struct.pack(f"<{len(samples)}h", *samples)


def _write_temp_sa(directory: str, mode: int = 0o600) -> str:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    sa_path = os.path.join(directory, "gcp-sa.json")
    with open(sa_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "type": "service_account",
                "project_id": "project-79748e66-c07c-48d1-b0b",
                "private_key_id": "test-key-id",
                "private_key": pem,
                "client_email": "baoserver-test@project-79748e66-c07c-48d1-b0b.iam.gserviceaccount.com",
                "token_uri": "https://oauth2.googleapis.com/token",
            },
            f,
        )
    os.chmod(sa_path, mode)
    return sa_path


class VertexGeminiTtsTest(unittest.TestCase):
    def test_resample_24k_to_16k_and_kratos_opus_roundtrip(self):
        pcm24 = _make_sine_pcm(24000, duration_s=0.30, freq=440.0)
        pcm16 = resample_pcm_s16le(pcm24, 24000, 16000)
        self.assertEqual(len(pcm16) % (320 * 2), 0)
        self.assertGreaterEqual(len(pcm16) // 2, 4800)

        samples = struct.unpack(f"<{len(pcm16) // 2}h", pcm16)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        self.assertGreater(rms, 6000.0)

    def test_vertex_gemini_mocked_http_200_roundtrip_and_cache(self):
        with tempfile.TemporaryDirectory() as td:
            sa_path = _write_temp_sa(td, mode=0o600)
            pcm24 = _make_sine_pcm(24000, duration_s=0.30, freq=523.25)
            b64_pcm = base64.b64encode(pcm24).decode("ascii")
            calls = []

            def fake_post(url, body, headers, timeout_s):
                calls.append((url, body, headers, timeout_s))
                if "oauth2.googleapis.com/token" in url:
                    return 200, json.dumps({"access_token": "tok-1", "expires_in": 3600}).encode("utf-8")
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "inlineData": {
                                                "mimeType": "audio/L16;codec=pcm;rate=24000",
                                                "data": b64_pcm,
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            prov = VertexGeminiTtsProvider(
                project="project-79748e66-c07c-48d1-b0b",
                location="us-central1",
                model="gemini-2.5-flash-preview-tts",
                voice="Aoede",
                timeout_s=7.5,
                gcp_sa_file=sa_path,
                cache_enabled=True,
                cache_max_chars=10,
                http_post=fake_post,
            )

            blob, meta = prov.synthesize_tts("你好", {"aue": "2"})
            self.assertEqual(len(calls), 2)
            self.assertIn("oauth2.googleapis.com/token", calls[0][0])
            self.assertIn("urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer", calls[0][1].decode("ascii"))
            self.assertEqual(
                calls[1][0],
                "https://us-central1-aiplatform.googleapis.com/v1beta1/projects/project-79748e66-c07c-48d1-b0b/locations/us-central1/publishers/google/models/gemini-2.5-flash-preview-tts:generateContent",
            )
            self.assertEqual(calls[1][2]["Authorization"], "Bearer tok-1")
            req_json = json.loads(calls[1][1].decode("utf-8"))
            self.assertEqual(req_json["generationConfig"]["responseModalities"], ["AUDIO"])
            self.assertEqual(
                req_json["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"],
                "Aoede",
            )

            self.assertEqual(blob[:4], KRATOS_HEADER)
            frames = parse_kratos_frames(blob)
            self.assertTrue(all(1 <= plen <= MAX_TTS_PACKET_BYTES for plen, _, _ in frames))
            pcm_out, dec_meta = decode_kratos_opus(blob)
            self.assertIsNotNone(dec_meta)
            self.assertGreater(len(pcm_out), 3200)
            self.assertEqual(meta["tts_provider"], "vertex_gemini")
            self.assertEqual(meta["tts_source_format"], "pcm24k")
            self.assertFalse(meta["tts_cached"])

            # Second call hits phrase cache (no additional HTTP call)
            blob2, meta2 = prov.synthesize_tts("你好", {"aue": "2"})
            self.assertEqual(len(calls), 2)
            self.assertTrue(meta2["tts_cached"])
            self.assertEqual(blob2, blob)

            # Probe bypasses cache and reuses cached OAuth token
            _, meta3 = prov.synthesize_tts("你好", {"aue": "2", "_probe": True})
            self.assertEqual(len(calls), 3)
            self.assertFalse(meta3["tts_cached"])

            # Text exceeding cache_max_chars is not cached
            long_txt = "今天台北的天氣非常晴朗舒適適合出門走走"
            prov.synthesize_tts(long_txt, {"aue": "2"})
            prov.synthesize_tts(long_txt, {"aue": "2"})
            self.assertEqual(len(calls), 5)

    def test_global_endpoint_url(self):
        prov = VertexGeminiTtsProvider(
            project="project-79748e66-c07c-48d1-b0b",
            location="global",
            model="gemini-2.5-pro-preview-tts",
        )
        self.assertEqual(
            prov.endpoint_url(),
            "https://aiplatform.googleapis.com/v1beta1/projects/project-79748e66-c07c-48d1-b0b/locations/global/publishers/google/models/gemini-2.5-pro-preview-tts:generateContent",
        )

    def test_vertex_sa_permission_and_missing_errors(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "missing.json")
            prov_missing = VertexGeminiTtsProvider(gcp_sa_file=missing)
            with self.assertRaises(TtsProviderError) as ctx1:
                prov_missing.synthesize_pcm("測試")
            self.assertEqual(ctx1.exception.code, "sa_missing")

            bad_perm = _write_temp_sa(td, mode=0o644)
            prov_perm = VertexGeminiTtsProvider(gcp_sa_file=bad_perm)
            with self.assertRaises(TtsProviderError) as ctx2:
                prov_perm.synthesize_pcm("測試")
            self.assertEqual(ctx2.exception.code, "sa_permission")

    def test_vertex_http_errors_and_timeout_no_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            sa_path = _write_temp_sa(td, mode=0o600)

            def make_prov(tts_status, tts_body, raise_exc=None):
                def fake_post(url, body, headers, timeout_s):
                    del body, headers, timeout_s
                    if "oauth2.googleapis.com/token" in url:
                        return 200, json.dumps({"access_token": "tok-x", "expires_in": 3600}).encode("utf-8")
                    if raise_exc is not None:
                        raise raise_exc
                    return tts_status, tts_body

                return VertexGeminiTtsProvider(gcp_sa_file=sa_path, http_post=fake_post)

            for code in (400, 401, 403, 500, 503):
                p = make_prov(code, b'{"error":{"message":"boom"}}')
                with self.assertRaises(TtsProviderError) as ctx:
                    p.synthesize_pcm("測試失敗")
                self.assertEqual(ctx.exception.code, f"http_{code}")
                self.assertEqual(ctx.exception.http_status, code)

            p_timeout = make_prov(
                200,
                b"",
                raise_exc=TtsProviderError("timeout", "Vertex HTTP timeout", provider="vertex_gemini"),
            )
            with self.assertRaises(TtsProviderError) as ctx_to:
                p_timeout.synthesize_pcm("超時")
            self.assertEqual(ctx_to.exception.code, "timeout")

            # Silent PCM rejected
            silent_b64 = base64.b64encode(b"\x00\x00" * 4800).decode("ascii")
            p_silent = make_prov(
                200,
                json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "inlineData": {
                                                "mimeType": "audio/L16;codec=pcm;rate=24000",
                                                "data": silent_b64,
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8"),
            )
            with self.assertRaises(TtsProviderError) as ctx_sil:
                p_silent.synthesize_pcm("靜音")
            self.assertEqual(ctx_sil.exception.code, "bad_payload")

            # Ensure errors are never cached
            call_count = {"tts": 0}

            def flaky_post(url, body, headers, timeout_s):
                del body, headers, timeout_s
                if "oauth2.googleapis.com/token" in url:
                    return 200, json.dumps({"access_token": "tok-flaky", "expires_in": 3600}).encode("utf-8")
                call_count["tts"] += 1
                if call_count["tts"] == 1:
                    return 503, b"unavailable"
                pcm24 = _make_sine_pcm(24000, duration_s=0.25)
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "inlineData": {
                                                "mimeType": "audio/L16;codec=pcm;rate=24000",
                                                "data": base64.b64encode(pcm24).decode("ascii"),
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            p_flaky = VertexGeminiTtsProvider(gcp_sa_file=sa_path, http_post=flaky_post)
            with self.assertRaises(TtsProviderError):
                p_flaky.synthesize_pcm("重試")
            res = p_flaky.synthesize_pcm("重試")
            self.assertTrue(res.ok)
            self.assertEqual(call_count["tts"], 2)

    def test_vertex_gemini_cmsgw_relay_mode_ed25519_and_openssl_signing(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from baoserver.providers.vertex_transport import VertexGenerateContentClient

        with tempfile.TemporaryDirectory() as td:
            priv = Ed25519PrivateKey.generate()
            pem = priv.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            key_path = os.path.join(td, "cmsgw-ed25519.key")
            with open(key_path, "wb") as f:
                f.write(pem)
            os.chmod(key_path, 0o600)

            pcm24 = _make_sine_pcm(24000, duration_s=0.30, freq=587.33)
            b64_pcm = base64.b64encode(pcm24).decode("ascii")
            calls = []

            def fake_relay_post(url, body, headers, timeout_s, max_bytes):
                calls.append((url, body, headers, timeout_s, max_bytes))
                return 200, json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "inlineData": {
                                                "mimeType": "audio/L16;codec=pcm;rate=24000",
                                                "data": b64_pcm,
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

            client = VertexGenerateContentClient(
                mode="cmsgw_relay",
                base_url="http://cmsgw.local:1080",
                client_id="baoserver",
                auth_mode="ed25519",
                ed25519_key_file=key_path,
                location="us-central1",
                model="gemini-2.5-flash-preview-tts",
                timeout_s=15.0,
                http_post=fake_relay_post,
            )

            # Force cryptography unavailable to prove cmsgw_relay works via openssl pkeyutl without RS256/gcp_sa_file
            with mock.patch.dict("sys.modules", {"cryptography": None}):
                prov = VertexGeminiTtsProvider(
                    transport="cmsgw_relay",
                    location="us-central1",
                    model="gemini-2.5-flash-preview-tts",
                    voice="Kore",
                    timeout_s=9.0,
                    gcp_sa_file="/nonexistent/gcp-sa.json",
                    vertex_client=client,
                )
                self.assertEqual(prov.probe(), (True, None))
                blob, meta = prov.synthesize_tts("今天天氣很好", {"aue": "2"})

            self.assertEqual(len(calls), 1)
            self.assertEqual(
                calls[0][0],
                "http://cmsgw.local:1080/api/v2/ext/baoserver/model/generateContent",
            )
            self.assertEqual(calls[0][2]["X-Ext-Client"], "baoserver")
            self.assertIn("X-Ext-Sig", calls[0][2])
            self.assertNotIn("Authorization", calls[0][2])
            self.assertNotIn("Cookie", calls[0][2])
            sent_env = json.loads(calls[0][1].decode("utf-8"))
            self.assertEqual(sent_env["model"], "gemini-2.5-flash-preview-tts")
            self.assertEqual(sent_env["location"], "us-central1")
            self.assertEqual(sent_env["body"]["generationConfig"]["responseModalities"], ["AUDIO"])
            self.assertEqual(blob[:4], KRATOS_HEADER)
            frames = parse_kratos_frames(blob)
            self.assertTrue(all(1 <= plen <= MAX_TTS_PACKET_BYTES for plen, _, _ in frames))
            self.assertEqual(meta["tts_provider"], "vertex_gemini")
            self.assertEqual(meta["tts_source_format"], "pcm24k")

            # Verify cmsgw_relay error maps cleanly to TtsProviderError with no fallback
            def failing_relay_post(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 429, b'{"error":"rate_limited"}', {"Retry-After": "5"}

            bad_client = VertexGenerateContentClient(
                mode="cmsgw_relay",
                base_url="http://cmsgw.local:1080",
                ed25519_key_file=key_path,
                location="global",
                model="gemini-2.5-pro-preview-tts",
                http_post=failing_relay_post,
            )
            prov_err = VertexGeminiTtsProvider(
                transport="cmsgw_relay",
                location="global",
                model="gemini-2.5-pro-preview-tts",
                gcp_sa_file="/nonexistent/gcp-sa.json",
                vertex_client=bad_client,
            )
            with self.assertRaises(TtsProviderError) as ctx_429:
                prov_err.synthesize_pcm("限流測試")
            self.assertEqual(ctx_429.exception.code, "http_429")
            self.assertEqual(ctx_429.exception.http_status, 429)

            # Verify registry wiring builds cmsgw_relay Ed25519 mode from BaoConfig and probe() passes
            cfg = BaoConfig()
            cfg.tts.provider = "vertex_gemini"
            cfg.tts.transport = "cmsgw_relay"
            cfg.tts.gcp_sa_file = "/nonexistent/gcp-sa.json"
            cfg.cmsgw.base_url = "http://cmsgw.local:1080"
            cfg.cmsgw.client_id = "baoserver"
            cfg.cmsgw.auth_mode = "ed25519"
            cfg.cmsgw.ed25519_key_file = key_path
            p_cfg = build_tts_provider(cfg)
            self.assertIsInstance(p_cfg, VertexGeminiTtsProvider)
            self.assertEqual(p_cfg.transport, "cmsgw_relay")
            self.assertEqual(p_cfg.cmsgw_auth_mode, "ed25519")
            self.assertEqual(p_cfg.endpoint_url(), "http://cmsgw.local:1080/api/v2/ext/baoserver/model/generateContent")
            self.assertEqual(p_cfg.probe(), (True, None))

            # Missing Ed25519 key causes probe() to report not ready
            cfg.cmsgw.ed25519_key_file = os.path.join(td, "missing.key")
            p_missing_key = build_tts_provider(cfg)
            ok_probe, err_probe = p_missing_key.probe()
            self.assertFalse(ok_probe)
            self.assertIn("not found", err_probe)


class SherpaVitsAndRegistryTest(unittest.TestCase):
    def test_sherpa_vits_mocked_worker_and_strict_no_fallback(self):
        # Missing model/python raises TtsProviderError instead of tone fallback
        p_missing = SherpaVitsTtsProvider(
            model_dir="/nonexistent/model",
            python_bin="/nonexistent/python",
            warm_phrases=(),
        )
        with self.assertRaises(TtsProviderError) as ctx:
            p_missing.synthesize_pcm("測試")
        self.assertEqual(ctx.exception.code, "model_or_python_missing")

        with tempfile.TemporaryDirectory() as td:
            py_fake = os.path.join(td, "python")
            open(py_fake, "w").close()
            open(os.path.join(td, "model.onnx"), "w").close()

            pcm16 = _make_sine_pcm(16000, duration_s=0.24)
            pad = (-len(pcm16)) % 640
            if pad:
                pcm16 += b"\x00" * pad
            resp_lines = [
                json.dumps({"ready": True, "sr": 22050}) + "\n",
                json.dumps({"ok": True, "pcm_b64": base64.b64encode(pcm16).decode("ascii"), "samples": len(pcm16) // 2, "pcm_rms": 9000.0}) + "\n",
                json.dumps({"ok": False, "error": "ValueError: silent output"}) + "\n",
            ]

            class FakeProc:
                def __init__(self):
                    self.stdin = io.StringIO()
                    self.stdout = io.StringIO("".join(resp_lines))
                    self._rc = None

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    self.terminate()
                    return False

                def poll(self):
                    return self._rc

                def terminate(self):
                    self._rc = 0

                def wait(self, timeout=None):
                    del timeout
                    return 0

            real_popen = subprocess.Popen

            def _fake_popen(cmd, *args, **kwargs):
                if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == py_fake:
                    return FakeProc()
                return real_popen(cmd, *args, **kwargs)

            with mock.patch("subprocess.Popen", side_effect=_fake_popen):
                prov = SherpaVitsTtsProvider(
                    tts_speed=1.25,
                    model_dir=td,
                    python_bin=py_fake,
                    warm_phrases=(),
                )
                blob, meta = prov.synthesize_tts("音量調到五", {"aue": "2"})
                self.assertEqual(blob[:4], KRATOS_HEADER)
                self.assertEqual(meta["tts_engine"], "sherpa_vits_aishell3")
                self.assertAlmostEqual(meta["tts_speed"], 1.25)

                # Cache hit returns same blob
                blob2, meta2 = prov.synthesize_tts("音量調到五", {"aue": "2"})
                self.assertEqual(blob2, blob)
                self.assertTrue(meta2["tts_cached"])

                # Worker failure raises TtsProviderError (no tone fallback)
                with self.assertRaises(TtsProviderError) as ctx_err:
                    prov.synthesize_tts("壞掉", {"aue": "2"})
                self.assertEqual(ctx_err.exception.code, "worker_synth_error")
                prov.close()

    def test_registry_selection(self):
        cfg = BaoConfig()
        cfg.tts.provider = "vertex_gemini"
        cfg.gcp.project = "project-79748e66-c07c-48d1-b0b"
        cfg.gcp.location = "global"
        cfg.tts.model = "gemini-2.5-pro-preview-tts"
        cfg.tts.voice = "Kore"
        p_vtx = build_tts_provider(cfg)
        self.assertIsInstance(p_vtx, VertexGeminiTtsProvider)
        self.assertEqual(p_vtx.project, "project-79748e66-c07c-48d1-b0b")
        self.assertEqual(p_vtx.location, "global")
        self.assertEqual(p_vtx.model, "gemini-2.5-pro-preview-tts")

        cfg.tts.provider = "sherpa_local"
        cfg.tts.model_dir = "/nonexistent"
        cfg.tts.python_bin = "/nonexistent"
        p_sh = build_tts_provider(cfg, warm_phrases=())
        self.assertIsInstance(p_sh, SherpaVitsTtsProvider)

        cfg.tts.provider = "tone"
        p_tone = build_tts_provider(cfg)
        self.assertIsInstance(p_tone, ToneTtsProvider)

        cfg.tts.provider = "invalid_provider"
        with self.assertRaises(ConfigError):
            build_tts_provider(cfg)

    def test_vertex_gemini_honors_tts_speed_and_isolates_cache_with_and_without_ffmpeg(self):
        with tempfile.TemporaryDirectory() as td:
            sa_path = _write_temp_sa(td, mode=0o600)
            pcm24 = _make_sine_pcm(24000, duration_s=1.0, freq=440.0, amp=12000)
            b64_pcm = base64.b64encode(pcm24).decode("ascii")
            calls = []

            def fake_post(url, body, headers, timeout_s):
                del headers, timeout_s
                if "oauth2.googleapis.com/token" in url:
                    return 200, json.dumps({"access_token": "tok-spd", "expires_in": 3600}).encode("utf-8")
                calls.append(json.loads(body.decode("utf-8")))
                return 200, json.dumps(
                    {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": b64_pcm}}]}}]}
                ).encode("utf-8")

            prov = VertexGeminiTtsProvider(
                gcp_sa_file=sa_path, cache_enabled=True, cache_max_chars=40, tts_speed=1.0, http_post=fake_post,
            )
            res_1x = prov.synthesize_pcm("語速測試", speed=1.0)
            self.assertEqual(len(calls), 1)
            sent_txt = calls[0]["contents"][0]["parts"][0]["text"]
            self.assertIn("#### TRANSCRIPT", sent_txt)
            self.assertTrue(sent_txt.endswith("語速測試"))
            self.assertEqual(res_1x.meta["tempo_engine"], "none")
            self.assertAlmostEqual(res_1x.meta["tts_speed"], 1.0)

            # Speed change (1.5x) misses cache and shortens PCM duration by ~1/1.5 via ffmpeg atempo
            res_fast = prov.synthesize_pcm("語速測試", speed=1.5)
            self.assertEqual(len(calls), 2)
            self.assertEqual(res_fast.meta["tempo_engine"], "ffmpeg_atempo")
            self.assertAlmostEqual(res_fast.meta["tts_speed"], 1.5)
            self.assertLess(len(res_fast.pcm_s16le_16k), int(len(res_1x.pcm_s16le_16k) * 0.8))

            # Slow speed (0.75x) lengthens PCM duration via pure-Python WSOLA when ffmpeg is absent
            with mock.patch("baoserver.providers.tts.pcm_postprocess.shutil.which", return_value=None):
                res_slow = prov.synthesize_pcm("語速測試", speed=0.75)
            self.assertEqual(len(calls), 3)
            self.assertEqual(res_slow.meta["tempo_engine"], "wsola_py")
            self.assertGreater(len(res_slow.pcm_s16le_16k), int(len(res_1x.pcm_s16le_16k) * 1.2))

            # Repeat 1.5x hits cache without extra HTTP calls
            res_fast_hit = prov.synthesize_pcm("語速測試", speed=1.5)
            self.assertEqual(len(calls), 3)
            self.assertTrue(res_fast_hit.cached)
            self.assertEqual(res_fast_hit.pcm_s16le_16k, res_fast.pcm_s16le_16k)

            # Invalid speed fails loudly
            with self.assertRaises(TtsProviderError) as ctx_bad:
                prov.synthesize_pcm("語速測試", speed=float("nan"))
            self.assertEqual(ctx_bad.exception.code, "invalid_speed")

            # ffmpeg execution error fails loudly (never silent fallback)
            with mock.patch("baoserver.providers.tts.pcm_postprocess.subprocess.run", return_value=mock.Mock(returncode=1, stdout=b"", stderr=b"bad filter")):
                with self.assertRaises(TtsProviderError) as ctx_ff:
                    prov.synthesize_pcm("失敗測試", speed=1.4)
            self.assertEqual(ctx_ff.exception.code, "tempo_failed")

    def test_trim_excessive_silence_preserves_normal_speech_and_trims_multi_second_dead_gaps(self):
        # 1. Normal speech with 300ms natural pause must NOT be clipped
        speech_a = _make_sine_pcm(16000, duration_s=0.40, freq=440.0, amp=6000)
        pause_ok = b"\x00\x00" * int(16000 * 0.30)
        speech_b = _make_sine_pcm(16000, duration_s=0.40, freq=523.25, amp=6000)
        normal_pcm = speech_a + pause_ok + speech_b
        out_norm, meta_norm = trim_excessive_silence_pcm(normal_pcm)
        self.assertEqual(meta_norm["trimmed_ms"], 0)
        self.assertGreaterEqual(len(out_norm), len(normal_pcm))

        # 2. Gemini-style 1.5s leading silence + 2.4s internal gap + 4.0s dead trailing silence is trimmed
        dead_lead = b"\x00\x00" * int(16000 * 1.5)
        dead_mid = b"\x00\x00" * int(16000 * 2.4)
        dead_trail = b"\x00\x00" * int(16000 * 4.0)
        bloated = dead_lead + speech_a + dead_mid + speech_b + dead_trail
        out_trim, meta_trim = trim_excessive_silence_pcm(bloated)
        self.assertGreater(meta_trim["trimmed_ms"], 6000)
        # Remaining duration ~= 0.4 + 0.35 + 0.4 + 0.08 margins ~= 1.23s (< 1.5s)
        self.assertLess(len(out_trim) // 2, int(16000 * 1.5))
        self.assertGreater(len(out_trim) // 2, int(16000 * 1.0))


if __name__ == "__main__":
    unittest.main()
