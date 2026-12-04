"""Offline unit tests for baoserver.providers.vertex_transport (P3 + Wave 1A Ed25519)."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.providers.vertex_transport import (
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TIMEOUT_S,
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
    VertexTransportError,
    build_ed25519_signing_string,
    build_vertex_generate_content_url,
    is_gemini3_model,
    resolve_vertex_location,
)


def _write_token(directory: str, value: str = "cmsgw-test-token-123", mode: int = 0o600) -> str:
    path = os.path.join(directory, "cmsgw.token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


def _write_ed25519_key(directory: str, name: str = "cmsgw-ed25519.key", mode: int = 0o600):
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = os.path.join(directory, name)
    with open(path, "wb") as f:
        f.write(pem)
    os.chmod(path, mode)
    return path, priv, pub


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


class VertexTransportTest(unittest.TestCase):
    def test_wave1a_ed25519_envelope_signing_and_pubkey_verification(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, pub = _write_ed25519_key(td, mode=0o600)
            calls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                calls.append((url, body, headers, timeout_s, max_bytes))
                return (
                    200,
                    json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [
                                            {
                                                "functionCall": {
                                                    "name": "get_weather",
                                                    "args": {"location": "臺北市", "day_offset": 1},
                                                }
                                            }
                                        ],
                                    }
                                }
                            ]
                        }
                    ).encode("utf-8"),
                    {},
                )

            client = VertexGenerateContentClient(
                base_url="http://cmsgw.local:1080/",
                ed25519_key_file=key_path,
                location="global",
                model="gemini-3-flash-preview",
                headers={"X-Custom-Trace": "bao-trace", "Cookie": "session=forbidden"},
                http_post=fake_post,
                clock=lambda: 1733100123.9,
                nonce_fn=lambda: "nonce-fixed-001",
            )

            self.assertEqual(client.auth_mode, DEFAULT_AUTH_MODE)
            self.assertEqual(client.client_id, DEFAULT_CLIENT_ID)
            self.assertEqual(client.pinned_project, PINNED_GCP_PROJECT)
            self.assertEqual(client.timeout_s, 60.0)
            self.assertEqual(DEFAULT_TIMEOUT_S, 60.0)
            self.assertGreaterEqual(client.max_response_bytes, DEFAULT_MAX_RESPONSE_BYTES)
            self.assertEqual(client.probe(), (True, None))

            payload = {
                "contents": [{"role": "user", "parts": [{"text": "明天台北天氣"}]}],
                "tools": [
                    {
                        "functionDeclarations": [
                            {
                                "name": "get_weather",
                                "parameters": {"type": "object", "properties": {"location": {"type": "string"}}},
                            }
                        ]
                    }
                ],
                "generationConfig": {"responseModalities": ["AUDIO"]},
            }
            resp = client.generate_content(payload, headers={"Cookie": "override=forbidden"})
            self.assertEqual(resp["candidates"][0]["content"]["parts"][0]["functionCall"]["name"], "get_weather")

            self.assertEqual(len(calls), 1)
            url, raw_body, headers, timeout_s, max_bytes = calls[0]
            self.assertEqual(
                url,
                "http://cmsgw.local:1080/api/v2/ext/baoserver/model/generateContent",
            )
            self.assertEqual(timeout_s, 60.0)
            self.assertEqual(max_bytes, 16 * 1024 * 1024)
            self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(headers["X-Custom-Trace"], "bao-trace")
            self.assertNotIn("Authorization", headers)
            self.assertFalse(any(k.lower() == "cookie" for k in headers))

            # Verify exact Wave 1A JSON envelope
            envelope = json.loads(raw_body.decode("utf-8"))
            self.assertEqual(envelope["model"], "gemini-3-flash-preview")
            self.assertEqual(envelope["location"], "global")
            self.assertEqual(envelope["body"]["tools"][0]["functionDeclarations"][0]["name"], "get_weather")
            self.assertEqual(envelope["body"]["generationConfig"]["responseModalities"], ["AUDIO"])

            # Verify exact Ed25519 headers and public-key signature over canonical string
            self.assertEqual(headers["X-Ext-Client"], "baoserver")
            self.assertEqual(headers["X-Ext-Ts"], "1733100123")
            self.assertEqual(headers["X-Ext-Nonce"], "nonce-fixed-001")
            sig_hdr = headers["X-Ext-Sig"]
            self.assertNotIn("=", sig_hdr)
            sig_bytes = _b64url_decode(sig_hdr)
            self.assertEqual(len(sig_bytes), 64)

            expected_sha = hashlib.sha256(raw_body).hexdigest().lower()
            expected_canonical = (
                f"POST\n/api/v2/ext/baoserver/model/generateContent\n1733100123\nnonce-fixed-001\n{expected_sha}"
            ).encode("utf-8")
            self.assertEqual(
                build_ed25519_signing_string(
                    "POST",
                    urllib.parse.urlsplit(url).path,
                    "1733100123",
                    "nonce-fixed-001",
                    raw_body,
                ),
                expected_canonical,
            )
            # Raises InvalidSignature if anything mismatches
            pub.verify(sig_bytes, expected_canonical)

    def test_openssl_fallback_signing_and_pubkey_verification(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _priv, pub = _write_ed25519_key(td, mode=0o600)
            calls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                calls.append((url, body, headers, timeout_s, max_bytes))
                return 200, json.dumps({"candidates": []}).encode("utf-8"), {}

            # Force cryptography unavailable so VertexGenerateContentClient uses openssl pkeyutl
            with mock.patch.dict(
                "sys.modules",
                {
                    "cryptography": None,
                    "cryptography.hazmat": None,
                    "cryptography.hazmat.primitives": None,
                    "cryptography.hazmat.primitives.serialization": None,
                    "cryptography.hazmat.primitives.asymmetric": None,
                    "cryptography.hazmat.primitives.asymmetric.ed25519": None,
                },
            ):
                client = VertexGenerateContentClient(
                    base_url="http://127.0.0.1:1080",
                    client_id="bao-node-1",
                    ed25519_key_file=key_path,
                    location="us-central1",
                    model="gemini-2.5-flash-preview-tts",
                    http_post=fake_post,
                    clock=lambda: 1733100200.0,
                    nonce_fn=lambda: "ossl-nonce-1",
                )
                self.assertEqual(client.probe(), (True, None))
                client.generate_content({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]})

            self.assertEqual(len(calls), 1)
            url, raw_body, headers, _, _ = calls[0]
            self.assertEqual(url, "http://127.0.0.1:1080/api/v2/ext/bao-node-1/model/generateContent")
            self.assertEqual(headers["X-Ext-Client"], "bao-node-1")
            sig_bytes = _b64url_decode(headers["X-Ext-Sig"])
            self.assertEqual(len(sig_bytes), 64)
            canonical = build_ed25519_signing_string(
                "POST",
                "/api/v2/ext/bao-node-1/model/generateContent",
                "1733100200",
                "ossl-nonce-1",
                raw_body,
            )
            pub.verify(sig_bytes, canonical)

    def test_ed25519_key_permission_missing_and_invalid_type_guards(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "missing.key")
            c_missing = VertexGenerateContentClient(base_url="http://cmsgw.local:1080", ed25519_key_file=missing)
            with self.assertRaises(VertexTransportError) as ctx_miss:
                c_missing.generate_content({"contents": []})
            self.assertEqual(ctx_miss.exception.code, "key_missing")
            ok_miss, err_miss = c_missing.probe()
            self.assertFalse(ok_miss)
            self.assertIn("not found", err_miss)

            bad_perm, _, _ = _write_ed25519_key(td, name="badperm.key", mode=0o644)
            c_perm = VertexGenerateContentClient(base_url="http://cmsgw.local:1080", ed25519_key_file=bad_perm)
            with self.assertRaises(VertexTransportError) as ctx_perm:
                c_perm.generate_content({"contents": []})
            self.assertEqual(ctx_perm.exception.code, "key_permission")
            ok_perm, _ = c_perm.probe()
            self.assertFalse(ok_perm)

            # Non-Ed25519 key (RSA) must be rejected cleanly
            rsa_path = os.path.join(td, "rsa.key")
            rsa_pem = rsa.generate_private_key(65537, 2048).private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            with open(rsa_path, "wb") as f:
                f.write(rsa_pem)
            os.chmod(rsa_path, 0o600)
            c_rsa = VertexGenerateContentClient(base_url="http://cmsgw.local:1080", ed25519_key_file=rsa_path)
            with self.assertRaises(VertexTransportError) as ctx_rsa:
                c_rsa.generate_content({"contents": []})
            self.assertEqual(ctx_rsa.exception.code, "key_invalid")

    def test_retry_after_429_parsing_and_custom_endpoint_template(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _, _ = _write_ed25519_key(td, mode=0o600)

            def fake_post_429_secs(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 429, b'{"error":"EXT_QUOTA_EXCEEDED"}', {"Retry-After": "17"}

            c1 = VertexGenerateContentClient(
                base_url="http://cmsgw.local:1080",
                ed25519_key_file=key_path,
                http_post=fake_post_429_secs,
            )
            with self.assertRaises(VertexTransportError) as ctx1:
                c1.generate_content({"contents": []})
            self.assertEqual(ctx1.exception.code, "http_429")
            self.assertEqual(ctx1.exception.http_status, 429)
            self.assertEqual(ctx1.exception.retry_after, 17.0)
            self.assertIn("retry_after=17.0", str(ctx1.exception))

            # HTTP-date Retry-After parsing
            now_ts = 1733100000.0
            future_http_date = datetime.fromtimestamp(now_ts + 45.0, tz=timezone.utc).strftime(
                "%a, %d %b %Y %H:%M:%S GMT"
            )

            def fake_post_429_date(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 429, b'{"error":"rate_limited"}', {"retry-after": future_http_date}

            c2 = VertexGenerateContentClient(
                base_url="http://cmsgw.local:1080",
                endpoint_template="{base_url}/custom/{client_id}/{location}/{model}",
                ed25519_key_file=key_path,
                location="us-central1",
                model="gemini-2.5-pro-preview-tts",
                http_post=fake_post_429_date,
                clock=lambda: now_ts,
            )
            self.assertEqual(
                c2.endpoint_url(),
                "http://cmsgw.local:1080/custom/baoserver/us-central1/gemini-2.5-pro-preview-tts",
            )
            with self.assertRaises(VertexTransportError) as ctx2:
                c2.generate_content({"contents": []})
            self.assertEqual(ctx2.exception.http_status, 429)
            self.assertEqual(ctx2.exception.retry_after, 45.0)

    def test_optional_bearer_mode_redaction_and_guards(self):
        with tempfile.TemporaryDirectory() as td:
            tok_val = "secret-bearer-xyz-999"
            tok_path = _write_token(td, tok_val, mode=0o600)

            calls = []

            def fake_post_ok(url, body, headers, timeout_s, max_bytes):
                calls.append((url, body, headers, timeout_s, max_bytes))
                return 200, json.dumps({"candidates": []}).encode("utf-8")

            c_ok = VertexGenerateContentClient(
                base_url="https://cmsgw.local:8443",
                auth_mode="bearer",
                token_file=tok_path,
                http_post=fake_post_ok,
            )
            c_ok.generate_content({"contents": []}, location="us-central1", model="gemini-3.1-pro-preview")
            self.assertEqual(calls[0][2]["Authorization"], f"Bearer {tok_val}")
            sent = json.loads(calls[0][1].decode("utf-8"))
            self.assertEqual(sent["location"], "global")
            self.assertEqual(sent["model"], "gemini-3.1-pro-preview")
            self.assertEqual(sent["body"], {"contents": []})

            # Non-Gemini-3 models (e.g. Gemini 2.5 TTS) keep configured regional location
            c_ok.generate_content({"contents": []}, location="us-central1", model="gemini-2.5-flash-preview-tts")
            sent_tts = json.loads(calls[1][1].decode("utf-8"))
            self.assertEqual(sent_tts["location"], "us-central1")
            self.assertEqual(sent_tts["model"], "gemini-2.5-flash-preview-tts")

            def fake_post_reflect(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 401, f"rejected token {tok_val}".encode("utf-8")

            c_err = VertexGenerateContentClient(
                base_url="https://cmsgw.local",
                auth_mode="bearer",
                token_file=tok_path,
                http_post=fake_post_reflect,
            )
            with self.assertRaises(VertexTransportError) as ctx_err:
                c_err.generate_content({"contents": []})
            self.assertEqual(ctx_err.exception.code, "http_401")
            self.assertNotIn(tok_val, str(ctx_err.exception))
            self.assertIn("<REDACTED>", str(ctx_err.exception))

            bad_perm = _write_token(td, "secret-token", mode=0o644)
            c_perm = VertexGenerateContentClient(
                base_url="https://cmsgw.local",
                auth_mode="bearer",
                token_file=bad_perm,
            )
            with self.assertRaises(VertexTransportError) as ctx2:
                c_perm.generate_content({"contents": []})
            self.assertEqual(ctx2.exception.code, "token_permission")

    def test_d13_pinned_project_forbidden_models_and_response_cap(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _, _ = _write_ed25519_key(td, mode=0o600)
            with self.assertRaises(VertexTransportError) as ctx_proj:
                VertexGenerateContentClient(
                    base_url="http://cmsgw.local:1080",
                    ed25519_key_file=key_path,
                    project="gen-lang-client-0837410581",
                )
            self.assertEqual(ctx_proj.exception.code, "project_not_pinned")

            for bad_model in ("gemini-2.5-flash", "gemini-2.5-pro"):
                with self.assertRaises(VertexTransportError) as ctx_mod:
                    VertexGenerateContentClient(
                        base_url="http://cmsgw.local:1080",
                        ed25519_key_file=key_path,
                        model=bad_model,
                    )
                self.assertEqual(ctx_mod.exception.code, "forbidden_model")

            with self.assertRaises(VertexTransportError) as ctx_loc:
                VertexGenerateContentClient(
                    base_url="http://cmsgw.local:1080",
                    ed25519_key_file=key_path,
                    location="asia-east1",
                )
            self.assertEqual(ctx_loc.exception.code, "unsupported_location")

            with self.assertRaises(VertexTransportError) as ctx_cap:
                VertexGenerateContentClient(
                    base_url="http://cmsgw.local:1080",
                    ed25519_key_file=key_path,
                    max_response_bytes=1024,
                )
            self.assertEqual(ctx_cap.exception.code, "invalid_config")

            large_b64 = base64.b64encode(b"\x01" * (16 * 1024 * 1024 + 512)).decode("ascii")
            oversized_body = json.dumps({"data": large_b64}).encode("utf-8")

            c_cap = VertexGenerateContentClient(
                base_url="http://cmsgw.local:1080",
                ed25519_key_file=key_path,
                max_response_bytes=16 * 1024 * 1024,
                http_post=lambda u, b, h, t, m: (200, oversized_body),
            )
            with self.assertRaises(VertexTransportError) as ctx_big:
                c_cap.generate_content({"contents": []})
            self.assertEqual(ctx_big.exception.code, "response_too_large")

    def test_default_urllib_stream_cap_and_timeout_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            key_path, _, _ = _write_ed25519_key(td, mode=0o600)

            class FakeResp:
                status = 200
                headers = {"Content-Length": str(20 * 1024 * 1024)}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, n=-1):
                    del n
                    return b""

            client = VertexGenerateContentClient(
                base_url="http://cmsgw.local:1080",
                ed25519_key_file=key_path,
                max_response_bytes=16 * 1024 * 1024,
            )
            with mock.patch("urllib.request.urlopen", return_value=FakeResp()):
                with self.assertRaises(VertexTransportError) as ctx_cl:
                    client.generate_content({"contents": []})
                self.assertEqual(ctx_cl.exception.code, "response_too_large")

            with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError(TimeoutError("timed out"))):
                with self.assertRaises(VertexTransportError) as ctx_to:
                    client.generate_content({"contents": []})
                self.assertEqual(ctx_to.exception.code, "timeout")

    def test_gemini3_resolves_global_while_regional_models_keep_location(self):
        self.assertTrue(is_gemini3_model("gemini-3-flash-preview"))
        self.assertTrue(is_gemini3_model("gemini-3.1-pro-preview"))
        self.assertFalse(is_gemini3_model("gemini-2.5-flash-preview-tts"))

        self.assertEqual(resolve_vertex_location("gemini-3-flash-preview", "us-central1"), "global")
        self.assertEqual(resolve_vertex_location("gemini-3.1-pro-preview", "us-central1"), "global")
        self.assertEqual(resolve_vertex_location("gemini-2.5-flash-preview-tts", "us-central1"), "us-central1")

        url_g3, loc_g3 = build_vertex_generate_content_url("proj-1", "gemini-3-flash-preview", "us-central1")
        self.assertEqual(loc_g3, "global")
        self.assertEqual(
            url_g3,
            "https://aiplatform.googleapis.com/v1beta1/projects/proj-1/locations/global/publishers/google/models/gemini-3-flash-preview:generateContent",
        )
        url_tts, loc_tts = build_vertex_generate_content_url("proj-1", "gemini-2.5-flash-preview-tts", "us-central1")
        self.assertEqual(loc_tts, "us-central1")
        self.assertEqual(
            url_tts,
            "https://us-central1-aiplatform.googleapis.com/v1beta1/projects/proj-1/locations/us-central1/publishers/google/models/gemini-2.5-flash-preview-tts:generateContent",
        )


if __name__ == "__main__":
    unittest.main()
