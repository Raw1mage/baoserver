"""Offline unit & HTTP tests for Web Portal 30-voice preview, routing status, BYOK UX & TTS BYOK."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import http.client
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import unittest
import wave

from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnStore
from baoserver.edge import h2tts, nlu
from baoserver.edge.http1 import Request
from baoserver.codec.kratos_opus import encode_kratos_opus
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.crypto import ByokCrypto, _validate_base_url
from baoserver.portal.db import PortalDatabase, PortalError, PortalQuotaError, PortalValidationError, run_migrations
from baoserver.portal.runtime import PortalRuntime, pcm16_to_audio_response
from baoserver.portal.settings import GEMINI_TTS_VOICES
from baoserver.portal.http_server import serve_portal
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.tts import ToneTtsProvider, VertexGeminiTtsProvider


@contextmanager
def _ScratchDir():
    cache_root = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    base = os.path.join(cache_root, "scratch", "baoserver-portal-ux-tests")
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = tempfile.mkdtemp(dir=base, prefix="case-")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _fake_pcm_b64(n_samples: int = 480) -> str:
    raw = struct.pack(f"<{n_samples}h", *[((i % 32) - 16) * 200 for i in range(n_samples)])
    return base64.b64encode(raw).decode("ascii")


def _fake_gemini_audio_payload(n_samples: int = 480) -> bytes:
    return json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "audio/L16;rate=24000",
                                    "data": _fake_pcm_b64(n_samples),
                                }
                            }
                        ]
                    }
                }
            ]
        }
    ).encode("utf-8")


def _make_cfg(tmp: str, *, legacy_single_device: bool = False) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.legacy_single_device = legacy_single_device
    cfg.portal.db_path = os.path.join(tmp, "portal.db")
    cfg.cmsgw.client_id = "baoserver"
    cfg.cmsgw.base_url = "https://cmsgw.example.internal"
    cfg.gcp.project = "project-host-test"
    cfg.tts.provider = "vertex_gemini"
    cfg.tts.transport = "cmsgw_relay"
    cfg.tts.model = "gemini-2.5-flash-preview-tts"
    cfg.tts.voice = "Kore"
    cfg.llm_direct.api = "vertex"
    cfg.llm_direct.model = "gemini-3-flash-preview"
    return cfg


def _login_session(router: PortalRouter, username: str, password: str) -> tuple[str, str]:
    r_page = router.handle("GET", "/portal/login")
    pre_csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_page.body.decode("utf-8")).group(1)
    pre_cookie = r_page.cookies[0].split(";", 1)[0]
    r_login = router.handle(
        "POST",
        "/api/portal/auth/login",
        {"Cookie": pre_cookie, "X-CSRF-Token": pre_csrf, "Content-Type": "application/json"},
        json.dumps({"username": username, "password": password}).encode("utf-8"),
    )
    assert r_login.status == 200, r_login.body.decode("utf-8", "replace")
    csrf = json.loads(r_login.body)["csrf_token"]
    cookie = r_login.cookies[0].split(";", 1)[0]
    return cookie, csrf


class _HostVertexTtsStub(VertexGeminiTtsProvider):
    """Stub host cmsgw TTS recording every synthesis invocation."""

    def __init__(self, *, http_post=None) -> None:
        super().__init__(
            transport="cmsgw_relay",
            cmsgw_base_url="https://cmsgw.example.internal",
            cache_enabled=False,
            http_post=http_post,
        )
        self.host_calls: list[dict] = []

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
        byok_api_key: str | None = None,
        byok_base_url: str | None = None,
    ):
        if byok_api_key:
            return super().synthesize_pcm(
                text,
                voice=voice,
                speed=speed,
                bypass_cache=bypass_cache,
                byok_api_key=byok_api_key,
                byok_base_url=byok_base_url,
            )
        self.host_calls.append({"text": text, "voice": voice, "speed": speed})
        pcm = struct.pack("<320h", *[1200 if i % 2 == 0 else -1200 for i in range(320)])
        from baoserver.providers.tts.base import TtsResult

        return TtsResult(
            ok=True,
            pcm_s16le_16k=pcm,
            source_format="pcm16k",
            latency_ms=1.0,
            engine="vertex_gemini:stub-host",
            cached=False,
            meta={"voice": voice or "Kore", "tts_mode": "host_default"},
        )


class SchemaV3AndSsrfTest(unittest.TestCase):
    def test_v2_to_v3_migration_preserves_existing_credentials_and_decryption(self):
        with _ScratchDir() as tmp:
            db_path = os.path.join(tmp, "v2.db")
            master_key = secrets.token_bytes(32)
            crypto = ByokCrypto(master_key)
            secret_key = "sk-legacy-v2-secret-value-9999"
            nonce_b64, ct_b64 = crypto.encrypt_secret(
                user_id="u-owner",
                provider_id="openai",
                plaintext=secret_key,
            )

            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                INSERT INTO schema_migrations VALUES (1, '2026-12-02T10:00:00Z');
                INSERT INTO schema_migrations VALUES (2, '2026-12-03T02:00:00Z');
                CREATE TABLE users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    host_quota_entitled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    disabled_at TEXT NULL
                );
                INSERT INTO users VALUES ('u-owner', 'owner', '$scrypt$ln=14,r=8,p=1$AA$AA', 'owner', 1, '2026-12-02T10:00:00Z', NULL);
                CREATE TABLE provider_credentials (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                    provider_id TEXT NOT NULL,
                    base_url TEXT NOT NULL DEFAULT '',
                    key_masked TEXT NOT NULL,
                    nonce_b64 TEXT NOT NULL,
                    ciphertext_b64 TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, provider_id)
                );
                """
            )
            conn.execute(
                """
                INSERT INTO provider_credentials
                VALUES ('c-1', 'u-owner', 'openai', 'https://api.openai.com/v1', 'sk-l...9999', ?, ?, '2026-12-03T02:00:00Z', '2026-12-03T02:00:00Z')
                """,
                (nonce_b64, ct_b64),
            )
            conn.commit()
            conn.close()

            cfg = _make_cfg(tmp)
            cfg.portal.db_path = db_path
            rt = PortalRuntime(cfg, master_key=master_key)
            try:
                self.assertEqual(run_migrations(rt.db), 15)
                cols = {r["name"] for r in rt.db.fetchall("PRAGMA table_info(provider_credentials)")}
                self.assertIn("label", cols)
                self.assertIn("default_model", cols)
                uc_cols = {r["name"] for r in rt.db.fetchall("PRAGMA table_info(user_credentials)")}
                self.assertIn("slot_id", uc_cols)
                self.assertIn("provider_kind", uc_cols)
                masked = rt.credentials.list_masked_credentials("u-owner")
                self.assertEqual(len(masked), 1)
                self.assertIn(masked[0].label, ("", "openai"))
                self.assertEqual(masked[0].default_model, "")
                dec = rt.credentials.resolve_decrypted_credential(user_id="u-owner", preferred_provider_id="openai")
                self.assertIsNotNone(dec)
                self.assertEqual(dec.api_key, secret_key)
            finally:
                rt.close()

    def test_ssrf_guard_allows_homelab_lan_and_blocks_metadata_endpoints(self):
        self.assertEqual(
            _validate_base_url("openai_compat", "http://192.168.50.50:8080/v1/"),
            "http://192.168.50.50:8080/v1",
        )
        self.assertEqual(
            _validate_base_url("openai_compat", "http://10.200.0.12:11434/v1"),
            "http://10.200.0.12:11434/v1",
        )
        blocked = (
            "file:///etc/passwd",
            "ftp://example.com/v1",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::ffff:169.254.169.254]/v1",
            "http://[fd00:ec2::254]/latest",
            "http://metadata.google.internal/computeMetadata/v1/",
            "https://metadata.goog/computeMetadata/v1",
            "http://user:pass@192.168.51.10/v1",
        )
        for bad_url in blocked:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(PortalValidationError):
                    _validate_base_url("openai_compat", bad_url)


