"""Offline tests for atomic in-place device transfer & strict per-owner history isolation."""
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

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import AuthService, SlidingWindowRateLimiter
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalForbiddenError,
    PortalGoneError,
    PortalQuotaError,
    PortalValidationError,
    run_migrations,
)
from baoserver.portal.devices import DeviceRegistry
from baoserver.portal.pairing import SPOKEN_ALREADY_OWNED, PairingService
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


@contextmanager
def _ScratchDir():
    cache_root = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    base = os.path.join(cache_root, "scratch", "baoserver-portal-transfer-tests")
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = tempfile.mkdtemp(dir=base, prefix="case-")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _make_cfg(tmp: str, *, legacy_single_device: bool = True) -> BaoConfig:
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
    r_login_page = router.handle("GET", "/portal/login")
    m = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_login_page.body.decode("utf-8"))
    assert m is not None, "missing csrf-token meta on /portal/login"
    pre_csrf = m.group(1)
    pre_cookie = r_login_page.cookies[0].split(";", 1)[0]
    resp = router.handle(
        method="POST",
        raw_path="/api/portal/auth/login",
        headers={"Cookie": pre_cookie, "X-CSRF-Token": pre_csrf, "Content-Type": "application/json"},
        body=json.dumps({"username": username, "password": password}).encode("utf-8"),
        remote_ip="127.0.0.1",
        is_tls_conn=False,
    )
    assert resp.status == 200, f"login failed: {resp.status} {resp.body!r}"
    cookie = resp.cookies[0].split(";", 1)[0]
    data = json.loads(resp.body)
    return cookie, str(data["csrf_token"])


