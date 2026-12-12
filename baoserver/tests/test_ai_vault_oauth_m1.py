"""Unit & integration tests for Milestone 1 of Vertex AI Google OAuth & Vault backend."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import secrets
import shutil
import sqlite3
import struct
import threading
import time
import unittest
import urllib.parse

from baoserver.agent.base import AgentError
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig, ConfigError, SecretPermissionError, load_config
from baoserver.core.turns import TurnRequest
from baoserver.edge import h2tts
from baoserver.edge.http1 import Request
from baoserver.portal.db import PortalDatabase, PortalError, run_migrations
from baoserver.portal.oauth_google import refresh_vertex_oauth_token
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.sessions import SESSION_COOKIE_DEV
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.tts.base import TtsProviderError
from baoserver.providers.tts.vertex_gemini import VertexGeminiTtsProvider


def _scratch_dir(tag: str) -> str:
    base = os.path.join(
        os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")),
        "scratch",
        "baoserver-oauth-m1-tests",
    )
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = os.path.join(base, f"{tag}-{secrets.token_hex(4)}")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _make_cfg(td: str, *, oauth_enabled: bool = True, secret_mode: int = 0o600) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.strict_multi_tenant = True
    cfg.portal.legacy_single_device = False
    sec_path = os.path.join(td, "google_oauth_secret")
    with open(sec_path, "w", encoding="utf-8") as f:
        f.write("super-secret-oauth-client-val")
    os.chmod(sec_path, secret_mode)
    cfg.portal.google_oauth.enabled = oauth_enabled
    cfg.portal.google_oauth.client_id = "test-client-id.apps.googleusercontent.com"
    cfg.portal.google_oauth.client_secret_file = sec_path
    cfg.portal.google_oauth.redirect_uri = "https://baoserver.example.com/api/portal/oauth/google/callback"
    return cfg


def _pcm_24k_payload() -> bytes:
    samples = [int(round(8000 * math.sin(2.0 * math.pi * 440.0 * i / 24000))) for i in range(2400)]
    raw = struct.pack(f"<{len(samples)}h", *samples)
    b64 = base64.b64encode(raw).decode("ascii")
    return json.dumps(
        {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": b64}}]}}]}
    ).encode("utf-8")


def _create_user_session(rt: PortalRuntime, username: str, role: str = "member") -> tuple[str, str, str]:
    uid = rt.auth.create_user(username, "StrongPass!123", role=role).user_id
    rt.auth.login(username, "StrongPass!123")
    raw_tok, ctx = rt.sessions.create_session(uid)
    return uid, f"{SESSION_COOKIE_DEV}={raw_tok}", ctx.csrf_token


class AiVaultOAuthM1Tests(unittest.TestCase):
    def test_m1_1_google_oauth_config_and_secret_file_guard(self) -> None:
        td = _scratch_dir("cfg")
        try:
            sec_path = os.path.join(td, "client.secret")
            with open(sec_path, "w", encoding="utf-8") as f:
                f.write("oauth-sec-value")

            # Disabled allows missing secret file
            toml_disabled = os.path.join(td, "disabled.toml")
            with open(toml_disabled, "w", encoding="utf-8") as f:
                f.write('[portal]\nenabled = false\n[portal.google_oauth]\nenabled = false\nclient_id = "cid"\n')
            cfg_dis = load_config(toml_disabled, strict_multi_tenant=False)
            self.assertFalse(cfg_dis.portal.google_oauth.enabled)
            self.assertEqual(cfg_dis.portal.google_oauth.client_id, "cid")

            # Enabled requires secret file
            toml_missing = os.path.join(td, "missing.toml")
            with open(toml_missing, "w", encoding="utf-8") as f:
                f.write(
                    '[portal]\nenabled = false\n[portal.google_oauth]\nenabled = true\n'
                    'client_id = "cid"\nclient_secret_file = "/nonexistent/oauth.sec"\n'
                )
            with self.assertRaises(ConfigError):
                load_config(toml_missing, strict_multi_tenant=False)

            # World-readable secret file rejected
            os.chmod(sec_path, 0o644)
            toml_bad_perm = os.path.join(td, "badperm.toml")
            with open(toml_bad_perm, "w", encoding="utf-8") as f:
                f.write(
                    f'[portal]\nenabled = false\n[portal.google_oauth]\nenabled = true\n'
                    f'client_id = "cid"\nclient_secret_file = "{sec_path}"\n'
                    f'redirect_uri = "https://baoserver.example.com/api/portal/oauth/google/callback"\n'
                )
            with self.assertRaises(SecretPermissionError):
                load_config(toml_bad_perm, strict_multi_tenant=False)

            # 0600 secret file accepted and registered
            os.chmod(sec_path, 0o600)
            cfg_ok = load_config(toml_bad_perm, strict_multi_tenant=False)
            self.assertTrue(cfg_ok.portal.google_oauth.enabled)
            self.assertEqual(cfg_ok.secret_files["portal.google_oauth.client_secret_file"], sec_path)
            self.assertIn("https://www.googleapis.com/auth/cloud-platform", cfg_ok.portal.google_oauth.scopes)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv7_v14_migration_preserves_device_settings_fks_and_allows_vertex_oauth(self) -> None:
        td = _scratch_dir("tv7-v14")
        try:
            db_path = os.path.join(td, "v13.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    PRAGMA foreign_keys = ON;
                    CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                    INSERT INTO schema_migrations VALUES
                      (1,'t'),(2,'t'),(3,'t'),(4,'t'),(5,'t'),(6,'t'),(7,'t'),
                      (8,'t'),(9,'t'),(10,'t'),(11,'t'),(12,'t'),(13,'t');
                    CREATE TABLE users (
                        user_id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT 'owner', host_quota_entitled INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL, disabled_at TEXT NULL, ytlite_entitled INTEGER NOT NULL DEFAULT 1
                    );
                    INSERT INTO users VALUES ('u1', 'raw', 'h', 'owner', 0, '2026-12-01T00:00:00Z', NULL, 1);
                    CREATE TABLE devices (
                        devid TEXT PRIMARY KEY, owner_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
                        nickname TEXT NOT NULL DEFAULT '', companion_token_hash TEXT NULL, legacy_mode INTEGER NOT NULL DEFAULT 0,
                        last_seen_at TEXT NULL, last_turn_at TEXT NULL, companion_online INTEGER NOT NULL DEFAULT 0,
                        bound_at TEXT NULL, transfer_allowed_until TEXT NULL, transfer_authorized_by TEXT NULL
                    );
                    INSERT INTO devices VALUES ('dev1', 'u1', 'Cecebao', NULL, 0, NULL, NULL, 0, '2026-12-01T00:00:00Z', NULL, NULL);
                    CREATE TABLE user_credentials (
                        slot_id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                        provider_kind TEXT NOT NULL CHECK(provider_kind IN ('cmsgw_relay','gcp_vertex','gemini_ai_studio','openai','openai_compat')),
                        label TEXT NOT NULL, account_mode TEXT NOT NULL DEFAULT 'pinned' CHECK(account_mode IN ('pinned','gemini_cli_pool','n/a')),
                        base_url TEXT NOT NULL DEFAULT '', default_model TEXT NOT NULL DEFAULT '',
                        key_masked TEXT NOT NULL, nonce_b64 TEXT NOT NULL, ciphertext_b64 TEXT NOT NULL,
                        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(user_id, label)
                    );
                    INSERT INTO user_credentials VALUES (
                        'slot-old', 'u1', 'cmsgw_relay', 'Host cmsgw Slot', 'pinned',
                        'http://127.0.0.1:1080', 'gemini-3-flash-preview', 'ed25519:bao', 'n', 'c',
                        '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z'
                    );
                    CREATE TABLE device_settings (
                        devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
                        tts_provider TEXT NOT NULL DEFAULT 'sherpa_local', tts_voice TEXT NOT NULL DEFAULT 'Kore',
                        tts_speed REAL NULL, llm_provider TEXT NOT NULL DEFAULT 'auto', llm_model TEXT NOT NULL DEFAULT '',
                        system_prompt TEXT NOT NULL DEFAULT '', default_county TEXT NOT NULL DEFAULT '臺北市',
                        save_history INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
                        llm_slot_id TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL,
                        tts_slot_id TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL
                    );
                    INSERT INTO device_settings VALUES (
                        'dev1', 'slot', 'Leda', 1.0, 'vertex', 'gemini-3-flash-preview', '', '臺北市', 1,
                        '2026-12-01T00:00:00Z', 'slot-old', 'slot-old'
                    );
                    CREATE TABLE device_playback_state (devid TEXT PRIMARY KEY, play_state TEXT NOT NULL DEFAULT 'stopped');
                    """
                )
                conn.commit()
            finally:
                conn.close()

            db = PortalDatabase(db_path)
            try:
                self.assertEqual(run_migrations(db), 14)
                self.assertEqual(run_migrations(db), 14)
                self.assertEqual(db.scalar("PRAGMA foreign_keys"), 1)
                self.assertEqual(db.fetchall("PRAGMA foreign_key_check"), [])
                ds = db.fetchone("SELECT llm_slot_id, tts_slot_id FROM device_settings WHERE devid = 'dev1'")
                self.assertEqual(ds["llm_slot_id"], "slot-old")
                self.assertEqual(ds["tts_slot_id"], "slot-old")
                db.execute(
                    """
                    INSERT INTO user_credentials (
                        slot_id, user_id, provider_kind, label, account_mode,
                        base_url, default_model, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at
                    ) VALUES ('slot-oauth', 'u1', 'vertex_oauth', 'My Google', 'n/a', '', '', 'u***@g.com', 'n', 'c', 't', 't')
                    """
                )
                row = db.fetchone("SELECT provider_kind FROM user_credentials WHERE slot_id = 'slot-oauth'")
                self.assertEqual(row["provider_kind"], "vertex_oauth")
            finally:
                db.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv1_tv2_tv9_oauth_routes_pkce_state_isolation_and_login_redirect(self) -> None:
        td = _scratch_dir("oauth-routes")
        try:
            # TV-1: Disabled OAuth fails closed with 503 OAUTH_NOT_CONFIGURED
            cfg_off = _make_cfg(td, oauth_enabled=False)
            rt_off = PortalRuntime(cfg_off, master_key=os.urandom(32))
            try:
                router_off = PortalRouter(rt_off)
                _uid, cookie_off, csrf_off = _create_user_session(rt_off, "alice", role="owner")
                st_resp = router_off.handle("GET", "/api/portal/oauth/google/status", headers={"Cookie": cookie_off})
                self.assertEqual(st_resp.status, 200)
                self.assertFalse(json.loads(st_resp.body)["configured"])
                start_off = router_off.handle(
                    "POST",
                    "/api/portal/oauth/google/start",
                    headers={"Cookie": cookie_off, "X-CSRF-Token": csrf_off, "Content-Type": "application/json"},
                    body=json.dumps({"project_id": "my-proj-123"}).encode(),
                )
                self.assertEqual(start_off.status, 503)
                self.assertEqual(json.loads(start_off.body)["error"]["code"], "OAUTH_NOT_CONFIGURED")
            finally:
                rt_off.close()

            # Enabled OAuth HTTP mock
            td2 = _scratch_dir("oauth-on")
            try:
                captured_token_forms: list[dict[str, list[str]]] = []
                token_mode = {"kind": "ok"}

                def _http_mock(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
                    if url.startswith("https://oauth2.googleapis.com/token"):
                        form = urllib.parse.parse_qs((body or b"").decode("utf-8"))
                        captured_token_forms.append(form)
                        if token_mode["kind"] == "no_refresh":
                            return 200, json.dumps({"access_token": "ya29.only-access", "expires_in": 3600}).encode()
                        return 200, json.dumps(
                            {
                                "access_token": "ya29.init-access",
                                "refresh_token": "1//refresh-secret-token",
                                "expires_in": 3600,
                                "scope": "https://www.googleapis.com/auth/cloud-platform openid email",
                            }
                        ).encode()
                    if url.startswith("https://openidconnect.googleapis.com/v1/userinfo"):
                        return 200, json.dumps({"email": "alice@example.com", "sub": "sub-alice-1"}).encode()
                    raise AssertionError(f"unexpected URL {url}")

                cfg = _make_cfg(td2, oauth_enabled=True)
                rt = PortalRuntime(cfg, master_key=os.urandom(32), byok_http_fn=_http_mock)
                try:
                    router = PortalRouter(rt)
                    uid_a, cookie_a, csrf_a = _create_user_session(rt, "alice", role="owner")
                    uid_b, cookie_b, csrf_b = _create_user_session(rt, "bob", role="member")

                    st_resp = router.handle("GET", "/api/portal/oauth/google/status", headers={"Cookie": cookie_a})
                    self.assertEqual(st_resp.status, 200)
                    st_body = json.loads(st_resp.body)
                    self.assertTrue(st_body["configured"])
                    self.assertNotIn("super-secret", json.dumps(st_body))

                    # Start OAuth
                    start_resp = router.handle(
                        "POST",
                        "/api/portal/oauth/google/start",
                        headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                        body=json.dumps({"project_id": "my-proj-123", "label": "My Vertex"}).encode(),
                    )
                    self.assertEqual(start_resp.status, 200)
                    auth_url = json.loads(start_resp.body)["authorize_url"]
                    q = urllib.parse.parse_qs(urllib.parse.urlsplit(auth_url).query)
                    state_a = q["state"][0]
                    self.assertEqual(q["code_challenge_method"][0], "S256")
                    self.assertEqual(q["access_type"][0], "offline")
                    self.assertEqual(q["prompt"][0], "consent")

                    # Callback without session -> 302 /portal/login WITHOUT consuming oauth_states
                    no_sess = router.handle("GET", f"/api/portal/oauth/google/callback?code=authc1&state={state_a}")
                    self.assertEqual(no_sess.status, 302)
                    self.assertEqual(no_sess.headers["Location"], "/portal/login")
                    row_unconsumed = rt.db.fetchone("SELECT used_at FROM oauth_states WHERE state = ?", (state_a,))
                    self.assertIsNone(row_unconsumed["used_at"])

                    # TV-2: Cross-user callback rejected without consuming or creating slot
                    cross_cb = router.handle(
                        "GET",
                        f"/api/portal/oauth/google/callback?code=authc1&state={state_a}",
                        headers={"Cookie": cookie_b},
                    )
                    self.assertEqual(cross_cb.status, 302)
                    self.assertIn("oauth=error", cross_cb.headers["Location"])
                    self.assertIn("OAUTH_STATE_INVALID", cross_cb.headers["Location"])
                    self.assertEqual(rt.credentials.list_slots(uid_b), [])

                    # Happy-path callback as user_a
                    ok_cb = router.handle(
                        "GET",
                        f"/api/portal/oauth/google/callback?code=authc1&state={state_a}",
                        headers={"Cookie": cookie_a},
                    )
                    self.assertEqual(ok_cb.status, 302)
                    loc = ok_cb.headers["Location"]
                    self.assertIn("oauth=ok", loc)
                    cb_q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
                    slot_a_id = cb_q["slot_id"][0]

                    # Verify PKCE S256 verifier sent to token endpoint matches challenge
                    verifier = captured_token_forms[-1]["code_verifier"][0]
                    expected_chal = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
                    self.assertEqual(q["code_challenge"][0], expected_chal)

                    # Masked credential includes google_email & never exposes tokens
                    masked = rt.credentials.get_masked_slot(uid_a, slot_a_id)
                    self.assertEqual(masked.provider_kind, "vertex_oauth")
                    self.assertEqual(masked.google_email, "alice@example.com")
                    self.assertNotIn("refresh-secret", json.dumps(masked.to_dict()))

                    # Replayed state rejected
                    replay_cb = router.handle(
                        "GET",
                        f"/api/portal/oauth/google/callback?code=authc1&state={state_a}",
                        headers={"Cookie": cookie_a},
                    )
                    self.assertEqual(replay_cb.status, 302)
                    self.assertIn("OAUTH_STATE_INVALID", replay_cb.headers["Location"])

                    # TV-9: Cross-user slot_id ownership rejection on /start (403 OAUTH_STATE_INVALID)
                    bad_reauth = router.handle(
                        "POST",
                        "/api/portal/oauth/google/start",
                        headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                        body=json.dumps({"project_id": "my-proj-123", "slot_id": slot_a_id}).encode(),
                    )
                    self.assertEqual(bad_reauth.status, 403)
                    self.assertEqual(json.loads(bad_reauth.body)["error"]["code"], "OAUTH_STATE_INVALID")

                    # Missing refresh_token on new slot -> OAUTH_REFRESH_TOKEN_MISSING
                    token_mode["kind"] = "no_refresh"
                    start_no_ref = router.handle(
                        "POST",
                        "/api/portal/oauth/google/start",
                        headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                        body=json.dumps({"project_id": "proj-b"}).encode(),
                    )
                    st_b = urllib.parse.parse_qs(urllib.parse.urlsplit(json.loads(start_no_ref.body)["authorize_url"]).query)["state"][0]
                    cb_no_ref = router.handle(
                        "GET",
                        f"/api/portal/oauth/google/callback?code=c2&state={st_b}",
                        headers={"Cookie": cookie_b},
                    )
                    self.assertEqual(cb_no_ref.status, 302)
                    self.assertIn("OAUTH_REFRESH_TOKEN_MISSING", cb_no_ref.headers["Location"])

                    # Access denied & expired state
                    den_cb = router.handle(
                        "GET",
                        "/api/portal/oauth/google/callback?error=access_denied",
                        headers={"Cookie": cookie_a},
                    )
                    self.assertEqual(den_cb.status, 302)
                    self.assertIn("OAUTH_ACCESS_DENIED", den_cb.headers["Location"])

                    start_exp = router.handle(
                        "POST",
                        "/api/portal/oauth/google/start",
                        headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                        body=json.dumps({"project_id": "my-proj-123"}).encode(),
                    )
                    st_exp = urllib.parse.parse_qs(urllib.parse.urlsplit(json.loads(start_exp.body)["authorize_url"]).query)["state"][0]
                    with rt.db.transaction():
                        rt.db.execute("UPDATE oauth_states SET expires_at = '2020-01-01T00:00:00Z' WHERE state = ?", (st_exp,))
                    cb_exp = router.handle(
                        "GET",
                        f"/api/portal/oauth/google/callback?code=c3&state={st_exp}",
                        headers={"Cookie": cookie_a},
                    )
                    self.assertEqual(cb_exp.status, 302)
                    self.assertIn("OAUTH_STATE_EXPIRED", cb_exp.headers["Location"])
                finally:
                    rt.close()
            finally:
                shutil.rmtree(td2, ignore_errors=True)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv5_tv8_inplace_patch_preserves_api_key_and_oauth_tokens(self) -> None:
        td = _scratch_dir("tv5-tv8")
        try:
            cfg = _make_cfg(td)
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                router = PortalRouter(rt)
                uid, cookie, csrf = _create_user_session(rt, "alice", role="owner")

                # TV-5: openai slot metadata edit with blank api_key preserves secret
                slot_api = rt.credentials.create_slot(user_id=uid, provider_kind="openai", label="Old Name", api_key="sk-secret-keep-1234")
                resp5 = router.handle(
                    "PATCH",
                    f"/api/portal/credentials/slots/{slot_api.slot_id}",
                    headers={"Cookie": cookie, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
                    body=json.dumps({"label": "Renamed Slot", "api_key": ""}).encode(),
                )
                self.assertEqual(resp5.status, 200)
                self.assertEqual(json.loads(resp5.body)["slot"]["label"], "Renamed Slot")
                dec5 = rt.credentials.resolve_slot(user_id=uid, slot_id=slot_api.slot_id)
                self.assertEqual(dec5.api_key, "sk-secret-keep-1234")

                # TV-8: vertex_oauth slot metadata edit preserves encrypted OAuth tokens
                slot_oauth = rt.credentials.create_oauth_slot(
                    user_id=uid,
                    gcp_project="proj-1",
                    gcp_location="us-central1",
                    label="Personal Vertex",
                    refresh_token="1//keep-refresh-xyz",
                    access_token="ya29.keep-access",
                    access_token_expires_at=int(time.time()) + 3600,
                    google_email="alice@example.com",
                    google_sub="sub-1",
                )
                resp8 = router.handle(
                    "PATCH",
                    f"/api/portal/credentials/slots/{slot_oauth.slot_id}",
                    headers={"Cookie": cookie, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
                    body=json.dumps({"label": "Work Vertex", "gcp_project": "proj-2", "default_model": "gemini-2.5-flash"}).encode(),
                )
                self.assertEqual(resp8.status, 200)
                body8 = json.loads(resp8.body)
                self.assertEqual(body8["slot"]["label"], "Work Vertex")
                self.assertEqual(body8["slot"]["gcp_project"], "proj-2")
                dec8 = rt.credentials.resolve_slot(user_id=uid, slot_id=slot_oauth.slot_id)
                self.assertEqual(dec8.refresh_token, "1//keep-refresh-xyz")
                self.assertEqual(dec8.access_token, "ya29.keep-access")
                self.assertEqual(dec8.google_email, "alice@example.com")
                self.assertEqual(dec8.gcp_project, "proj-2")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_tv3_tv4_runtime_llm_tts_refresh_401_retry_revoked_and_probe(self) -> None:
        td = _scratch_dir("tv3-tv4")
        try:
            refresh_calls = {"count": 0, "mode": "ok"}
            vertex_calls = {"llm_auths": [], "tts_auths": []}

            def _oauth_http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
                if url.startswith("https://oauth2.googleapis.com/token"):
                    refresh_calls["count"] += 1
                    if refresh_calls["mode"] == "revoked":
                        return 400, json.dumps({"error": "invalid_grant", "error_description": "Token has been revoked"}).encode()
                    return 200, json.dumps(
                        {
                            "access_token": f"ya29.refreshed-{refresh_calls['count']}",
                            "expires_in": 3600,
                        }
                    ).encode()
                if ":generateContent" in url:
                    auth = headers.get("Authorization", "")
                    if "ya29.stale" in auth or "ya29.refreshed-1" in auth:
                        # Force single 401 retry when testing probe/first-refresh
                        if refresh_calls["mode"] == "force_401_once":
                            refresh_calls["mode"] = "ok"
                            return 401, b'{"error":{"code":401}}'
                    return 200, json.dumps(
                        {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
                    ).encode()
                raise AssertionError(f"unexpected http {url}")

            cfg = _make_cfg(td, oauth_enabled=True)
            rt = PortalRuntime(cfg, master_key=os.urandom(32), byok_http_fn=_oauth_http)
            try:
                uid, cookie, csrf = _create_user_session(rt, "alice", role="owner")
                rt.registry.register_or_touch("dev-oauth")
                rt.db.execute("UPDATE devices SET owner_user_id = ? WHERE devid = 'dev-oauth'", (uid,))
                slot = rt.credentials.create_oauth_slot(
                    user_id=uid,
                    gcp_project="proj-oauth",
                    gcp_location="us-central1",
                    label="OAuth Vertex",
                    refresh_token="1//ref-tok-1",
                    access_token="ya29.stale",
                    access_token_expires_at=0,
                    google_email="alice@example.com",
                    google_sub="sub-1",
                )
                rt.settings.update_settings(
                    user_id=uid,
                    devid="dev-oauth",
                    updates={"llm_slot_id": slot.slot_id, "tts_provider": "slot", "tts_slot_id": slot.slot_id},
                )

                # TV-3 (LLM): expired token refreshes, first Vertex 401 triggers 1 forced refresh + retry -> succeeds
                def _llm_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                    vertex_calls["llm_auths"].append(headers.get("Authorization", ""))
                    if len(vertex_calls["llm_auths"]) == 1:
                        return 401, b'{"error":"expired"}'
                    return 200, json.dumps(
                        {"candidates": [{"content": {"parts": [{"text": "你好，我是透過 OAuth 連線的。"}]}}]}
                    ).encode("utf-8")

                llm_agent = LlmDirectAgent(
                    fast_path_rules=False,
                    gemini_http_post=_llm_post,
                )
                target = rt.resolve_llm_execution("dev-oauth")
                self.assertEqual(target.mode, "slot_vertex_oauth")
                req = TurnRequest.new(text="你好", device_id="dev-oauth")
                setattr(req, "_llm_execution_target", target)
                reply = llm_agent.handle(req)
                self.assertIn("OAuth", reply.speak_text)
                self.assertEqual(len(vertex_calls["llm_auths"]), 2)
                self.assertEqual(refresh_calls["count"], 2)  # initial expired refresh + single 401 forced refresh

                # TV-3 (TTS): VertexGeminiTtsProvider transport="vertex_oauth" retries once on 401
                def _tts_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                    vertex_calls["tts_auths"].append(headers.get("Authorization", ""))
                    if len(vertex_calls["tts_auths"]) == 1:
                        return 401, b'{"error":"unauthorized"}'
                    return 200, _pcm_24k_payload()

                tts_prov = VertexGeminiTtsProvider(
                    transport="vertex_oauth",
                    project="proj-oauth",
                    location="us-central1",
                    oauth_refresh_fn=lambda force=False: refresh_vertex_oauth_token(
                        rt, user_id=uid, slot_id=slot.slot_id, force=force
                    ).access_token,
                    http_post=_tts_post,
                )
                tts_res = tts_prov.synthesize_pcm("測試語音")
                self.assertTrue(tts_res.ok)
                self.assertEqual(len(vertex_calls["tts_auths"]), 2)
                self.assertEqual(refresh_calls["count"], 3)

                # Live BYOK probe via /api/portal/credentials/test
                refresh_calls["mode"] = "force_401_once"
                router = PortalRouter(rt)
                probe_resp = router.handle(
                    "POST",
                    "/api/portal/credentials/test",
                    headers={"Cookie": cookie, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
                    body=json.dumps({"slot_id": slot.slot_id, "provider_id": "vertex_oauth"}).encode(),
                )
                self.assertEqual(probe_resp.status, 200)
                probe_body = json.loads(probe_resp.body)
                self.assertTrue(probe_body["ok"])
                self.assertEqual(probe_body["provider_id"], "vertex_oauth")

                # TV-4: invalid_grant -> OAUTH_TOKEN_REVOKED with zero fallback
                refresh_calls["mode"] = "revoked"
                with self.assertRaises(PortalError) as ctx_rev:
                    refresh_vertex_oauth_token(rt, user_id=uid, slot_id=slot.slot_id, force=True)
                self.assertEqual(ctx_rev.exception.code, "OAUTH_TOKEN_REVOKED")

                rt.credentials.update_oauth_tokens(
                    user_id=uid, slot_id=slot.slot_id, access_token="ya29.expired", access_token_expires_at=0
                )
                with self.assertRaises(AgentError) as ctx_agent:
                    llm_agent.handle(req)
                self.assertEqual(ctx_agent.exception.code, "OAUTH_TOKEN_REVOKED")

                with self.assertRaises(TtsProviderError) as ctx_tts:
                    tts_prov._get_oauth_token(force=True)
                self.assertEqual(ctx_tts.exception.code, "OAUTH_TOKEN_REVOKED")
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_concurrent_refresh_locked_and_h2tts_cache_isolation(self) -> None:
        td = _scratch_dir("tts-cache")
        try:
            refresh_calls = {"n": 0}
            tts_synth_calls = {"n": 0}

            def _http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
                if url.startswith("https://oauth2.googleapis.com/token"):
                    time.sleep(0.03)
                    refresh_calls["n"] += 1
                    return 200, json.dumps({"access_token": f"ya29.conc-{refresh_calls['n']}", "expires_in": 3600}).encode()
                raise AssertionError(f"unexpected {url}")

            def _tts_http(url: str, body: bytes, headers: dict[str, str], timeout_s: float):
                tts_synth_calls["n"] += 1
                return 200, _pcm_24k_payload()

            cfg = _make_cfg(td, oauth_enabled=True)
            rt = PortalRuntime(cfg, master_key=os.urandom(32), byok_http_fn=_http, tts_http_post=_tts_http)
            try:
                uid_a, _, _ = _create_user_session(rt, "alice", role="owner")
                uid_b, _, _ = _create_user_session(rt, "bob", role="member")
                slot_a = rt.credentials.create_oauth_slot(
                    user_id=uid_a, gcp_project="proj-a", label="A", refresh_token="1//ref-a",
                    access_token="ya29.exp", access_token_expires_at=0, google_email="a@example.com", google_sub="sub-a",
                )
                slot_b = rt.credentials.create_oauth_slot(
                    user_id=uid_b, gcp_project="proj-b", label="B", refresh_token="1//ref-b",
                    access_token="ya29.valid-b", access_token_expires_at=int(time.time()) + 3600, google_email="b@example.com", google_sub="sub-b",
                )

                # Per-slot lock ensures concurrent refresh makes only 1 upstream call
                results: list[str] = []
                errs: list[Exception] = []

                def _worker():
                    try:
                        c = refresh_vertex_oauth_token(rt, user_id=uid_a, slot_id=slot_a.slot_id)
                        results.append(c.access_token)
                    except Exception as exc:
                        errs.append(exc)

                threads = [threading.Thread(target=_worker) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual(errs, [])
                self.assertEqual(refresh_calls["n"], 1)
                self.assertEqual(len(set(results)), 1)

                # h2tts cache hit + cross-tenant/slot isolation
                prev_backend, prev_portal = h2tts.BACKEND, h2tts.PORTAL
                h2tts.configure(None, portal=rt)
                rt.registry.register_or_touch("dev-a")
                rt.registry.register_or_touch("dev-b")
                rt.db.execute("UPDATE devices SET owner_user_id = ? WHERE devid = 'dev-a'", (uid_a,))
                rt.db.execute("UPDATE devices SET owner_user_id = ? WHERE devid = 'dev-b'", (uid_b,))
                rt.settings.update_settings(user_id=uid_a, devid="dev-a", updates={"tts_provider": "slot", "tts_slot_id": slot_a.slot_id})
                rt.settings.update_settings(user_id=uid_b, devid="dev-b", updates={"tts_provider": "slot", "tts_slot_id": slot_b.slot_id})

                try:
                    req_a = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, {}, b"", "", {})
                    p_a1, err_a1 = h2tts._resolve_req_params(req_a, {"devid": "dev-a"}, "sn-1")
                    self.assertIsNone(err_a1)
                    _, m1 = h2tts._synthesize_one("吃藥囉", p_a1, 1)
                    self.assertFalse(m1["tts_cached"])
                    _, m2 = h2tts._synthesize_one("吃藥囉", p_a1, 1)
                    self.assertTrue(m2["tts_cached"])

                    # Access token rotation for the same slot still hits cache
                    rt.credentials.update_oauth_tokens(
                        user_id=uid_a, slot_id=slot_a.slot_id,
                        access_token="ya29.rotated-tok", access_token_expires_at=int(time.time()) + 3600,
                    )
                    p_a2, err_a2 = h2tts._resolve_req_params(req_a, {"devid": "dev-a"}, "sn-1")
                    self.assertIsNone(err_a2)
                    _, m3 = h2tts._synthesize_one("吃藥囉", p_a2, 1)
                    self.assertTrue(m3["tts_cached"])

                    # Different tenant/slot misses cache
                    req_b = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, {}, b"", "", {})
                    p_b, err_b = h2tts._resolve_req_params(req_b, {"devid": "dev-b"}, "sn-2")
                    self.assertIsNone(err_b)
                    _, mb = h2tts._synthesize_one("吃藥囉", p_b, 1)
                    self.assertFalse(mb["tts_cached"])
                    self.assertEqual(tts_synth_calls["n"], 2)
                finally:
                    h2tts.configure(prev_backend, portal=prev_portal)
            finally:
                rt.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)


class _FakeSherpa:
    name = "sherpa_vits"
    cache_enabled = False

    def __init__(self) -> None:
        self.calls = 0

    def synthesize_tts(self, text: str, params: dict) -> tuple[bytes, dict]:
        self.calls += 1
        return b"\x00\x01" * 8, {"tts_engine": self.name}


class _RaisingPortal:
    def synthesize_byok_gemini_tts(self, chunk_text: str, params: dict) -> tuple[bytes, dict]:
        raise TtsProviderError("http_500", "Vertex TTS HTTP 500", provider="vertex_gemini", http_status=500)


class AiVaultOAuthGate2FixTests(unittest.TestCase):
    def _revoked_rt(self, td: str, token_urls: list[str]) -> PortalRuntime:
        def _http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
            token_urls.append(url)
            if url.startswith("https://oauth2.googleapis.com/token"):
                return 400, json.dumps({"error": "invalid_grant", "error_description": "Token has been revoked"}).encode()
            raise AssertionError(f"unexpected http {url}")

        return PortalRuntime(_make_cfg(td, oauth_enabled=True), master_key=os.urandom(32), byok_http_fn=_http)

    def test_f1_h2tts_revoked_oauth_fails_closed_without_sherpa(self) -> None:
        td = _scratch_dir("f1-fail-closed")
        token_urls: list[str] = []
        rt = self._revoked_rt(td, token_urls)
        prev_backend, prev_portal = h2tts.BACKEND, h2tts.PORTAL
        sherpa = _FakeSherpa()
        try:
            uid, _, _ = _create_user_session(rt, "alice", role="owner")
            slot = rt.credentials.create_oauth_slot(
                user_id=uid, gcp_project="proj-rev", label="Rev", refresh_token="1//ref-rev",
                access_token="ya29.expired", access_token_expires_at=0, google_email="a@example.com", google_sub="sub-rev",
            )
            rt.registry.register_or_touch("dev-rev")
            rt.db.execute("UPDATE devices SET owner_user_id = ? WHERE devid = 'dev-rev'", (uid,))
            rt.settings.update_settings(user_id=uid, devid="dev-rev", updates={"tts_provider": "slot", "tts_slot_id": slot.slot_id})
            h2tts.configure(sherpa, portal=rt)
            req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, {}, b"", "", {})
            params, err = h2tts._resolve_req_params(req, {"devid": "dev-rev"}, "sn-rev")
            self.assertIsNone(err)
            self.assertEqual(params["_tts_mode"], "slot_vertex_oauth")
            self.assertTrue(params["_allow_sherpa_fallback"])

            # TV-4: invalid_grant -> OAUTH_TOKEN_REVOKED re-raised, Sherpa never called
            with self.assertRaises(TtsProviderError) as ctx:
                h2tts._synthesize_one("吃藥囉", params, 1)
            self.assertEqual(ctx.exception.code, "OAUTH_TOKEN_REVOKED")
            self.assertEqual(sherpa.calls, 0)
            self.assertEqual(token_urls, ["https://oauth2.googleapis.com/token"])

            # Positive control: non-revoked slot_gcp_vertex error still falls back to Sherpa once
            ctrl = {"_tts_mode": "slot_gcp_vertex", "_byok_portal": _RaisingPortal(), "_allow_sherpa_fallback": True}
            audio, meta = h2tts._synthesize_one("吃藥囉", ctrl, 1)
            self.assertTrue(audio)
            self.assertEqual(meta["tts_engine"], "sherpa_vits")
            self.assertEqual(sherpa.calls, 1)
        finally:
            h2tts.configure(prev_backend, portal=prev_portal)
            rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_m1_status_reason_never_leaks_secret_path(self) -> None:
        td = _scratch_dir("m1-reason")
        rt = PortalRuntime(_make_cfg(td, oauth_enabled=True, secret_mode=0o644), master_key=os.urandom(32))
        try:
            _uid, cookie, _csrf = _create_user_session(rt, "alice", role="owner")
            resp = PortalRouter(rt).handle("GET", "/api/portal/oauth/google/status", headers={"Cookie": cookie})
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.body)
            self.assertFalse(body["configured"])
            self.assertEqual(body["reason"], "OAUTH_NOT_CONFIGURED")
            raw = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
            self.assertNotIn(rt.cfg.portal.google_oauth.client_secret_file, raw)
            self.assertNotIn("google_oauth_secret", raw)
        finally:
            rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_m2_refresh_ignores_db_token_uri(self) -> None:
        td = _scratch_dir("m2-tokuri")
        token_urls: list[str] = []

        def _http(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float):
            token_urls.append(url)
            return 200, json.dumps({"access_token": "ya29.ok", "expires_in": 3600}).encode()

        rt = PortalRuntime(_make_cfg(td, oauth_enabled=True), master_key=os.urandom(32), byok_http_fn=_http)
        try:
            uid, _, _ = _create_user_session(rt, "alice", role="owner")
            slot = rt.credentials.create_oauth_slot(
                user_id=uid, gcp_project="proj", label="X", refresh_token="1//r", access_token="ya29.e",
                access_token_expires_at=0, token_uri="https://evil.example.com/token", google_sub="s",
            )
            refresh_vertex_oauth_token(rt, user_id=uid, slot_id=slot.slot_id)
            self.assertEqual(token_urls, ["https://oauth2.googleapis.com/token"])
        finally:
            rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_m3_cache_key_discriminates_oauth_refresh_token(self) -> None:
        td = _scratch_dir("m3-cachekey")
        rt = PortalRuntime(_make_cfg(td, oauth_enabled=True), master_key=os.urandom(32))
        prev_backend, prev_portal = h2tts.BACKEND, h2tts.PORTAL
        try:
            uid, _, _ = _create_user_session(rt, "alice", role="owner")
            future = int(time.time()) + 3600
            slot = rt.credentials.create_oauth_slot(
                user_id=uid, gcp_project="proj", label="K", refresh_token="1//ref-one",
                access_token="ya29.one", access_token_expires_at=future, google_sub="sub-k",
            )
            rt.registry.register_or_touch("dev-k")
            rt.db.execute("UPDATE devices SET owner_user_id = ? WHERE devid = 'dev-k'", (uid,))
            rt.settings.update_settings(user_id=uid, devid="dev-k", updates={"tts_provider": "slot", "tts_slot_id": slot.slot_id})
            h2tts.configure(None, portal=rt)
            req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, {}, b"", "", {})

            def _key() -> tuple:
                p, err = h2tts._resolve_req_params(req, {"devid": "dev-k"}, "sn-k")
                self.assertIsNone(err)
                return h2tts._build_tts_cache_key("吃藥囉", p, 1)

            base = _key()
            rt.credentials.update_oauth_tokens(user_id=uid, slot_id=slot.slot_id, access_token="ya29.two", access_token_expires_at=future)
            self.assertEqual(_key(), base)  # access_token-only rotation keeps cache key
            rt.credentials.update_oauth_tokens(
                user_id=uid, slot_id=slot.slot_id, access_token="ya29.two", access_token_expires_at=future, refresh_token="1//ref-two",
            )
            self.assertNotEqual(_key(), base)  # refresh_token change -> different cache key
        finally:
            h2tts.configure(prev_backend, portal=prev_portal)
            rt.close()
            shutil.rmtree(td, ignore_errors=True)

    def test_m4_tv9_callback_rejects_state_with_foreign_slot(self) -> None:
        from datetime import timedelta
        from baoserver.portal.db import utc_now, utc_now_iso
        from baoserver.portal.oauth_google import consume_oauth_state

        td = _scratch_dir("m4-tv9")
        token_urls: list[str] = []
        rt = self._revoked_rt(td, token_urls)
        try:
            uid_a, cookie_a, _ = _create_user_session(rt, "alice", role="owner")
            uid_b, _, _ = _create_user_session(rt, "bob", role="member")
            slot_b = rt.credentials.create_oauth_slot(
                user_id=uid_b, gcp_project="proj-b", label="B", refresh_token="1//ref-b",
                access_token="ya29.b", access_token_expires_at=123, google_sub="sub-b",
            )
            now = utc_now()
            rt.db.execute(
                "INSERT INTO oauth_states (state, user_id, provider_kind, slot_id, pkce_verifier, project_id, created_at, expires_at)"
                " VALUES (?, ?, 'vertex_oauth', ?, 'verif', 'proj-x', ?, ?)",
                ("st-foreign", uid_a, slot_b.slot_id, utc_now_iso(now), utc_now_iso(now + timedelta(minutes=10))),
            )
            with self.assertRaises(PortalError) as ctx:
                consume_oauth_state(rt.db, state="st-foreign", user_id=uid_a)
            self.assertEqual(ctx.exception.code, "OAUTH_STATE_INVALID")
            self.assertEqual(ctx.exception.http_status, 403)

            cb = PortalRouter(rt).handle(
                "GET", "/api/portal/oauth/google/callback?code=c-x&state=st-foreign", headers={"Cookie": cookie_a},
            )
            self.assertEqual(cb.status, 302)
            self.assertIn("oauth=error", cb.headers["Location"])
            self.assertIn("OAUTH_STATE_INVALID", cb.headers["Location"])
            self.assertEqual(token_urls, [])  # no code exchange
            self.assertEqual(rt.credentials.list_slots(uid_a), [])
            cred_b = rt.credentials.resolve_slot(user_id=uid_b, slot_id=slot_b.slot_id)
            self.assertEqual((cred_b.refresh_token, cred_b.access_token), ("1//ref-b", "ya29.b"))
            row = rt.db.fetchone("SELECT used_at FROM oauth_states WHERE state = 'st-foreign'")
            self.assertIsNone(row["used_at"])
        finally:
            rt.close()
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