class VoicesPreviewAndRoutingHttpTest(unittest.TestCase):
    def test_settings_page_voices_catalog_csp_routing_and_preview_endpoint(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp)
            ai_calls: list[dict] = []

            def _fake_tts_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                ai_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode())})
                return 200, _fake_gemini_audio_payload()

            host_tts = _HostVertexTtsStub(http_post=_fake_tts_post)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), tts_provider=host_tts, tts_http_post=_fake_tts_post)
            router = PortalRouter(
                rt,
                tts_preview_limiter=SlidingWindowRateLimiter(max_attempts=3, window_s=60.0),
            )
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(
                    invite_code=inv["code"],
                    username="member1",
                    password="MemberPass!123",
                )
                rt.registry.bind_device("dev-owner-1", user_id=owner.user_id)
                rt.registry.bind_device("dev-member-1", user_id=member.user_id)

                ck_own, csrf_own = _login_session(router, "owner1", "OwnerPass!123")
                ck_mem, csrf_mem = _login_session(router, "member1", "MemberPass!123")

                # 1. Verify catalog completeness (exact 30 official voices + Kore default) & HTML rendering
                self.assertEqual(len(GEMINI_TTS_VOICES), 30)
                expected_30 = {
                    "Zephyr", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Aoede",
                    "Callirrhoe", "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba",
                    "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
                    "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
                    "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
                }
                self.assertEqual({v for v, _ in GEMINI_TTS_VOICES}, expected_30)
                self.assertEqual(GEMINI_TTS_VOICES[0][0], "Kore")

                # Serve via real HTTP to verify CSP header includes media-src 'self' blob:
                srv = serve_portal("127.0.0.1", 0, rt)
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5.0)
                    conn.request("GET", "/portal/settings", headers={"Cookie": ck_own})
                    resp = conn.getresponse()
                    html_txt = resp.read().decode("utf-8")
                    csp = resp.getheader("Content-Security-Policy") or ""
                    conn.close()
                finally:
                    srv.shutdown()
                    srv.server_close()

                self.assertIn("media-src 'self' blob:", csp)
                self.assertIn('id="tts_voice_select"', html_txt)
                self.assertIn('value="__custom__"', html_txt)
                self.assertIn('id="tts_voice_custom"', html_txt)
                self.assertIn('id="tts-preview-btn"', html_txt)
                self.assertIn('id="tts-preview-audio"', html_txt)
                r_info = router.handle("GET", "/portal/info", {"Cookie": ck_own})
                self.assertEqual(r_info.status, 200)
                self.assertIn('id="routing-card"', r_info.body.decode("utf-8"))
                self.assertNotIn('id="routing-card"', html_txt)
                self.assertIn('id="byok_curl_input"', html_txt)
                for voice_id in expected_30:
                    self.assertIn(f'value="{voice_id}"', html_txt)

                # 2. Routing summary defaults cleanly to zero_ai + sherpa_local until user binds slots
                r_own_set = router.handle(
                    "GET",
                    "/api/portal/devices/dev-owner-1/settings",
                    {"Cookie": ck_own},
                )
                self.assertEqual(r_own_set.status, 200)
                d_own = json.loads(r_own_set.body)
                self.assertEqual(d_own["routing"]["llm"]["source"], "zero_ai")
                self.assertEqual(d_own["routing"]["tts"]["source"], "sherpa_local")
                self.assertEqual(len(d_own["options"]["tts_voices"]), 30)

                r_mem_set = router.handle(
                    "GET",
                    "/api/portal/devices/dev-member-1/settings",
                    {"Cookie": ck_mem},
                )
                self.assertEqual(r_mem_set.status, 200)
                d_mem = json.loads(r_mem_set.body)
                self.assertEqual(d_mem["routing"]["llm"]["source"], "zero_ai")
                self.assertEqual(d_mem["routing"]["tts"]["source"], "sherpa_local")

                # 3. Member WITHOUT BYOK preview requesting cloud gemini_ai_studio fails closed 402 with 0 host calls
                r_mem_prev_denied = router.handle(
                    "POST",
                    "/api/portal/tts/preview",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"devid": "dev-member-1", "voice": "Aoede", "tts_provider": "gemini_ai_studio"}).encode("utf-8"),
                )
                self.assertEqual(r_mem_prev_denied.status, 402)
                self.assertEqual(json.loads(r_mem_prev_denied.body)["error"]["code"], "QUOTA_BYOK_REQUIRED")
                self.assertEqual(len(host_tts.host_calls), 0)

                # 4. Member saves gemini_ai_studio BYOK & binds TTS slot -> preview synthesizes RIFF WAV with 0 host calls
                byok_gem_key = "AIzaMemberVoicePreviewKey123456"
                r_put_gem = router.handle(
                    "PUT",
                    "/api/portal/credentials/gemini_ai_studio",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "api_key": byok_gem_key,
                            "label": "個人 AI Studio",
                            "default_model": "gemini-2.5-flash",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_put_gem.status, 200)
                gem_slot_id = json.loads(r_put_gem.body)["slot"]["slot_id"]
                r_bind_tts = router.handle(
                    "PATCH",
                    "/api/portal/devices/dev-member-1/settings",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"tts_provider": "slot", "tts_slot_id": gem_slot_id}).encode("utf-8"),
                )
                self.assertEqual(r_bind_tts.status, 200)

                r_mem_prev_ok = router.handle(
                    "POST",
                    "/api/portal/tts/preview",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"devid": "dev-member-1", "voice": "Puck", "text": "你好小豹"}).encode("utf-8"),
                )
                self.assertEqual(r_mem_prev_ok.status, 200, r_mem_prev_ok.body.decode("utf-8", "replace"))
                self.assertEqual(r_mem_prev_ok.content_type, "audio/wav")
                self.assertEqual(r_mem_prev_ok.headers.get("Cache-Control"), "no-store")
                self.assertTrue(r_mem_prev_ok.body.startswith(b"RIFF"))
                with wave.open(io.BytesIO(r_mem_prev_ok.body), "rb") as wf:
                    self.assertEqual(wf.getnchannels(), 1)
                    self.assertEqual(wf.getsampwidth(), 2)
                    self.assertEqual(wf.getframerate(), 16000)
                self.assertEqual(len(host_tts.host_calls), 0)
                self.assertEqual(len(ai_calls), 1)
                self.assertEqual(ai_calls[0]["headers"]["x-goog-api-key"], byok_gem_key)
                self.assertNotIn(byok_gem_key, ai_calls[0]["url"])
                self.assertEqual(
                    ai_calls[0]["body"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"],
                    "Puck",
                )

                # Text > 80 chars rejected cleanly + rate limit works
                r_too_long = router.handle(
                    "POST",
                    "/api/portal/tts/preview",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"devid": "dev-member-1", "text": "一" * 81}).encode("utf-8"),
                )
                self.assertEqual(r_too_long.status, 400)
                r_limit = router.handle(
                    "POST",
                    "/api/portal/tts/preview",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"devid": "dev-member-1", "voice": "Kore"}).encode("utf-8"),
                )
                self.assertEqual(r_limit.status, 429)

                # Verify pcm16_to_audio_response detects MP3 passthrough accurately and rejects Kratos Opus frames
                mp3_bytes, mp3_ct = pcm16_to_audio_response(b"ID3\x03\x00\x00\x00fake-mp3")
                self.assertEqual(mp3_ct, "audio/mpeg")
                self.assertTrue(mp3_bytes.startswith(b"ID3"))
                kratos_blob, _ = encode_kratos_opus(b"\x10\x00" * 320, 16000, 1)
                with self.assertRaises(PortalError) as k_err:
                    pcm16_to_audio_response(kratos_blob)
                self.assertEqual(k_err.exception.code, "TTS_PREVIEW_INVALID_PCM")

                # Verify slot_cmsgw_relay + unsaved tts_slot_id in /api/portal/tts/preview yields valid PCM16 WAV (NOT Kratos Opus white noise)
                r_put_cms = router.handle(
                    "POST",
                    "/api/portal/credentials/slots",
                    {"Cookie": ck_own, "X-CSRF-Token": csrf_own, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "provider_kind": "cmsgw_relay",
                            "label": "CMS Gateway TTS",
                            "base_url": "https://cmsgw.example.internal",
                            "client_id": "cli-tts",
                            "auth_mode": "bearer",
                            "account_mode": "gemini_cli_pool",
                            "bearer_token": "tok-cmsgw-preview-secret",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_put_cms.status, 201, r_put_cms.body.decode("utf-8", "replace"))
                cms_slot_id = json.loads(r_put_cms.body)["slot"]["slot_id"]
                r_cms_prev = router.handle(
                    "POST",
                    "/api/portal/tts/preview",
                    {"Cookie": ck_own, "X-CSRF-Token": csrf_own, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "devid": "dev-owner-1",
                            "voice": "Aoede",
                            "tts_provider": "slot",
                            "tts_slot_id": cms_slot_id,
                            "text": "測試中繼音訊",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_cms_prev.status, 200, r_cms_prev.body.decode("utf-8", "replace"))
                self.assertEqual(r_cms_prev.content_type, "audio/wav")
                self.assertTrue(r_cms_prev.body.startswith(b"RIFF"))
                with wave.open(io.BytesIO(r_cms_prev.body), "rb") as wf:
                    self.assertEqual((wf.getnchannels(), wf.getsampwidth(), wf.getframerate()), (1, 2, 16000))
                    frames = wf.readframes(wf.getnframes())
                    self.assertGreaterEqual(len(frames), 640)
                    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
                    zcr = sum(1 for i in range(1, len(samples)) if (samples[i] < 0) != (samples[i - 1] < 0)) / len(samples)
                    self.assertLess(zcr, 0.25, f"expected clean harmonic audio, got static noise zcr={zcr:.3f}")

                # 5. Legacy tts_provider normalization + custom voice + PATCH returns updated routing
                r_patch = router.handle(
                    "PATCH",
                    "/api/portal/devices/dev-member-1/settings",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"tts_voice": "custom_speaker_9", "tts_provider": "gemini_ai_studio"}).encode("utf-8"),
                )
                self.assertEqual(r_patch.status, 200)
                d_patch = json.loads(r_patch.body)
                self.assertEqual(d_patch["settings"]["tts_voice"], "custom_speaker_9")
                self.assertEqual(d_patch["settings"]["tts_provider"], "gemini_ai_studio")
                self.assertEqual(d_patch["routing"]["tts"]["source"], "byok_gemini_ai_studio")
                self.assertIn("個人 AI Studio", d_patch["routing"]["tts"]["account_label"])

                # Owner using legacy vertex_gemini normalizes to sherpa_local in v7
                r_own_norm = router.handle(
                    "PATCH",
                    "/api/portal/devices/dev-owner-1/settings",
                    {"Cookie": ck_own, "X-CSRF-Token": csrf_own, "Content-Type": "application/json"},
                    json.dumps({"tts_provider": "vertex_gemini"}).encode("utf-8"),
                )
                self.assertEqual(r_own_norm.status, 200)
                self.assertEqual(json.loads(r_own_norm.body)["settings"]["tts_provider"], "sherpa_local")
            finally:
                rt.close()


