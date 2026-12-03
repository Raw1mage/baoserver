"""Comprehensive offline security & isolation tests for baoserver/web-portal Phase 2."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag

from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig, SecretPermissionError, load_config
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnStore
from baoserver.edge import nlu
from baoserver.portal.auth import AuthService, SlidingWindowRateLimiter
from baoserver.portal.cli import main as portal_cli_main
from baoserver.portal.crypto import (
    ByokCrypto,
    CredentialStore,
    MasterKeyError,
    check_master_key_file,
    init_master_key_file,
    mask_api_key,
)
from baoserver.portal.db import PortalDatabase, PortalQuotaError, run_migrations
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.pairing import PairingService, SPOKEN_ALREADY_OWNED, is_pairing_utterance
from baoserver.portal.quota import QuotaGuard
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


@contextmanager
def _ScratchDir():
    cache_root = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    base = os.path.join(cache_root, "scratch", "baoserver-portal-p2-tests")
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = tempfile.mkdtemp(dir=base, prefix="case-")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _base_config(root: str, *, legacy_single_device: bool = False) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.legacy_single_device = legacy_single_device
    cfg.portal.db_path = os.path.join(root, "portal.db")
    cfg.tts.provider = "vertex_gemini"
    cfg.tts.voice = "Kore"
    cfg.llm_direct.api = "vertex"
    cfg.llm_direct.model = "gemini-3-flash-preview"
    return cfg


class _RecordingVertexClient:
    """Fake host cmsgw client recording invocation count strictly."""

    def __init__(self, reply_text: str = "Host CMSGW 回覆") -> None:
        self.calls: list[dict] = []
        self.reply_text = reply_text

    def generate_content(self, payload, *, location="global", model="gemini-3-flash-preview", timeout_s=30.0):
        self.calls.append({"payload": payload, "location": location, "model": model})
        return {
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": self.reply_text}]}}
            ]
        }

    def probe(self):
        return True, None


class PortalSchemaV2AndInviteTest(unittest.TestCase):
    def test_v1_to_v2_migration_and_idempotency(self):
        with _ScratchDir() as tmp:
            db_path = os.path.join(tmp, "upgrade.db")
            # Seed a legacy v1 schema database before opening PortalDatabase
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                INSERT INTO schema_migrations VALUES (1, '2026-12-02T10:00:00Z');
                CREATE TABLE users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    created_at TEXT NOT NULL,
                    disabled_at TEXT NULL
                );
                INSERT INTO users VALUES ('u1', 'admin', '$scrypt$ln=14,r=8,p=1$AA$AA', 'owner', '2026-12-02T10:00:00Z', NULL);
                CREATE TABLE pairing_codes (
                    challenge_id TEXT PRIMARY KEY, devid TEXT NOT NULL, code_hmac TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, expires_at TEXT NOT NULL, consumed_at TEXT NULL
                );
                CREATE TABLE provider_credentials (
                    cred_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, provider_kind TEXT NOT NULL,
                    label TEXT NOT NULL, base_url TEXT NOT NULL, nonce_b64 TEXT NOT NULL,
                    ciphertext_b64 TEXT NOT NULL, key_hint TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                """
            )
            conn.commit()
            conn.close()

            db = PortalDatabase(db_path)
            try:
                self.assertEqual(run_migrations(db), 2)
                self.assertEqual(run_migrations(db), 2)
                # Verify existing owner survived upgrade and Phase 2 columns/tables exist
                owner = db.fetchone("SELECT user_id, host_quota_entitled FROM users WHERE user_id = 'u1'")
                self.assertIsNotNone(owner)
                self.assertEqual(owner["host_quota_entitled"], 0)
                pair_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(pairing_codes)")}
                self.assertTrue({"id", "devid", "code_hash", "max_attempts", "claimed_by_user_id"}.issubset(pair_cols))
                cred_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(provider_credentials)")}
                self.assertTrue({"id", "user_id", "provider_id", "key_masked", "nonce_b64", "ciphertext_b64"}.issubset(cred_cols))
                tables = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")}
                self.assertIn("invite_codes", tables)
            finally:
                db.close()

    def test_invite_only_registration_and_owner_rbac_over_http(self):
        with _ScratchDir() as tmp:
            cfg = _base_config(tmp)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)

                # Login as owner via PortalRouter
                r_login_page = router.handle("GET", "/portal/login")
                pre_csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_login_page.body.decode()).group(1)
                pre_cookie = r_login_page.cookies[0].split(";", 1)[0]
                r_owner_login = router.handle(
                    "POST",
                    "/api/portal/auth/login",
                    {"Cookie": pre_cookie, "X-CSRF-Token": pre_csrf, "Content-Type": "application/json"},
                    json.dumps({"username": "owner1", "password": "OwnerPass!123"}).encode(),
                )
                self.assertEqual(r_owner_login.status, 200)
                owner_csrf = json.loads(r_owner_login.body)["csrf_token"]
                owner_cookie = r_owner_login.cookies[0].split(";", 1)[0]

                # Owner creates single-use invite via API
                r_inv = router.handle(
                    "POST",
                    "/api/portal/admin/invites",
                    {"Cookie": owner_cookie, "X-CSRF-Token": owner_csrf, "Content-Type": "application/json"},
                    b"{}",
                )
                self.assertEqual(r_inv.status, 201)
                invite_code = json.loads(r_inv.body)["invite"]["code"]

                # Member registers via /portal/register CSRF + invite
                r_reg_page = router.handle("GET", "/portal/register")
                self.assertEqual(r_reg_page.status, 200)
                reg_csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_reg_page.body.decode()).group(1)
                reg_cookie = r_reg_page.cookies[0].split(";", 1)[0]
                r_reg = router.handle(
                    "POST",
                    "/api/portal/auth/register",
                    {"Cookie": reg_cookie, "X-CSRF-Token": reg_csrf, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "invite_code": invite_code,
                            "username": "member_one",
                            "password": "MemberPass!99",
                        }
                    ).encode(),
                )
                self.assertEqual(r_reg.status, 201)
                reg_data = json.loads(r_reg.body)["user"]
                self.assertEqual(reg_data["role"], "member")
                self.assertFalse(reg_data["host_quota_entitled"])

                # Reusing invite fails atomically
                r_reuse = router.handle(
                    "POST",
                    "/api/portal/auth/register",
                    {"Cookie": reg_cookie, "X-CSRF-Token": reg_csrf, "Content-Type": "application/json"},
                    json.dumps(
                        {
                            "invite_code": invite_code,
                            "username": "member_two",
                            "password": "MemberPass!99",
                        }
                    ).encode(),
                )
                self.assertEqual(r_reuse.status, 400)
                self.assertEqual(json.loads(r_reuse.body)["error"]["code"], "PORTAL_INVITE_INVALID")

                # Expired invite rejected
                now_box = [datetime(2026, 12, 3, 8, 0, 0, tzinfo=timezone.utc)]
                timed_auth = AuthService(rt.db, now_fn=lambda: now_box[0])
                exp_inv = timed_auth.create_invite(created_by_user_id=owner.user_id, ttl_s=60)
                now_box[0] += timedelta(seconds=61)
                with self.assertRaises(Exception) as ctx_exp:
                    timed_auth.register_with_invite(
                        invite_code=exp_inv["code"],
                        username="late_user",
                        password="MemberPass!99",
                    )
                self.assertEqual(ctx_exp.exception.code, "PORTAL_INVITE_INVALID")

                # Member cannot create or list invites (403 PORTAL_OWNER_REQUIRED)
                r_mem_login = router.handle(
                    "POST",
                    "/api/portal/auth/login",
                    {"Cookie": pre_cookie, "X-CSRF-Token": pre_csrf, "Content-Type": "application/json"},
                    json.dumps({"username": "member_one", "password": "MemberPass!99"}).encode(),
                )
                self.assertEqual(r_mem_login.status, 200)
                mem_csrf = json.loads(r_mem_login.body)["csrf_token"]
                mem_cookie = r_mem_login.cookies[0].split(";", 1)[0]
                r_mem_inv = router.handle(
                    "POST",
                    "/api/portal/admin/invites",
                    {"Cookie": mem_cookie, "X-CSRF-Token": mem_csrf, "Content-Type": "application/json"},
                    b"{}",
                )
                self.assertEqual(r_mem_inv.status, 403)
                self.assertEqual(json.loads(r_mem_inv.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                # CLI create-invite produces usable single-use code
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = portal_cli_main(
                        ["create-invite", "--db", cfg.portal.db_path, "--owner", "owner1", "--ttl-days", "3"]
                    )
                self.assertEqual(rc, 0)
                m = re.search(r"code=(BAO-[A-F0-9-]+)", buf.getvalue())
                self.assertIsNotNone(m)
                cli_user = rt.auth.register_with_invite(
                    invite_code=m.group(1),
                    username="cli_invited",
                    password="MemberPass!99",
                )
                self.assertEqual(cli_user.role, "member")
                self.assertFalse(cli_user.host_quota_entitled)
            finally:
                rt.close()


class VoicePairingAndMultiDeviceTest(unittest.TestCase):
    def test_pairing_lifecycle_ttl_attempts_rate_limit_antihijack_and_multidevice(self):
        with _ScratchDir() as tmp:
            cfg = _base_config(tmp, legacy_single_device=False)
            now_dt = [datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)]
            mono_t = [1000.0]

            db = PortalDatabase(cfg.portal.db_path)
            auth = AuthService(db, now_fn=lambda: now_dt[0])
            registry = DeviceRegistry(db, cfg)
            pairing = PairingService(
                db,
                registry,
                hmac_key=secrets.token_bytes(32),
                issue_limiter=SlidingWindowRateLimiter(max_attempts=3, window_s=900.0, now_fn=lambda: mono_t[0]),
                claim_limiter=SlidingWindowRateLimiter(max_attempts=10, window_s=900.0, now_fn=lambda: mono_t[0]),
                now_fn=lambda: now_dt[0],
            )
            try:
                user_a = auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                user_b = auth.create_user("bob_mem", "BobPass!1234", role="member", host_quota_entitled=False)

                # TV-3: Happy path 6-digit pairing binds unbound speaker to alice
                self.assertTrue(is_pairing_utterance("請幫我配對"))
                issue = pairing.issue_voice_code("000000000000001")
                self.assertTrue(issue.ok)
                self.assertIsNotNone(issue.code)
                self.assertIn("-".join(issue.code), issue.spoken_text)
                self.assertIn("五分鐘內有效", issue.spoken_text)

                now_dt[0] += timedelta(seconds=42)
                claim = pairing.claim_device_code(user_id=user_a.user_id, code=issue.code, client_ip="192.168.50.50")
                self.assertEqual(claim.devid, "000000000000001")
                self.assertEqual(claim.owner_user_id, user_a.user_id)

                # Refusing issue when already owned (does not reveal alice identity)
                refuse = pairing.issue_voice_code("000000000000001")
                self.assertFalse(refuse.ok)
                self.assertTrue(refuse.already_owned)
                self.assertEqual(refuse.spoken_text, SPOKEN_ALREADY_OWNED)
                self.assertNotIn("alice", refuse.spoken_text)

                # TV-4: Anti-hijack guard blocks Bob claiming Alice's speaker (409 PAIR_DEVICE_ALREADY_OWNED)
                with self.assertRaises(Exception) as hij:
                    pairing.claim_device_code(user_id=user_b.user_id, code=issue.code, client_ip="192.168.50.51")
                self.assertEqual(hij.exception.http_status, 409)
                self.assertEqual(hij.exception.code, "PAIR_DEVICE_ALREADY_OWNED")
                self.assertEqual(registry.get_owner("000000000000001").user_id, user_a.user_id)

                # Wrong-code attempts & 5-attempt lockout
                iss2 = pairing.issue_voice_code("dev-lock-test")
                wrong = "000000" if iss2.code != "000000" else "999999"
                for i in range(4):
                    with self.assertRaises(Exception) as bad_ctx:
                        pairing.claim_device_code(user_id=user_b.user_id, code=wrong, client_ip=f"10.0.0.{i+1}")
                    self.assertEqual(bad_ctx.exception.code, "PAIR_INVALID_CODE")
                with self.assertRaises(Exception) as lock_ctx:
                    pairing.claim_device_code(user_id=user_b.user_id, code=wrong, client_ip="10.200.0.9")
                self.assertEqual(lock_ctx.exception.http_status, 429)
                self.assertEqual(lock_ctx.exception.code, "PAIR_ATTEMPTS_EXCEEDED")
                # Even valid code stays locked after 5 wrong guesses
                with self.assertRaises(Exception) as locked_right:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss2.code, client_ip="10.200.0.10")
                self.assertEqual(locked_right.exception.code, "PAIR_ATTEMPTS_EXCEEDED")

                # 5-minute TTL expiry -> 410 PAIR_CODE_EXPIRED
                iss_exp = pairing.issue_voice_code("dev-ttl-test")
                now_dt[0] += timedelta(seconds=301)
                with self.assertRaises(Exception) as exp_ctx:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss_exp.code, client_ip="10.200.1.1")
                self.assertEqual(exp_ctx.exception.http_status, 410)
                self.assertEqual(exp_ctx.exception.code, "PAIR_CODE_EXPIRED")

                # 3 codes / 15m per-devid issue rate limit
                pairing.issue_voice_code("dev-rate-test")
                pairing.issue_voice_code("dev-rate-test")
                pairing.issue_voice_code("dev-rate-test")
                with self.assertRaises(Exception) as rate_ctx:
                    pairing.issue_voice_code("dev-rate-test")
                self.assertEqual(rate_ctx.exception.http_status, 429)
                self.assertEqual(rate_ctx.exception.code, "PAIR_RATE_LIMITED")

                # Multi-device isolation (Alice 2 speakers, Bob unbind-blocked on Alice, then Alice unbinds -> Bob re-pairs)
                iss_a2 = pairing.issue_voice_code("dev-alice-2")
                pairing.claim_device_code(user_id=user_a.user_id, code=iss_a2.code, client_ip="10.200.2.1")
                self.assertEqual([d.devid for d in registry.list_user_devices(user_a.user_id)], ["000000000000001", "dev-alice-2"])
                self.assertEqual(registry.list_user_devices(user_b.user_id), [])

                with self.assertRaises(Exception) as idor_unbind:
                    registry.unbind_device("dev-alice-2", actor_user_id=user_b.user_id)
                self.assertEqual(idor_unbind.exception.http_status, 403)

                registry.unbind_device("dev-alice-2", actor_user_id=user_a.user_id)
                self.assertIsNone(registry.get_owner("dev-alice-2"))
                iss_re = pairing.issue_voice_code("dev-alice-2")
                pairing.claim_device_code(user_id=user_b.user_id, code=iss_re.code, client_ip="10.200.2.2")
                self.assertEqual([d.devid for d in registry.list_user_devices(user_b.user_id)], ["dev-alice-2"])
            finally:
                db.close()


