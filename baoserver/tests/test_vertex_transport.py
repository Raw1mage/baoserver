"""Offline unit tests for baoserver.providers.vertex_transport (P3)."""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

from baoserver.providers.vertex_transport import (
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TIMEOUT_S,
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
    VertexTransportError,
)


def _write_token(directory: str, value: str = "cmsgw-test-token-123", mode: int = 0o600) -> str:
    path = os.path.join(directory, "cmsgw.token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(path, mode)
    return path


class VertexTransportTest(unittest.TestCase):
    def test_cmsgw_relay_generate_content_passthrough_tools_and_audio(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = _write_token(td, "tok-relay-secret-abc")
            calls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                calls.append((url, body, headers, timeout_s, max_bytes))
                return 200, json.dumps(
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
                ).encode("utf-8")

            client = VertexGenerateContentClient(
                base_url="https://cmsgw.local:8443/",
                token_file=tok_path,
                location="global",
                model="gemini-3-flash-preview",
                headers={"X-Client-Id": "baoserver-test"},
                http_post=fake_post,
            )

            self.assertEqual(client.pinned_project, PINNED_GCP_PROJECT)
            self.assertEqual(client.timeout_s, DEFAULT_TIMEOUT_S)
            self.assertGreaterEqual(client.max_response_bytes, DEFAULT_MAX_RESPONSE_BYTES)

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
            resp = client.generate_content(payload)
            self.assertEqual(resp["candidates"][0]["content"]["parts"][0]["functionCall"]["name"], "get_weather")

            self.assertEqual(len(calls), 1)
            url, body, headers, timeout_s, max_bytes = calls[0]
            self.assertEqual(
                url,
                "https://cmsgw.local:8443/v1/vertex/locations/global/models/gemini-3-flash-preview:generateContent",
            )
            self.assertEqual(headers["Authorization"], "Bearer tok-relay-secret-abc")
            self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(headers["X-Client-Id"], "baoserver-test")
            self.assertEqual(timeout_s, 30.0)
            self.assertEqual(max_bytes, 16 * 1024 * 1024)
            sent = json.loads(body.decode("utf-8"))
            self.assertEqual(sent["tools"][0]["functionDeclarations"][0]["name"], "get_weather")
            self.assertEqual(sent["generationConfig"]["responseModalities"], ["AUDIO"])

    def test_selectable_locations_models_and_custom_endpoint_template(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = _write_token(td)
            seen_urls = []

            def fake_post(url, body, headers, timeout_s, max_bytes):
                del body, headers, timeout_s, max_bytes
                seen_urls.append(url)
                return 200, json.dumps({"candidates": []}).encode("utf-8")

            client = VertexGenerateContentClient(
                base_url="https://gw.internal/relay",
                endpoint_template="{base_url}/relay/projects/{project}/locations/{location}/models/{model}",
                token_file=tok_path,
                location="us-central1",
                model="gemini-2.5-flash-preview-tts",
                timeout_s=12.5,
                max_response_bytes=20 * 1024 * 1024,
                http_post=fake_post,
            )

            client.generate_content({"contents": []}, location="global", model="gemini-3.1-pro-preview")
            client.generate_content({"contents": []}, location="us-central1", model="gemini-2.5-pro-preview-tts")
            self.assertEqual(
                seen_urls[0],
                f"https://gw.internal/relay/relay/projects/{PINNED_GCP_PROJECT}/locations/global/models/gemini-3.1-pro-preview",
            )
            self.assertEqual(
                seen_urls[1],
                f"https://gw.internal/relay/relay/projects/{PINNED_GCP_PROJECT}/locations/us-central1/models/gemini-2.5-pro-preview-tts",
            )

    def test_d13_pinned_project_and_forbidden_models(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = _write_token(td)
            with self.assertRaises(VertexTransportError) as ctx_proj:
                VertexGenerateContentClient(
                    base_url="https://cmsgw.local",
                    token_file=tok_path,
                    project="gen-lang-client-0837410581",
                )
            self.assertEqual(ctx_proj.exception.code, "project_not_pinned")

            for bad_model in ("gemini-2.5-flash", "gemini-2.5-pro"):
                with self.assertRaises(VertexTransportError) as ctx_mod:
                    VertexGenerateContentClient(
                        base_url="https://cmsgw.local",
                        token_file=tok_path,
                        model=bad_model,
                    )
                self.assertEqual(ctx_mod.exception.code, "forbidden_model")

            with self.assertRaises(VertexTransportError) as ctx_loc:
                VertexGenerateContentClient(
                    base_url="https://cmsgw.local",
                    token_file=tok_path,
                    location="asia-east1",
                )
            self.assertEqual(ctx_loc.exception.code, "unsupported_location")

            with self.assertRaises(VertexTransportError) as ctx_cap:
                VertexGenerateContentClient(
                    base_url="https://cmsgw.local",
                    token_file=tok_path,
                    max_response_bytes=1024,
                )
            self.assertEqual(ctx_cap.exception.code, "invalid_config")

    def test_token_file_permission_and_missing_guards(self):
        with tempfile.TemporaryDirectory() as td:
            missing = os.path.join(td, "missing.token")
            c_missing = VertexGenerateContentClient(base_url="https://cmsgw.local", token_file=missing)
            with self.assertRaises(VertexTransportError) as ctx1:
                c_missing.generate_content({"contents": []})
            self.assertEqual(ctx1.exception.code, "token_missing")

            bad_perm = _write_token(td, "secret-token", mode=0o644)
            c_perm = VertexGenerateContentClient(base_url="https://cmsgw.local", token_file=bad_perm)
            with self.assertRaises(VertexTransportError) as ctx2:
                c_perm.generate_content({"contents": []})
            self.assertEqual(ctx2.exception.code, "token_permission")

            empty_tok = _write_token(td, "", mode=0o600)
            c_empty = VertexGenerateContentClient(base_url="https://cmsgw.local", token_file=empty_tok)
            with self.assertRaises(VertexTransportError) as ctx3:
                c_empty.generate_content({"contents": []})
            self.assertEqual(ctx3.exception.code, "token_invalid")

    def test_http_error_token_redaction_and_response_cap_via_urllib(self):
        with tempfile.TemporaryDirectory() as td:
            tok_val = "secret-bearer-xyz-999"
            tok_path = _write_token(td, tok_val, mode=0o600)

            def fake_post_reflect(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 401, f"rejected token {tok_val}".encode("utf-8")

            c = VertexGenerateContentClient(
                base_url="https://cmsgw.local",
                token_file=tok_path,
                http_post=fake_post_reflect,
            )
            with self.assertRaises(VertexTransportError) as ctx_err:
                c.generate_content({"contents": []})
            self.assertEqual(ctx_err.exception.code, "http_401")
            self.assertEqual(ctx_err.exception.http_status, 401)
            self.assertNotIn(tok_val, str(ctx_err.exception))
            self.assertIn("<REDACTED>", str(ctx_err.exception))

            # Verify large response (> 16 MiB) succeeds when below custom cap and fails when over cap
            large_b64 = base64.b64encode(b"\x01" * (16 * 1024 * 1024 + 512)).decode("ascii")
            oversized_body = json.dumps({"data": large_b64}).encode("utf-8")

            def fake_post_oversized(url, body, headers, timeout_s, max_bytes):
                del url, body, headers, timeout_s, max_bytes
                return 200, oversized_body

            c_cap = VertexGenerateContentClient(
                base_url="https://cmsgw.local",
                token_file=tok_path,
                max_response_bytes=16 * 1024 * 1024,
                http_post=fake_post_oversized,
            )
            with self.assertRaises(VertexTransportError) as ctx_big:
                c_cap.generate_content({"contents": []})
            self.assertEqual(ctx_big.exception.code, "response_too_large")

            c_big_ok = VertexGenerateContentClient(
                base_url="https://cmsgw.local",
                token_file=tok_path,
                max_response_bytes=32 * 1024 * 1024,
                http_post=fake_post_oversized,
            )
            res = c_big_ok.generate_content({"contents": []})
            self.assertIn("data", res)

    def test_default_urllib_stream_cap_and_timeout_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = _write_token(td, "tok-urllib-1")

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
                base_url="https://cmsgw.local",
                token_file=tok_path,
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


if __name__ == "__main__":
    unittest.main()