class ByokTestConnectionAndDefaultModelTest(unittest.TestCase):
    def test_test_connection_endpoint_redaction_fallback_and_default_model_e2e(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp)
            probe_calls: list[dict] = []

            def _fake_probe_http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
                probe_calls.append({"method": method, "url": url, "headers": dict(headers)})
                # Simulate /models 404 on openai_compat proxy -> falls back to POST /chat/completions
                if url.endswith("/models") and "compat.homelab.local" in url:
                    return 404, b"not found"
                if url.endswith("/chat/completions") and "compat.homelab.local" in url:
                    return 200, b'{"choices":[{"message":{"content":"ok"}}]}'
                # Simulate error echoing back secret -> must be redacted!
                if "badkey" in json.dumps(headers):
                    bad = headers.get("x-goog-api-key") or headers.get("Authorization", "").replace("Bearer ", "")
                    return 401, f"invalid token {bad}".encode("utf-8")
                return 200, b'{"models":[]}'

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), byok_http_fn=_fake_probe_http)
            router = PortalRouter(
                rt,
                cred_test_limiter=SlidingWindowRateLimiter(max_attempts=5, window_s=60.0),
            )
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(
                    invite_code=inv["code"],
                    username="member_byok",
                    password="MemberPass!123",
                )
                rt.registry.bind_device("dev-m2", user_id=member.user_id)
                ck_mem, csrf_mem = _login_session(router, "member_byok", "MemberPass!123")

                # 1. Test unsaved openai_compat probe (GET /models 404 -> POST /chat/completions 200)
                unsaved_key = "sk-unsaved-compat-123456"
                r_test_unsaved = router.handle(
                    "POST",
                    "/api/portal/credentials/test",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "provider_id": "openai_compat",
                            "base_url": "http://compat.homelab.local:8080/v1",
                            "api_key": unsaved_key,
                            "model": "qwen-2.5-72b",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_test_unsaved.status, 200)
                res1 = json.loads(r_test_unsaved.body)
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["status_code"], 200)
                self.assertEqual(res1["endpoint"], "http://compat.homelab.local:8080/v1/chat/completions")
                self.assertNotIn(unsaved_key, r_test_unsaved.body.decode("utf-8"))

                # 2. Test error redaction (upstream echoes key -> <REDACTED>)
                echo_key = "AIza-badkey-SecretMustNotLeak-9876"
                r_test_redacted = router.handle(
                    "POST",
                    "/api/portal/credentials/test",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"provider_id": "gemini_ai_studio", "api_key": echo_key}).encode("utf-8"),
                )
                self.assertEqual(r_test_redacted.status, 200)
                res_bad = json.loads(r_test_redacted.body)
                self.assertFalse(res_bad["ok"])
                self.assertEqual(res_bad["status_code"], 401)
                self.assertIn("<REDACTED>", res_bad["message"])
                self.assertNotIn(echo_key, r_test_redacted.body.decode("utf-8"))

                # 3. SSRF metadata target rejected on /credentials/test
                r_ssrf = router.handle(
                    "POST",
                    "/api/portal/credentials/test",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "provider_id": "openai_compat",
                            "base_url": "http://169.254.169.254/latest/meta-data",
                            "api_key": "sk-valid-shape-1234",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_ssrf.status, 400)

                # 4. Save credential with label + default_model and test saved key by provider_id only
                r_put = router.handle(
                    "PUT",
                    "/api/portal/credentials/openai_compat",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "api_key": unsaved_key,
                            "base_url": "http://compat.homelab.local:8080/v1",
                            "label": "書房 vLLM",
                            "default_model": "qwen-2.5-72b",
                        }
                    ).encode("utf-8"),
                )
                self.assertEqual(r_put.status, 200)
                cred_d = json.loads(r_put.body)["credential"]
                self.assertEqual(cred_d["label"], "書房 vLLM")
                self.assertEqual(cred_d["default_model"], "qwen-2.5-72b")

                r_test_saved = router.handle(
                    "POST",
                    "/api/portal/credentials/test",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"provider_id": "openai_compat"}).encode("utf-8"),
                )
                self.assertEqual(r_test_saved.status, 200)
                self.assertTrue(json.loads(r_test_saved.body)["ok"])

                # 5. Bind slot to dev-m2 without explicit llm_model -> uses BYOK credential default_model in routing AND LlmDirectAgent
                r_bind_oai = router.handle(
                    "PATCH",
                    "/api/portal/devices/dev-m2/settings",
                    {"Cookie": ck_mem, "X-CSRF-Token": csrf_mem, "Content-Type": "application/json"},
                    json.dumps({"llm_provider": "openai_compat", "llm_slot_id": cred_d["slot_id"]}).encode("utf-8"),
                )
                self.assertEqual(r_bind_oai.status, 200)
                r_get_set = router.handle("GET", "/api/portal/devices/dev-m2/settings", {"Cookie": ck_mem})
                routing_llm = json.loads(r_get_set.body)["routing"]["llm"]
                self.assertEqual(routing_llm["source"], "byok")
                self.assertEqual(routing_llm["model"], "qwen-2.5-72b")
                self.assertEqual(routing_llm["credential_label"], "書房 vLLM")

                oai_reqs: list[dict] = []

                def _fake_oai_chat(url, body, headers, timeout_s):
                    oai_reqs.append(json.loads(body.decode("utf-8")))
                    return 200, json.dumps({"choices": [{"message": {"role": "assistant", "content": "你好"}}]}).encode()

                orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.PORTAL)
                try:
                    agent = LlmDirectAgent(
                        api="vertex",
                        model="gemini-3-flash-preview",
                        openai_http_post=_fake_oai_chat,
                        weather_key_file=None,
                    )
                    nlu.configure(
                        agent=agent,
                        turn_store=TurnStore(),
                        conversation=ConversationManager(final_time_out_ms=12000, send_margin_ms=1200),
                        portal=rt,
                    )
                    nlu.dispatch_turn(sid="s-defm", source="h2asr", text="你好", device_id="dev-m2")
                    self.assertEqual(oai_reqs[-1]["model"], "qwen-2.5-72b")
                finally:
                    nlu.configure(
                        agent=orig_nlu[0],
                        turn_store=orig_nlu[1],
                        conversation=orig_nlu[2],
                        portal=orig_nlu[3],
                    )
            finally:
                rt.close()