class PortalInplaceTransferTest(unittest.TestCase):
    def test_v3_to_v4_idempotent_migration_and_history_backfill(self):
        with _ScratchDir() as tmp:
            db_path = os.path.join(tmp, "v3_portal.db")
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                INSERT INTO schema_migrations VALUES (1, '2026-12-02T10:00:00Z');
                INSERT INTO schema_migrations VALUES (2, '2026-12-03T02:00:00Z');
                INSERT INTO schema_migrations VALUES (3, '2026-12-03T12:00:00Z');
                CREATE TABLE users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    host_quota_entitled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    disabled_at TEXT NULL
                );
                INSERT INTO users VALUES ('u-a', 'owner_a', '$scrypt$ln=14,r=8,p=1$AA$AA', 'owner', 1, '2026-12-02T10:00:00Z', NULL);
                CREATE TABLE devices (
                    devid TEXT PRIMARY KEY,
                    owner_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
                    nickname TEXT NOT NULL DEFAULT '',
                    companion_token_hash TEXT NULL,
                    legacy_mode INTEGER NOT NULL DEFAULT 0,
                    last_seen_at TEXT NULL,
                    last_turn_at TEXT NULL,
                    companion_online INTEGER NOT NULL DEFAULT 0,
                    bound_at TEXT NULL
                );
                INSERT INTO devices VALUES ('000000000000001', 'u-a', '客廳小豹', NULL, 1, '2026-12-03T12:00:00Z', '2026-12-03T12:00:00Z', 1, '2026-12-02T10:00:00Z');
                CREATE TABLE device_settings (
                    devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
                    tts_provider TEXT NOT NULL DEFAULT 'vertex_gemini',
                    tts_voice TEXT NOT NULL DEFAULT 'Kore',
                    tts_speed REAL NOT NULL DEFAULT 1.0,
                    llm_provider TEXT NOT NULL DEFAULT 'vertex_gemini',
                    llm_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
                    system_prompt TEXT NOT NULL DEFAULT '',
                    default_county TEXT NOT NULL DEFAULT '臺北市',
                    save_history INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO device_settings VALUES ('000000000000001', 'auto', 'Aoede', 1.15, 'auto', 'gemini-3-flash-preview', 'keep prompt', '高雄市', 1, '2026-12-03T12:00:00Z');
                CREATE TABLE turn_history (
                    turn_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                    devid TEXT NOT NULL,
                    sid TEXT NOT NULL DEFAULT '',
                    transcript TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    domain TEXT NOT NULL DEFAULT '',
                    intent TEXT NOT NULL DEFAULT '',
                    tool_calls_json TEXT NOT NULL DEFAULT '[]',
                    stt_ms INTEGER NOT NULL DEFAULT 0,
                    llm_ms INTEGER NOT NULL DEFAULT 0,
                    tts_ms INTEGER NOT NULL DEFAULT 0,
                    total_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                INSERT INTO turn_history VALUES ('t-1', 'u-a', '000000000000001', 's1', '今天天氣', '晴天', 'weather', 'query', '[]', 50, 120, 80, 250, '2026-12-03T12:00:00Z');
                CREATE TABLE provider_credentials (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    base_url TEXT NOT NULL DEFAULT '',
                    key_masked TEXT NOT NULL,
                    nonce_b64 TEXT NOT NULL,
                    ciphertext_b64 TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    default_model TEXT NOT NULL DEFAULT '',
                    UNIQUE(user_id, provider_id)
                );
                """
            )
            conn.commit()
            conn.close()

            db = PortalDatabase(db_path)
            try:
                self.assertEqual(run_migrations(db), 15)
                self.assertEqual(run_migrations(db), 15)
                vers = [r["version"] for r in db.fetchall("SELECT version FROM schema_migrations ORDER BY version")]
                self.assertEqual(vers, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])

                dev_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(devices)")}
                self.assertIn("transfer_allowed_until", dev_cols)
                self.assertIn("transfer_authorized_by", dev_cols)

                hist_cols = {r["name"] for r in db.fetchall("PRAGMA table_info(turn_history)")}
                self.assertIn("owner_user_id", hist_cols)

                hist_row = db.fetchone("SELECT turn_id, user_id, owner_user_id, transcript FROM turn_history WHERE turn_id = 't-1'")
                self.assertIsNotNone(hist_row)
                self.assertEqual(hist_row["owner_user_id"], "u-a")
                self.assertEqual(hist_row["transcript"], "今天天氣")

                dev_row = db.fetchone("SELECT devid, owner_user_id, nickname FROM devices WHERE devid = '000000000000001'")
                self.assertEqual(dev_row["owner_user_id"], "u-a")
                self.assertEqual(dev_row["nickname"], "客廳小豹")
            finally:
                db.close()

    def test_owned_device_without_window_blocks_voice_pairing_and_claim(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp, legacy_single_device=True)
            events: list[dict] = []
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), log_fn=events.append)
            try:
                user_a = rt.auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                rt.credentials.save_credential(
                    user_id=user_a.user_id,
                    provider_id="gemini_ai_studio",
                    api_key="AIzaSyAliceTransfer1234",
                )
                inv = rt.auth.create_invite(created_by_user_id=user_a.user_id)
                user_b = rt.auth.register_with_invite(invite_code=inv["code"], username="bob", password="BobPass!1234")

                devid = "000000000000001"
                # Legacy auto-bind binds devid to Alice
                rec = rt.registry.register_or_touch(devid, touch_turn=True)
                self.assertEqual(rec.owner_user_id, user_a.user_id)
                self.assertTrue(rec.legacy_mode)

                # Without transfer window, voice pairing refuses cleanly (SPOKEN_ALREADY_OWNED)
                refuse = rt.pairing.issue_voice_code(devid)
                self.assertFalse(refuse.ok)
                self.assertTrue(refuse.already_owned)
                self.assertEqual(refuse.spoken_text, SPOKEN_ALREADY_OWNED)

                # Even if an unconsumed pairing code existed in DB while owned without window, claim is 409 blocked
                code_hmac = rt.pairing._hash_code("123456")
                rt.db.execute(
                    """
                    INSERT INTO pairing_codes (id, devid, code_hash, expires_at, attempts, max_attempts, created_at)
                    VALUES ('forged-1', ?, ?, '2099-01-01T00:00:00Z', 0, 5, '2026-12-03T10:00:00Z')
                    """,
                    (devid, code_hmac),
                )
                with self.assertRaises(PortalConflictError) as ctx:
                    rt.pairing.claim_device_code(user_id=user_b.user_id, code="123456", client_ip="127.0.0.1")
                self.assertEqual(ctx.exception.http_status, 409)
                self.assertEqual(ctx.exception.code, "PAIR_DEVICE_ALREADY_OWNED")
                self.assertEqual(rt.registry.get_owner(devid).user_id, user_a.user_id)
            finally:
                rt.close()

    def test_atomic_inplace_transfer_a_to_b_preserves_settings_isolates_history_and_enforces_d13(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp, legacy_single_device=True)
            now_dt = [datetime(2026, 12, 3, 14, 0, 0, tzinfo=timezone.utc)]
            clk = lambda: now_dt[0]
            events: list[dict] = []
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), log_fn=events.append)
            rt.registry._now_fn = clk
            rt.pairing._now_fn = clk
            rt.telemetry._now_fn = clk
            router = PortalRouter(rt)
            try:
                user_a = rt.auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                rt.credentials.save_credential(
                    user_id=user_a.user_id,
                    provider_id="gemini_ai_studio",
                    api_key="AIzaSyAliceTransfer1234",
                )
                inv = rt.auth.create_invite(created_by_user_id=user_a.user_id)
                user_b = rt.auth.register_with_invite(invite_code=inv["code"], username="bob_mem", password="BobPass!1234")
                self.assertFalse(hasattr(user_b, "host_quota_entitled"))

                devid = "000000000000001"
                rt.registry.register_or_touch(devid, touch_turn=True)
                rt.db.execute("UPDATE devices SET nickname = ? WHERE devid = ?", ("客廳主機", devid))
                rt.settings.update_settings(
                    user_id=user_a.user_id,
                    devid=devid,
                    updates={
                        "tts_voice": "Aoede",
                        "tts_speed": 1.25,
                        "default_county": "高雄市",
                        "system_prompt": "請保持溫柔語氣",
                    },
                )
                # Record history turns belonging to A
                rt.history.record_turn(
                    turn_id="turn-a1",
                    user_id=user_a.user_id,
                    devid=devid,
                    sid="s1",
                    transcript="A 的秘密問題",
                    reply_text="A 的秘密回答",
                )
                rt.history.record_turn(
                    turn_id="turn-a2",
                    user_id=user_a.user_id,
                    devid=devid,
                    sid="s2",
                    transcript="A 的第二句",
                    reply_text="第二句回答",
                )

                cookie_a, csrf_a = _login_session(router, "alice", "AlicePass!123")
                cookie_b, csrf_b = _login_session(router, "bob_mem", "BobPass!1234")

                # A opens 10-minute transfer window via HTTP API
                r_open = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    body=b'{"ttl_s": 600}',
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_open.status, 200)
                open_data = json.loads(r_open.body)
                self.assertTrue(open_data["ok"])
                self.assertEqual(open_data["devid"], devid)
                self.assertIsNotNone(open_data["transfer_allowed_until"])

                # Dashboard shows transfer_active=True and A still owns device & sees history
                r_dash = router.handle(
                    method="GET",
                    raw_path="/api/portal/devices",
                    headers={"Cookie": cookie_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_dash.status, 200)
                dash_dev = json.loads(r_dash.body)["devices"][0]
                self.assertTrue(dash_dev["transfer_active"])
                self.assertEqual(dash_dev["transfer_allowed_until"], open_data["transfer_allowed_until"])
                _, total_a_during = rt.history.search(user_id=user_a.user_id, devid=devid)
                self.assertEqual(total_a_during, 2)
                self.assertEqual(rt.quota.resolve_llm_execution(devid).owner_user_id, user_a.user_id)

                # Voice pairing issues 6-digit code cleanly when window is open
                issue = rt.pairing.issue_voice_code(devid)
                self.assertTrue(issue.ok)
                self.assertIsNotNone(issue.code)
                self.assertIn("-".join(issue.code), issue.spoken_text)
                self.assertLessEqual(issue.expires_at, open_data["transfer_allowed_until"])

                # Bob claims via POST /api/portal/devices/pair
                now_dt[0] += timedelta(seconds=30)
                r_claim = router.handle(
                    method="POST",
                    raw_path="/api/portal/devices/pair",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=json.dumps({"code": issue.code}).encode("utf-8"),
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_claim.status, 200)

                # Verify atomic state post-transfer
                dev_after = rt.registry.resolve(devid)
                self.assertEqual(dev_after.owner_user_id, user_b.user_id)
                self.assertFalse(dev_after.legacy_mode)
                self.assertIsNone(dev_after.transfer_allowed_until)
                self.assertIsNone(dev_after.transfer_authorized_by)
                self.assertEqual(dev_after.nickname, "客廳主機")
                self.assertTrue(any(e.get("kind") == "portal.device.transferred" and e.get("from_user_id") == user_a.user_id and e.get("to_user_id") == user_b.user_id for e in events))

                # Device settings are preserved
                r_set_b = router.handle(
                    method="GET",
                    raw_path=f"/api/portal/devices/{devid}/settings",
                    headers={"Cookie": cookie_b},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_set_b.status, 200)
                s_b = json.loads(r_set_b.body)["settings"]
                self.assertEqual(s_b["tts_voice"], "Aoede")
                self.assertEqual(s_b["tts_speed"], 1.25)
                self.assertEqual(s_b["default_county"], "高雄市")
                self.assertEqual(s_b["system_prompt"], "請保持溫柔語氣")

                # Q2 LOCKED: A retains read-only GET /history for A's own prior rows, but is blocked (403) on DELETE & settings
                r_hist_a = router.handle(
                    method="GET",
                    raw_path=f"/api/portal/devices/{devid}/history",
                    headers={"Cookie": cookie_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_hist_a.status, 200)
                hist_a_data = json.loads(r_hist_a.body)
                self.assertEqual(hist_a_data["total"], 2)
                r_del_a = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/history",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_del_a.status, 403)
                r_set_a = router.handle(
                    method="GET",
                    raw_path=f"/api/portal/devices/{devid}/settings",
                    headers={"Cookie": cookie_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_set_a.status, 403)

                # B sees 0 of A's transcripts
                r_hist_b = router.handle(
                    method="GET",
                    raw_path=f"/api/portal/devices/{devid}/history",
                    headers={"Cookie": cookie_b},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_hist_b.status, 200)
                hist_b_data = json.loads(r_hist_b.body)
                self.assertEqual(hist_b_data["total"], 0)
                self.assertEqual(hist_b_data["items"], [])

                # B cannot delete A's turn-a1 or clear A's rows
                r_del_one = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/history/turn-a1",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_del_one.status, 404)
                self.assertEqual(json.loads(r_del_one.body)["error"]["code"], "PORTAL_TURN_NOT_FOUND")

                r_clear_b = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/history",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_clear_b.status, 200)
                self.assertEqual(json.loads(r_clear_b.body)["deleted_count"], 0)
                # Confirm A's 2 rows still untouched in DB
                self.assertEqual(
                    rt.db.scalar("SELECT COUNT(*) FROM turn_history WHERE owner_user_id = ?", (user_a.user_id,)),
                    2,
                )

                # D-13 fail-closed: member B without BYOK keys is blocked from cloud LLM/TTS quota,
                # while TTS defaults safely to offline sherpa_local with zero inherited credential!
                with self.assertRaises(PortalQuotaError) as q_llm:
                    rt.quota.resolve_llm_execution(devid)
                self.assertEqual(q_llm.exception.code, "QUOTA_BYOK_REQUIRED")
                tts_local = rt.quota.resolve_tts_target(devid)
                self.assertEqual(tts_local.mode, "sherpa_local")
                self.assertEqual(tts_local.slot_id, "none")
                with self.assertRaises(PortalQuotaError) as q_tts:
                    rt.quota.resolve_tts_target(devid, requested_provider="gemini_ai_studio")
                self.assertEqual(q_tts.exception.code, "QUOTA_BYOK_REQUIRED")

                # B creates a new turn and transfers back B -> A: A MUST NOT see B's turn!
                rt.history.record_turn(
                    turn_id="turn-b1",
                    user_id=user_b.user_id,
                    devid=devid,
                    sid="s3",
                    transcript="B 的隱私對話",
                    reply_text="B 的回覆",
                )
                rt.registry.open_transfer_window(devid, actor_user_id=user_b.user_id, ttl_s=600)
                iss_back = rt.pairing.issue_voice_code(devid)
                self.assertTrue(iss_back.ok)
                rt.pairing.claim_device_code(user_id=user_a.user_id, code=iss_back.code, client_ip="127.0.0.1")

                rows_a_final, total_a_final = rt.history.search(user_id=user_a.user_id, devid=devid)
                self.assertEqual(total_a_final, 2)
                self.assertEqual({r.turn_id for r in rows_a_final}, {"turn-a1", "turn-a2"})
                self.assertNotIn("turn-b1", {r.turn_id for r in rows_a_final})
            finally:
                rt.close()

    def test_non_disruption_wrong_code_expired_window_and_cancel_window(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp, legacy_single_device=False)
            now_dt = [datetime(2026, 12, 3, 15, 0, 0, tzinfo=timezone.utc)]
            mono_t = [5000.0]
            clk = lambda: now_dt[0]
            db = PortalDatabase(cfg.portal.db_path)
            auth = AuthService(db, now_fn=clk)
            registry = DeviceRegistry(db, cfg, now_fn=clk)
            pairing = PairingService(
                db,
                registry,
                hmac_key=secrets.token_bytes(32),
                issue_limiter=SlidingWindowRateLimiter(max_attempts=3, window_s=900.0, now_fn=lambda: mono_t[0]),
                claim_limiter=SlidingWindowRateLimiter(max_attempts=10, window_s=900.0, now_fn=lambda: mono_t[0]),
                now_fn=clk,
            )
            try:
                user_a = auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                user_b = auth.create_user("bob", "BobPass!1234", role="member", host_quota_entitled=False)
                devid = "dev-nondisrupt"
                registry.bind_device(devid, user_id=user_a.user_id)

                # 1. Open window & issue code C1 -> wrong code keeps A's ownership untouched
                registry.open_transfer_window(devid, actor_user_id=user_a.user_id, ttl_s=600)
                iss1 = pairing.issue_voice_code(devid)
                self.assertTrue(iss1.ok)
                wrong = "000000" if iss1.code != "000000" else "999999"
                with self.assertRaises(PortalValidationError) as bad:
                    pairing.claim_device_code(user_id=user_b.user_id, code=wrong, client_ip="10.200.0.1")
                self.assertEqual(bad.exception.code, "PAIR_INVALID_CODE")
                self.assertEqual(registry.get_owner(devid).user_id, user_a.user_id)

                # 2. A cancels transfer window -> invalidates C1 & clears window
                cancelled = registry.cancel_transfer_window(devid, actor_user_id=user_a.user_id)
                self.assertIsNone(cancelled.transfer_allowed_until)
                self.assertIsNone(cancelled.transfer_authorized_by)
                with self.assertRaises(PortalConflictError) as after_cancel:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss1.code, client_ip="10.200.0.2")
                self.assertEqual(after_cancel.exception.http_status, 409)
                self.assertEqual(after_cancel.exception.code, "PAIR_DEVICE_ALREADY_OWNED")
                self.assertEqual(registry.get_owner(devid).user_id, user_a.user_id)

                # Even opening a fresh window later does NOT resurrect cancelled code C1
                registry.open_transfer_window(devid, actor_user_id=user_a.user_id, ttl_s=60)
                with self.assertRaises(PortalValidationError) as stale_c1:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss1.code, client_ip="10.200.0.3")
                self.assertEqual(stale_c1.exception.code, "PAIR_INVALID_CODE")

                # 3. Issue code C2 inside 60s window -> C2 expires with window after +61s
                iss2 = pairing.issue_voice_code(devid)
                self.assertTrue(iss2.ok)
                self.assertEqual(iss2.expires_at, registry.resolve(devid).transfer_allowed_until)
                now_dt[0] += timedelta(seconds=61)
                with self.assertRaises(PortalConflictError) as after_exp:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss2.code, client_ip="10.200.0.4")
                self.assertEqual(after_exp.exception.http_status, 409)
                self.assertEqual(after_exp.exception.code, "PAIR_DEVICE_ALREADY_OWNED")
                # After expiry, voice pairing again refuses with SPOKEN_ALREADY_OWNED
                refused = pairing.issue_voice_code(devid)
                self.assertFalse(refused.ok)
                self.assertTrue(refused.already_owned)
                self.assertEqual(registry.get_owner(devid).user_id, user_a.user_id)

                # 4. 5-minute code expires before 15-min/10-min window -> 410 PAIR_CODE_EXPIRED, A keeps ownership
                mono_t[0] += 1000.0  # reset rate limiter window cleanly
                registry.open_transfer_window(devid, actor_user_id=user_a.user_id, ttl_s=600)
                iss3 = pairing.issue_voice_code(devid)
                now_dt[0] += timedelta(seconds=301)
                with self.assertRaises(PortalGoneError) as code_exp:
                    pairing.claim_device_code(user_id=user_b.user_id, code=iss3.code, client_ip="10.200.0.5")
                self.assertEqual(code_exp.exception.http_status, 410)
                self.assertEqual(code_exp.exception.code, "PAIR_CODE_EXPIRED")
                self.assertEqual(registry.get_owner(devid).user_id, user_a.user_id)
            finally:
                db.close()

    def test_idor_and_csrf_and_ttl_validation_on_transfer_endpoints(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp, legacy_single_device=False)
            events: list[dict] = []
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32), log_fn=events.append)
            router = PortalRouter(rt)
            try:
                user_a = rt.auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                rt.credentials.save_credential(
                    user_id=user_a.user_id,
                    provider_id="gemini_ai_studio",
                    api_key="AIzaSyAliceTransfer1234",
                )
                inv = rt.auth.create_invite(created_by_user_id=user_a.user_id)
                user_b = rt.auth.register_with_invite(invite_code=inv["code"], username="bob", password="BobPass!1234")
                devid = "dev-idor-check"
                rt.registry.bind_device(devid, user_id=user_a.user_id)

                cookie_a, csrf_a = _login_session(router, "alice", "AlicePass!123")
                cookie_b, csrf_b = _login_session(router, "bob", "BobPass!1234")

                # Missing CSRF blocked (403)
                r_nocsrf = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "Content-Type": "application/json"},
                    body=b"{}",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_nocsrf.status, 403)

                # Bob cannot open or cancel Alice's transfer window (403 IDOR)
                r_bob_open = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=b"{}",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_bob_open.status, 403)
                self.assertEqual(json.loads(r_bob_open.body)["error"]["code"], "PORTAL_TENANT_FORBIDDEN")

                r_bob_del = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_bob_del.status, 403)
                self.assertTrue(any(e.get("kind") == "portal.security.idor_blocked" and e.get("user_id") == user_b.user_id for e in events))

                # Invalid ttl_s rejected (400), out-of-range clamped to 60..900
                r_bad_ttl = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    body=b'{"ttl_s": true}',
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_bad_ttl.status, 400)

                rt.registry.open_transfer_window(devid, actor_user_id=user_a.user_id, ttl_s=5)
                self.assertTrue(any(e.get("kind") == "portal.device.transfer_opened" and e.get("ttl_s") == 60 for e in events))
                rt.registry.open_transfer_window(devid, actor_user_id=user_a.user_id, ttl_s=9999)
                self.assertTrue(any(e.get("kind") == "portal.device.transfer_opened" and e.get("ttl_s") == 900 for e in events))

                # Cancel via DELETE works for owner
                r_cancel = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_cancel.status, 200)
                self.assertTrue(json.loads(r_cancel.body)["ok"])
            finally:
                rt.close()

    def test_direct_transfer_code_issue_claim_cancel_and_voice_compat(self):
        with _ScratchDir() as tmp:
            cfg = _make_cfg(tmp, legacy_single_device=False)
            now_dt = [datetime(2026, 12, 4, 2, 30, 0, tzinfo=timezone.utc)]
            clk = lambda: now_dt[0]
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            rt.registry._now_fn = clk
            rt.pairing._now_fn = clk
            rt.telemetry._now_fn = clk
            router = PortalRouter(rt)
            try:
                user_a = rt.auth.create_user("alice", "AlicePass!123", role="owner", host_quota_entitled=True)
                rt.credentials.save_credential(
                    user_id=user_a.user_id,
                    provider_id="gemini_ai_studio",
                    api_key="AIzaSyAliceTransfer1234",
                )
                inv = rt.auth.create_invite(created_by_user_id=user_a.user_id)
                user_b = rt.auth.register_with_invite(invite_code=inv["code"], username="bob", password="BobPass!1234")
                devid = "dev-direct-transfer"
                rt.registry.bind_device(devid, user_id=user_a.user_id)
                rt.history.record_turn(
                    turn_id="turn-direct-a1",
                    user_id=user_a.user_id,
                    devid=devid,
                    sid="s-dir-1",
                    transcript="Alice 私密問題",
                    reply_text="Alice 私密回覆",
                )

                cookie_a, csrf_a = _login_session(router, "alice", "AlicePass!123")
                cookie_b, csrf_b = _login_session(router, "bob", "BobPass!1234")

                # 1. POST /transfer-window immediately issues a 6-digit transfer_code aligned to 600s TTL
                r_open = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    body=b'{"ttl_s": 600}',
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_open.status, 200)
                open_data = json.loads(r_open.body)
                code1 = open_data.get("transfer_code")
                self.assertRegex(str(code1), r"^\d{6}$")
                self.assertEqual(open_data.get("transfer_code_ttl_s"), 600)
                self.assertIsNotNone(open_data.get("transfer_allowed_until"))

                # Plaintext transfer code is never persisted in devices table or GET /devices response
                dev_sql = rt.db.fetchone("SELECT * FROM devices WHERE devid = ?", (devid,))
                self.assertNotIn(code1, json.dumps(dict(dev_sql)))
                r_dash = router.handle("GET", "/api/portal/devices", headers={"Cookie": cookie_a}, remote_ip="127.0.0.1")
                self.assertEqual(r_dash.status, 200)
                self.assertNotIn(code1, r_dash.body.decode("utf-8"))

                # 2. DELETE /transfer-window invalidates code1 fail-closed (even if window is reopened later)
                r_cancel = router.handle(
                    method="DELETE",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
                    body=b"",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_cancel.status, 200)
                r_claim_cancelled = router.handle(
                    method="POST",
                    raw_path="/api/portal/devices/pair",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=json.dumps({"code": code1}).encode("utf-8"),
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_claim_cancelled.status, 409)
                self.assertEqual(json.loads(r_claim_cancelled.body)["error"]["code"], "PAIR_DEVICE_ALREADY_OWNED")
                self.assertEqual(rt.registry.get_owner(devid).user_id, user_a.user_id)

                # 3. Re-open window -> direct code works at 450s (> 300s voice TTL, <= 600s window) without speaking!
                r_open2 = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    body=b"{}",
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_open2.status, 200)
                open2_data = json.loads(r_open2.body)
                code2 = open2_data["transfer_code"]
                self.assertRegex(str(code2), r"^\d{6}$")
                self.assertEqual(open2_data["transfer_code_ttl_s"], 600)

                # Old cancelled code1 cannot be used even inside a new open window
                r_claim_stale = router.handle(
                    method="POST",
                    raw_path="/api/portal/devices/pair",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=json.dumps({"code": code1}).encode("utf-8"),
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_claim_stale.status, 400)
                self.assertEqual(json.loads(r_claim_stale.body)["error"]["code"], "PAIR_INVALID_CODE")

                now_dt[0] += timedelta(seconds=450)
                r_claim_b = router.handle(
                    method="POST",
                    raw_path="/api/portal/devices/pair",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=json.dumps({"code": code2}).encode("utf-8"),
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_claim_b.status, 200)
                self.assertEqual(rt.registry.get_owner(devid).user_id, user_b.user_id)
                self.assertEqual(
                    rt.db.scalar("SELECT COUNT(*) FROM pairing_codes WHERE devid = ? AND claimed_at IS NULL", (devid,)),
                    0,
                )

                # Q2 LOCKED: History remains isolated between A and B; A keeps read-only access to A's prior rows
                _, total_b = rt.history.search(user_id=user_b.user_id, devid=devid)
                self.assertEqual(total_b, 0)
                _, total_a_ro = rt.history.search(user_id=user_a.user_id, devid=devid)
                self.assertEqual(total_a_ro, 1)
                with self.assertRaises(PortalForbiddenError):
                    rt.history.clear_device(user_id=user_a.user_id, devid=devid)
                self.assertEqual(
                    rt.db.scalar("SELECT COUNT(*) FROM turn_history WHERE owner_user_id = ?", (user_a.user_id,)),
                    1,
                )

                # 4. Transfer back B -> A using voice-initiated 「進行配對」 during an open transfer window
                r_open_b = router.handle(
                    method="POST",
                    raw_path=f"/api/portal/devices/{devid}/transfer-window",
                    headers={"Cookie": cookie_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                    body=b'{"ttl_s": 600}',
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_open_b.status, 200)
                voice_issue = rt.pairing.issue_voice_code(devid)
                self.assertTrue(voice_issue.ok)
                self.assertRegex(str(voice_issue.code), r"^\d{6}$")
                r_claim_a = router.handle(
                    method="POST",
                    raw_path="/api/portal/devices/pair",
                    headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    body=json.dumps({"code": voice_issue.code}).encode("utf-8"),
                    remote_ip="127.0.0.1",
                    is_tls_conn=False,
                )
                self.assertEqual(r_claim_a.status, 200)
                self.assertEqual(rt.registry.get_owner(devid).user_id, user_a.user_id)
                _, total_a = rt.history.search(user_id=user_a.user_id, devid=devid)
                self.assertEqual(total_a, 1)

                # Portal static JS renders transfer_code + copy button + voice fallback hint cleanly
                r_js = router.handle("GET", "/portal/static/settings_ctrl.js")
                self.assertEqual(r_js.status, 200)
                js_txt = r_js.body.decode("utf-8")
                self.assertIn("res.transfer_code", js_txt)
                self.assertIn("複製配對碼", js_txt)
                self.assertIn("進行配對", js_txt)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