class ByokCryptoAndPermissionsTest(unittest.TestCase):
    def test_aes_gcm_roundtrip_aad_tamper_masking_and_master_key_permissions(self):
        with _ScratchDir() as tmp:
            key_path = os.path.join(tmp, "portal-master.key")
            rc = portal_cli_main(["init-master-key", "--out", key_path])
            self.assertEqual(rc, 0)
            self.assertEqual(os.stat(key_path).st_mode & 0o777, 0o600)

            # 0640 allowed; 0644 rejected
            os.chmod(key_path, 0o640)
            self.assertEqual(check_master_key_file(key_path), key_path)
            crypto = ByokCrypto.from_key_file(key_path)

            secret = "AIzaSySecretTestKey1234567890ABCD"
            self.assertEqual(mask_api_key(secret), "AIza...ABCD")
            nonce_b64, ct_b64 = crypto.encrypt_secret(
                user_id="usr-1",
                provider_id="gemini_ai_studio",
                plaintext=secret,
            )
            self.assertEqual(
                crypto.decrypt_secret(
                    user_id="usr-1",
                    provider_id="gemini_ai_studio",
                    nonce_b64=nonce_b64,
                    ciphertext_b64=ct_b64,
                ),
                secret,
            )
            # Cross-user / cross-provider AAD tamper must raise InvalidTag
            with self.assertRaises(InvalidTag):
                crypto.decrypt_secret(
                    user_id="usr-2",
                    provider_id="gemini_ai_studio",
                    nonce_b64=nonce_b64,
                    ciphertext_b64=ct_b64,
                )
            with self.assertRaises(InvalidTag):
                crypto.decrypt_secret(
                    user_id="usr-1",
                    provider_id="openai",
                    nonce_b64=nonce_b64,
                    ciphertext_b64=ct_b64,
                )

            # Permission guard rejects world-readable 0644
            os.chmod(key_path, 0o644)
            with self.assertRaises(MasterKeyError) as mk_err:
                ByokCrypto.from_key_file(key_path)
            self.assertEqual(mk_err.exception.code, "SECRET_MASTER_KEY_UNSAFE")

            toml_path = os.path.join(tmp, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    f'[portal]\nenabled = true\nmaster_key_file = "{key_path}"\n'
                    '[agent]\nadapter = "rules"\n'
                )
            with self.assertRaises(SecretPermissionError):
                load_config(toml_path)
            os.chmod(key_path, 0o640)
            cfg = load_config(toml_path)
            self.assertEqual(cfg.portal.master_key_file, key_path)

    def test_http_credentials_never_expose_plaintext_and_isolate_tenants(self):
        with _ScratchDir() as tmp:
            audit_events: list[dict] = []
            cfg = _base_config(tmp)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), log_fn=audit_events.append)
            router = PortalRouter(rt, log_fn=audit_events.append)
            try:
                rt.auth.create_user("user_a", "PassA!12345", role="member", host_quota_entitled=False)
                rt.auth.create_user("user_b", "PassB!12345", role="member", host_quota_entitled=False)

                def _login(u, p):
                    rp = router.handle("GET", "/portal/login")
                    pre_c = rp.cookies[0].split(";", 1)[0]
                    pre_t = re.search(r'<meta name="csrf-token" content="([^"]+)"', rp.body.decode()).group(1)
                    rl = router.handle(
                        "POST",
                        "/api/portal/auth/login",
                        {"Cookie": pre_c, "X-CSRF-Token": pre_t, "Content-Type": "application/json"},
                        json.dumps({"username": u, "password": p}).encode(),
                    )
                    return rl.cookies[0].split(";", 1)[0], json.loads(rl.body)["csrf_token"]

                ck_a, csrf_a = _login("user_a", "PassA!12345")
                ck_b, csrf_b = _login("user_b", "PassB!12345")

                plaintext_key = "sk-proj-VerySecretUserAKeyXYZ9876"
                r_put = router.handle(
                    "PUT",
                    "/api/portal/credentials/openai",
                    {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    json.dumps({"api_key": plaintext_key, "base_url": "https://api.openai.com/v1"}).encode(),
                )
                self.assertEqual(r_put.status, 200)
                self.assertNotIn(plaintext_key, r_put.body.decode())
                self.assertEqual(json.loads(r_put.body)["credential"]["key_masked"], "sk-p...9876")

                r_list_a = router.handle("GET", "/api/portal/credentials", {"Cookie": ck_a})
                self.assertEqual(r_list_a.status, 200)
                self.assertNotIn(plaintext_key, r_list_a.body.decode())
                self.assertEqual(len(json.loads(r_list_a.body)["credentials"]), 1)

                r_list_b = router.handle("GET", "/api/portal/credentials", {"Cookie": ck_b})
                self.assertEqual(r_list_b.status, 200)
                self.assertEqual(json.loads(r_list_b.body)["credentials"], [])

                # Audit logs contain zero plaintext keys
                self.assertNotIn(plaintext_key, json.dumps(audit_events, ensure_ascii=False))

                # User B deleting User A's provider_id only sees 404 on their own scope
                r_del_b = router.handle(
                    "DELETE",
                    "/api/portal/credentials/openai",
                    {"Cookie": ck_b, "X-CSRF-Token": csrf_b},
                )
                self.assertEqual(r_del_b.status, 404)

                # User A deletes own key cleanly
                r_del_a = router.handle(
                    "DELETE",
                    "/api/portal/credentials/openai",
                    {"Cookie": ck_a, "X-CSRF-Token": csrf_a},
                )
                self.assertEqual(r_del_a.status, 200)
            finally:
                rt.close()


class FailClosedQuotaGuardAndNluE2ETest(unittest.TestCase):
    def test_d13_fail_closed_quota_and_voice_pairing_through_nlu(self):
        with _ScratchDir() as tmp:
            cfg = _base_config(tmp, legacy_single_device=False)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            host_vertex = _RecordingVertexClient("Host CMSGW OK")
            gemini_byok_calls: list[dict] = []
            openai_byok_calls: list[dict] = []

            def _fake_gemini_post(url, body, headers, timeout_s):
                gemini_byok_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode())})
                return 200, json.dumps(
                    {"candidates": [{"content": {"role": "model", "parts": [{"text": "BYOK Gemini OK"}]}}]}
                ).encode()

            def _fake_openai_post(url, body, headers, timeout_s):
                openai_byok_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode())})
                return 200, json.dumps(
                    {"choices": [{"message": {"role": "assistant", "content": "BYOK OpenAI OK"}}]}
                ).encode()

            agent = LlmDirectAgent(
                api="vertex",
                model="gemini-3-flash-preview",
                vertex_client=host_vertex,
                openai_http_post=_fake_openai_post,
                gemini_http_post=_fake_gemini_post,
                weather_key_file=None,
            )
            store = TurnStore()
            conv = ConversationManager(final_time_out_ms=12000, send_margin_ms=1200, max_history_turns=6)
            nlu.configure(agent=agent, turn_store=store, conversation=conv, portal=rt, device_id="bao-default")

            try:
                owner = rt.auth.create_user("host_owner", "OwnerPass!123", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(
                    invite_code=inv["code"],
                    username="public_user",
                    password="PublicPass!123",
                )

                # Unbound speaker gets guided to pair with 0 cmsgw calls
                ip_unbound, meta_unbound = nlu.dispatch_turn(
                    sid="s-unbound",
                    source="h2asr",
                    text="今天天氣怎樣？",
                    device_id="dev-pub-99",
                )
                self.assertEqual(meta_unbound["turn_status"], "quota_denied")
                self.assertEqual(meta_unbound["error_code"], "QUOTA_DEVICE_UNBOUND")
                self.assertEqual(len(host_vertex.calls), 0)

                # Voice pairing through NLU speaks 6-digit code cleanly (0 cmsgw calls)
                ip_pair, meta_pair = nlu.dispatch_turn(
                    sid="s-pair",
                    source="h2asr",
                    text="配對",
                    device_id="dev-pub-99",
                )
                self.assertEqual(meta_pair["turn_status"], "portal_pairing")
                spoken = ip_pair["answer"]["text"]
                digits = "".join(re.findall(r"\d", spoken))
                self.assertGreaterEqual(len(digits), 6)
                code_6 = digits[:6]
                rt.pairing.claim_device_code(user_id=member.user_id, code=code_6, client_ip="192.168.50.88")

                # TV-5: Member WITHOUT BYOK fails closed with QUOTA_BYOK_REQUIRED and 0 cmsgw calls
                ip_no_key, meta_no_key = nlu.dispatch_turn(
                    sid="s-nokey",
                    source="h2asr",
                    text="台灣最高的山是哪一座？",
                    device_id="dev-pub-99",
                )
                self.assertEqual(meta_no_key["turn_status"], "quota_denied")
                self.assertEqual(meta_no_key["error_code"], "QUOTA_BYOK_REQUIRED")
                self.assertIn("API 金鑰", ip_no_key["answer"]["text"])
                self.assertEqual(len(host_vertex.calls), 0)

                dash_mem = rt.telemetry.get_device_dashboard(user_id=member.user_id, devid="dev-pub-99")
                self.assertEqual(dash_mem.last_error, "QUOTA_BYOK_REQUIRED")
                self.assertGreaterEqual(dash_mem.error_count, 1)

                # Member saves Gemini AI Studio BYOK key -> routes using AI Studio key, 0 host cmsgw calls!
                rt.credentials.save_credential(
                    user_id=member.user_id,
                    provider_id="gemini_ai_studio",
                    api_key="AIzaMemberByokKey1234567890",
                )
                ip_gem, meta_gem = nlu.dispatch_turn(
                    sid="s-byok-gem",
                    source="h2asr",
                    text="你好",
                    device_id="dev-pub-99",
                )
                self.assertEqual(meta_gem["turn_status"], "completed")
                self.assertEqual(ip_gem["answer"]["text"], "BYOK Gemini OK")
                self.assertEqual(len(host_vertex.calls), 0)
                self.assertEqual(len(gemini_byok_calls), 1)
                self.assertEqual(gemini_byok_calls[0]["headers"]["x-goog-api-key"], "AIzaMemberByokKey1234567890")

                # Member switches device setting to openai_compat BYOK -> routes using custom OpenAI key, 0 host cmsgw calls!
                rt.credentials.save_credential(
                    user_id=member.user_id,
                    provider_id="openai_compat",
                    api_key="sk-member-compat-secret-9999",
                    base_url="https://custom.llm.example/v1",
                )
                rt.settings.update_settings(
                    user_id=member.user_id,
                    devid="dev-pub-99",
                    updates={"llm_provider": "openai_compat", "llm_model": "gpt-4o-mini"},
                )
                ip_oai, meta_oai = nlu.dispatch_turn(
                    sid="s-byok-oai",
                    source="h2asr",
                    text="說個笑話",
                    device_id="dev-pub-99",
                )
                self.assertEqual(meta_oai["turn_status"], "completed")
                self.assertEqual(ip_oai["answer"]["text"], "BYOK OpenAI OK")
                self.assertEqual(len(host_vertex.calls), 0)
                self.assertEqual(len(openai_byok_calls), 1)
                self.assertEqual(openai_byok_calls[0]["url"], "https://custom.llm.example/v1/chat/completions")
                self.assertEqual(openai_byok_calls[0]["headers"]["Authorization"], "Bearer sk-member-compat-secret-9999")

                # Host owner device keeps routing cleanly to host cmsgw
                rt.registry.bind_device("dev-owner-1", user_id=owner.user_id)
                ip_own, meta_own = nlu.dispatch_turn(
                    sid="s-owner",
                    source="h2asr",
                    text="測試主機額度",
                    device_id="dev-owner-1",
                )
                self.assertEqual(meta_own["turn_status"], "completed")
                self.assertEqual(ip_own["answer"]["text"], "Host CMSGW OK")
                self.assertEqual(len(host_vertex.calls), 1)
            finally:
                nlu.configure(agent=None, turn_store=None, conversation=None, portal=None)
                rt.close()

    def test_http_pairing_unbind_csrf_and_static_ui_hygiene(self):
        with _ScratchDir() as tmp:
            cfg = _base_config(tmp, legacy_single_device=False)
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                rt.auth.create_user("owner_http", "OwnerHttp!123", role="owner", host_quota_entitled=True)
                rp = router.handle("GET", "/portal/login")
                pre_c = rp.cookies[0].split(";", 1)[0]
                pre_t = re.search(r'<meta name="csrf-token" content="([^"]+)"', rp.body.decode()).group(1)
                rl = router.handle(
                    "POST",
                    "/api/portal/auth/login",
                    {"Cookie": pre_c, "X-CSRF-Token": pre_t, "Content-Type": "application/json"},
                    json.dumps({"username": "owner_http", "password": "OwnerHttp!123"}).encode(),
                )
                ck = rl.cookies[0].split(";", 1)[0]
                csrf = json.loads(rl.body)["csrf_token"]

                # HTML pages render cleanly with strict CSP and no inline <script>
                for html_path in ("/portal/", "/portal/settings", "/portal/register"):
                    rh = router.handle("GET", html_path, {"Cookie": ck})
                    self.assertEqual(rh.status, 200)
                    body_s = rh.body.decode("utf-8")
                    self.assertNotIn("<script>", body_s)

                rjs = router.handle("GET", "/portal/static/app.js")
                self.assertEqual(rjs.status, 200)
                js_s = rjs.body.decode("utf-8")
                self.assertNotIn("innerHTML", js_s)
                self.assertNotIn("localStorage", js_s)
                self.assertNotIn("alert(", js_s)
                self.assertNotIn("confirm(", js_s)

                # CSRF required on /api/portal/devices/pair and PUT /api/portal/credentials/*
                iss = rt.pairing.issue_voice_code("dev-http-1")
                r_no_csrf = router.handle(
                    "POST",
                    "/api/portal/devices/pair",
                    {"Cookie": ck, "Content-Type": "application/json"},
                    json.dumps({"code": iss.code}).encode(),
                )
                self.assertEqual(r_no_csrf.status, 403)
                self.assertEqual(json.loads(r_no_csrf.body)["error"]["code"], "PORTAL_CSRF_INVALID")

                r_pair = router.handle(
                    "POST",
                    "/api/portal/devices/pair",
                    {"Cookie": ck, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
                    json.dumps({"code": iss.code}).encode(),
                )
                self.assertEqual(r_pair.status, 200)
                self.assertEqual(json.loads(r_pair.body)["device"]["devid"], "dev-http-1")

                r_unbind = router.handle(
                    "POST",
                    "/api/portal/devices/dev-http-1/unbind",
                    {"Cookie": ck, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
                    b"{}",
                )
                self.assertEqual(r_unbind.status, 200)
                self.assertTrue(json.loads(r_unbind.body)["unbound"])
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