class TtsByokH2TtsWiringTest(unittest.TestCase):
    def test_h2tts_enforces_d13_and_routes_byok_gemini_ai_studio(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp)
            ai_tts_calls: list[dict] = []

            def _fake_ai_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                ai_tts_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode("utf-8"))})
                return 200, _fake_gemini_audio_payload()

            host_tts = _HostVertexTtsStub(http_post=_fake_ai_post)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), tts_provider=host_tts, tts_http_post=_fake_ai_post)
            orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(
                    invite_code=inv["code"],
                    username="member_tts",
                    password="MemberPass!123",
                )
                rt.registry.bind_device("dev-owner-tts", user_id=owner.user_id)
                rt.registry.bind_device("dev-member-tts", user_id=member.user_id)

                # Cache isolation between host & BYOK on VertexGeminiTtsProvider
                host_tts.cache_enabled = True
                _ = host_tts.synthesize_pcm("你好", voice="Kore")
                self.assertEqual(len(host_tts.host_calls), 1)
                _ = host_tts.synthesize_pcm("你好", voice="Kore", byok_api_key="AIzaKeyOne123456")
                self.assertEqual(len(ai_tts_calls), 1)
                _ = host_tts.synthesize_pcm("你好", voice="Kore", byok_api_key="AIzaKeyTwo987654")
                self.assertEqual(len(ai_tts_calls), 2)

                h2tts.configure(host_tts, policy_resolver=rt.resolve_tts_overrides, portal=rt)

                # 1. Member default sherpa_local synthesizes safely via local provider with 0 extra cloud calls,
                # while explicit cloud gemini_ai_studio without BYOK fails closed on /text2audio
                req_no_key = Request(
                    "tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {},
                    {"sn": "sn-mem-1", "deviceid": "dev-member-tts", "idx": "1", "tex": "你好", "cod": "2", "aue": "2"},
                    b"", "application/x-www-form-urlencoded", {},
                )
                resp_local = h2tts.text2audio(req_no_key)
                self.assertEqual(resp_local.status, 200)
                self.assertTrue(resp_local.ctype.startswith("multipart/form-data"))
                self.assertEqual(len(host_tts.host_calls), 2)

                rt.settings.update_settings(
                    user_id=member.user_id,
                    devid="dev-member-tts",
                    updates={"tts_provider": "gemini_ai_studio"},
                )
                resp_denied = h2tts.text2audio(req_no_key)
                self.assertEqual(resp_denied.ctype, "application/json")
                self.assertEqual(json.loads(resp_denied.body)["err_no"], h2tts.ERR_PROVIDER_FAILED)
                self.assertEqual(len(host_tts.host_calls), 2)

                # 2. Owner explicitly picks gemini_ai_studio WITHOUT BYOK -> fails closed cleanly
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid="dev-owner-tts",
                    updates={"tts_provider": "gemini_ai_studio"},
                )
                with self.assertRaises(PortalQuotaError):
                    rt.quota.resolve_tts_target("dev-owner-tts", requested_provider="gemini_ai_studio")

                # 3. Member saves gemini_ai_studio BYOK -> h2tts synthesizes via AI Studio even if BACKEND is ToneTtsProvider!
                member_key = "AIzaMemberH2TtsSecretKey123"
                rt.credentials.save_credential(
                    user_id=member.user_id,
                    provider_id="gemini_ai_studio",
                    api_key=member_key,
                )
                h2tts.configure(ToneTtsProvider(), policy_resolver=rt.resolve_tts_overrides, portal=rt)
                req_mem_ok = Request(
                    "tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {},
                    {"sn": "sn-mem-2", "deviceid": "dev-member-tts", "idx": "1", "tex": "歡迎回家", "cod": "2", "aue": "2"},
                    b"", "application/x-www-form-urlencoded", {},
                )
                resp_ok = h2tts.text2audio(req_mem_ok)
                self.assertEqual(resp_ok.status, 200)
                self.assertIn("multipart/form-data", resp_ok.ctype)
                self.assertEqual(ai_tts_calls[-1]["headers"]["x-goog-api-key"], member_key)
                self.assertNotIn(member_key, ai_tts_calls[-1]["url"])
                self.assertNotIn(member_key, json.dumps(req_mem_ok.note))
            finally:
                h2tts.configure(
                    orig_h2tts[0],
                    policy_resolver=orig_h2tts[1],
                    portal=orig_h2tts[2],
                )
                rt.close()


