"""100% offline unit tests for baoserver.providers.stt.openai_whisper."""
from __future__ import annotations

import io
import json
import logging
import os
import struct
import tempfile
import unittest
import wave

from baoserver.providers.stt import (
    BaseSttProvider,
    OpenAiWhisperSttProvider,
    SttProviderError,
    SttResult,
    pcm16_to_wav_bytes,
)


def _write_token(directory: str, value: str = "bao-stt-secret-token-xyz", mode: int = 0o640) -> str:
    path = os.path.join(directory, "rainpc-stt.token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def _make_pcm16(duration_ms: int = 200, sample_rate: int = 16000) -> bytes:
    n_samples = (sample_rate * duration_ms) // 1000
    samples = [((i * 137) % 4000) - 2000 for i in range(n_samples)]
    return struct.pack(f"<{n_samples}h", *samples)


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, str, bytes]]]:
    assert content_type.startswith("multipart/form-data; boundary=")
    boundary = content_type.split("boundary=", 1)[1].encode("ascii")
    delim = b"--" + boundary
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, str, bytes]] = {}
    chunks = body.split(delim)
    for part in chunks[1:-1]:
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        hdr_blob, _, payload = part.partition(b"\r\n\r\n")
        headers_text = hdr_blob.decode("utf-8")
        disp_line = next(ln for ln in headers_text.splitlines() if ln.lower().startswith("content-disposition:"))
        name = disp_line.split('name="', 1)[1].split('"', 1)[0]
        if 'filename="' in disp_line:
            filename = disp_line.split('filename="', 1)[1].split('"', 1)[0]
            ct_line = next((ln for ln in headers_text.splitlines() if ln.lower().startswith("content-type:")), "")
            part_ct = ct_line.split(":", 1)[1].strip() if ct_line else ""
            files[name] = (filename, part_ct, payload)
        else:
            fields[name] = payload.decode("utf-8")
    return fields, files


class OpenAiWhisperSttTest(unittest.TestCase):
    def test_pcm16_to_wav_and_multipart_verbose_json(self):
        pcm = _make_pcm16(duration_ms=250, sample_rate=16000)
        wav_bytes = pcm16_to_wav_bytes(pcm)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.readframes(wf.getnframes()), pcm)

        with tempfile.TemporaryDirectory() as td:
            tok_val = "stt-bearer-secret-987654"
            tok_path = _write_token(td, tok_val, mode=0o640)
            calls = []

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                calls.append((method, url, body, headers, timeout_s, max_bytes))
                return (
                    200,
                    json.dumps(
                        {
                            "text": "明天台北天氣如何",
                            "language": "zh",
                            "duration": 0.25,
                            "processing_s": 0.142,
                            "segments": [{"id": 0, "start": 0.0, "end": 0.25, "text": "明天台北天氣如何"}],
                        },
                        ensure_ascii=False,
                    ).encode("utf-8"),
                    {"Content-Type": "application/json"},
                )

            prov = OpenAiWhisperSttProvider(
                token_file=tok_path,
                prompt="台灣繁體中文語音指令",
                temperature=0.0,
                http_request=fake_http,
            )
            self.assertIsInstance(prov, BaseSttProvider)
            with self.assertLogs("baoserver.providers.stt.openai_whisper", level=logging.INFO) as cm:
                res = prov.transcribe_pcm(pcm)

            self.assertIsInstance(res, SttResult)
            self.assertEqual(res.text, "明天台北天氣如何")
            self.assertEqual(res.language, "zh")
            self.assertEqual(res.audio_ms, 250)
            self.assertEqual(res.processing_s, 0.142)
            self.assertEqual(res.transcript_len, 8)
            self.assertEqual(res.provider, "openai_whisper")
            self.assertEqual(res.model, "MediaTek-Research/Breeze-ASR-25")
            self.assertGreaterEqual(res.stt_ms, 0.0)
            self.assertEqual(len(res.segments or []), 1)

            log_joined = "\n".join(cm.output)
            self.assertNotIn("明天台北天氣如何", log_joined)
            self.assertNotIn(tok_val, log_joined)
            self.assertIn("transcript_len=8", log_joined)

            self.assertEqual(len(calls), 1)
            method, url, body, headers, timeout_s, max_bytes = calls[0]
            self.assertEqual(method, "POST")
            self.assertEqual(url, "http://127.0.0.1:8201/v1/audio/transcriptions")
            self.assertEqual(headers["Authorization"], f"Bearer {tok_val}")
            self.assertEqual(timeout_s, 15.0)
            self.assertEqual(max_bytes, 2 * 1024 * 1024)

            fields, files = _parse_multipart(headers["Content-Type"], body)
            self.assertEqual(fields["model"], "MediaTek-Research/Breeze-ASR-25")
            self.assertEqual(fields["language"], "zh")
            self.assertEqual(fields["response_format"], "verbose_json")
            self.assertEqual(fields["temperature"], "0.0")
            self.assertEqual(fields["prompt"], "台灣繁體中文語音指令")
            self.assertEqual(files["file"][0], "utterance.wav")
            self.assertEqual(files["file"][1], "audio/wav")
            self.assertEqual(files["file"][2], wav_bytes)

    def test_json_and_text_formats_and_preencoded_audio(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = _write_token(td, "tok-fmt-123", mode=0o640)
            seen = []

            def fake_http(method, url, body, headers, timeout_s, max_bytes):
                seen.append((method, url, body, headers))
                fields, files = _parse_multipart(headers["Content-Type"], body)
                if fields["response_format"] == "json":
                    return 200, json.dumps({"text": "打開藍牙"}).encode("utf-8"), {}
                return 200, "關閉藍牙\n".encode("utf-8"), {}

            prov = OpenAiWhisperSttProvider(
                token_file=tok_path,
                model="breeze-asr-25",
                http_request=fake_http,
            )

            res_json = prov.transcribe_audio(
                b"OggS-fake-opus-payload",
                filename="clip.ogg",
                content_type="audio/ogg",
                audio_ms=420,
                response_format="json",
            )
            self.assertEqual(res_json.text, "打開藍牙")
            self.assertEqual(res_json.audio_ms, 420)
            self.assertIsNone(res_json.processing_s)
            _, files_0 = _parse_multipart(seen[0][3]["Content-Type"], seen[0][2])
            self.assertEqual(files_0["file"], ("clip.ogg", "audio/ogg", b"OggS-fake-opus-payload"))

            res_text = prov.transcribe_pcm(_make_pcm16(duration_ms=100), response_format="text")
            self.assertEqual(res_text.text, "關閉藍牙")
            self.assertEqual(res_text.audio_ms, 100)
            self.assertIsNone(res_text.processing_s)

    def test_http_errors_503_401_415_timeout_redaction_no_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            tok_val = "secret-bearer-token-redact-me"
            tok_path = _write_token(td, tok_val, mode=0o640)
            pcm = _make_pcm16(120)

            # 503 VRAM arbiter with Retry-After
            prov_503 = OpenAiWhisperSttProvider(
                token_file=tok_path,
                http_request=lambda m, u, b, h, t, mx: (
                    503,
                    json.dumps({"error": {"code": "vram_insufficient", "message": "GPU busy"}}).encode("utf-8"),
                    {"Retry-After": "30"},
                ),
            )
            with self.assertRaises(SttProviderError) as ctx_503:
                prov_503.transcribe_pcm(pcm)
            self.assertEqual(ctx_503.exception.code, "vram_insufficient")
            self.assertEqual(ctx_503.exception.http_status, 503)
            self.assertEqual(ctx_503.exception.retry_after, 30.0)
            self.assertIn("retry_after=30.0", str(ctx_503.exception))

            # 401 unauthorized + token redaction in error message
            prov_401 = OpenAiWhisperSttProvider(
                token_file=tok_path,
                http_request=lambda m, u, b, h, t, mx: (
                    401,
                    json.dumps(
                        {"error": {"code": "unauthorized", "message": f"bad token {tok_val} / Bearer {tok_val}"}}
                    ).encode("utf-8"),
                    {"WWW-Authenticate": "Bearer"},
                ),
            )
            with self.assertRaises(SttProviderError) as ctx_401:
                prov_401.transcribe_pcm(pcm)
            self.assertEqual(ctx_401.exception.code, "unauthorized")
            self.assertEqual(ctx_401.exception.http_status, 401)
            self.assertNotIn(tok_val, str(ctx_401.exception))
            self.assertIn("<REDACTED>", str(ctx_401.exception))

            # 415 unsupported audio
            prov_415 = OpenAiWhisperSttProvider(
                token_file=tok_path,
                http_request=lambda m, u, b, h, t, mx: (
                    415,
                    b'{"detail":"ffmpeg failed to decode"}',
                    {},
                ),
            )
            with self.assertRaises(SttProviderError) as ctx_415:
                prov_415.transcribe_audio(b"bad-bytes", filename="bad.bin", content_type="application/octet-stream")
            self.assertEqual(ctx_415.exception.code, "unsupported_audio")
            self.assertEqual(ctx_415.exception.http_status, 415)

            # Timeout error with token redaction
            def raise_timeout(m, u, b, h, t, mx):
                raise SttProviderError("timeout", f"timed out using Bearer {tok_val}", provider="openai_whisper")

            prov_to = OpenAiWhisperSttProvider(token_file=tok_path, http_request=raise_timeout)
            with self.assertRaises(SttProviderError) as ctx_to:
                prov_to.transcribe_pcm(pcm)
            self.assertEqual(ctx_to.exception.code, "timeout")
            self.assertNotIn(tok_val, str(ctx_to.exception))
            self.assertIn("<REDACTED>", str(ctx_to.exception))

            # Oversized response + malformed JSON
            prov_big = OpenAiWhisperSttProvider(
                token_file=tok_path,
                max_response_bytes=64,
                http_request=lambda m, u, b, h, t, mx: (200, b"x" * 65, {}),
            )
            with self.assertRaises(SttProviderError) as ctx_big:
                prov_big.transcribe_pcm(pcm)
            self.assertEqual(ctx_big.exception.code, "response_too_large")

            prov_bad_json = OpenAiWhisperSttProvider(
                token_file=tok_path,
                http_request=lambda m, u, b, h, t, mx: (200, b"{not-json", {}),
            )
            with self.assertRaises(SttProviderError) as ctx_bad:
                prov_bad_json.transcribe_pcm(pcm)
            self.assertEqual(ctx_bad.exception.code, "bad_payload")

    def test_secret_permission_guard_and_probe_readiness(self):
        with tempfile.TemporaryDirectory() as td:
            bad_tok = _write_token(td, "world-readable-tok", mode=0o644)
            prov_bad = OpenAiWhisperSttProvider(token_file=bad_tok)
            with self.assertRaises(SttProviderError) as ctx_perm:
                prov_bad.transcribe_pcm(_make_pcm16(100))
            self.assertEqual(ctx_perm.exception.code, "token_permission")
            ok_perm, msg_perm = prov_bad.probe()
            self.assertFalse(ok_perm)
            self.assertIn("world-accessible", msg_perm or "")

            missing_tok = os.path.join(td, "missing.token")
            prov_miss = OpenAiWhisperSttProvider(token_file=missing_tok)
            with self.assertRaises(SttProviderError) as ctx_miss:
                prov_miss.transcribe_pcm(_make_pcm16(100))
            self.assertEqual(ctx_miss.exception.code, "token_missing")

            good_tok = _write_token(td, "tok-good-0640", mode=0o640)
            probe_calls = []

            def ok_health(method, url, body, headers, timeout_s, max_bytes):
                probe_calls.append((method, url, headers))
                return 200, b'{"ok":true,"model":"MediaTek-Research/Breeze-ASR-25"}', {}

            prov_ok = OpenAiWhisperSttProvider(token_file=good_tok, http_request=ok_health)
            ok, err = prov_ok.probe()
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(probe_calls[0][0], "GET")
            self.assertEqual(probe_calls[0][1], "http://127.0.0.1:8201/healthz")
            self.assertEqual(probe_calls[0][2]["Authorization"], "Bearer tok-good-0640")

            prov_503 = OpenAiWhisperSttProvider(
                token_file=good_tok,
                http_request=lambda m, u, b, h, t, mx: (
                    503,
                    b'{"error":{"code":"vram_insufficient"}}',
                    {"Retry-After": "30"},
                ),
            )
            ok_503, err_503 = prov_503.probe()
            self.assertFalse(ok_503)
            self.assertIn("vram_insufficient", err_503 or "")
            self.assertIn("retry_after=30.0", err_503 or "")

            def raise_conn(m, u, b, h, t, mx):
                raise SttProviderError("connection_refused", "connection refused", provider="openai_whisper")

            prov_down = OpenAiWhisperSttProvider(token_file=good_tok, http_request=raise_conn)
            ok_down, err_down = prov_down.probe()
            self.assertFalse(ok_down)
            self.assertIn("connection_refused", err_down or "")


if __name__ == "__main__":
    unittest.main()