class ClientCurlParserJsTest(unittest.TestCase):
    def test_app_js_security_hygiene_and_curl_parser_matrix(self):
        app_js_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "portal",
            "static",
            "curl_parser.js",
        )
        with open(app_js_path, encoding="utf-8") as f:
            src = f.read()
        for banned in ("innerHTML", "outerHTML", "document.write", "insertAdjacentHTML"):
            self.assertNotIn(banned, src)

        node = shutil.which("node")
        if not node:
            self.skipTest("node binary unavailable")

        # Syntax check
        chk = subprocess.run([node, "--check", app_js_path], capture_output=True, text=True, check=False)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        # Functional test of parseCurlCommand inside app.js (extract functions cleanly without DOM init)
        driver = """
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const fnSrc = src.slice(src.indexOf('function tokenizeShellCommand'), src.indexOf('function maskKeyNotice'));
const fn = new Function(fnSrc + '; return parseCurlCommand;');
const parseCurlCommand = fn();

const c1 = `curl https://api.openai.com/v1/chat/completions \\\\
  -H "Content-Type: application/json" \\\\
  -H "Authorization: Bearer sk-test-openai-abc123" \\\\
  -d '{"model": "gpt-4o-mini", "messages": []}'`;
const p1 = parseCurlCommand(c1);
if (p1.providerId !== 'openai' || p1.baseUrl !== 'https://api.openai.com/v1' || p1.apiKey !== 'sk-test-openai-abc123' || p1.model !== 'gpt-4o-mini') {
  throw new Error('fail c1: ' + JSON.stringify(p1));
}

const c2 = `curl 'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=AIzaQuerySecret999' -H 'Content-Type: application/json' -d '{"contents":[]}'`;
const p2 = parseCurlCommand(c2);
if (p2.providerId !== 'gemini_ai_studio' || p2.baseUrl !== 'https://generativelanguage.googleapis.com' || p2.apiKey !== 'AIzaQuerySecret999' || p2.model !== 'gemini-2.5-flash' || p2.baseUrl.includes('key=')) {
  throw new Error('fail c2: ' + JSON.stringify(p2));
}

const c3 = `curl http://192.168.50.50:8080/v1/chat/completions --header='Authorization: Bearer sk-local-proxy' --data-raw '{"model":"qwen-32b"}'`;
const p3 = parseCurlCommand(c3);
if (p3.providerId !== 'openai_compat' || p3.baseUrl !== 'http://192.168.50.50:8080/v1' || p3.apiKey !== 'sk-local-proxy' || p3.model !== 'qwen-32b') {
  throw new Error('fail c3: ' + JSON.stringify(p3));
}
console.log('CURL_PARSER_OK');
"""
        res = subprocess.run([node, "-e", driver, app_js_path], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("CURL_PARSER_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
