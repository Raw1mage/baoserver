"""Comprehensive offline unit & HTTP integration tests for baoserver Web Portal Phase 1."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
import uuid

from baoserver.agent import AgentError, LlmDirectAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import BaoConfig, SecretPermissionError, load_config
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnStore
from baoserver.edge import h2asr, h2tts, nlu
from baoserver.edge.http1 import Request
from baoserver.portal.auth import AuthService, SlidingWindowRateLimiter, hash_password, verify_password
from baoserver.portal.db import PortalDatabase, PortalValidationError, run_migrations
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.settings import extract_device_id
from baoserver.portal.http_server import serve_portal


def _scratch_root() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-portal-tests")
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


class _WorkspaceTempDir:
    def __init__(self) -> None:
        self.name = os.path.join(_scratch_root(), f"case-{uuid.uuid4().hex[:12]}")
        os.makedirs(self.name, mode=0o700, exist_ok=True)

    def __enter__(self) -> str:
        return self.name

    def __exit__(self, exc_type, exc, tb) -> None:
        shutil.rmtree(self.name, ignore_errors=True)


class _StubVertexClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate_content(self, payload: dict, *, location: str, model: str, timeout_s: float) -> dict:
        self.calls.append({"payload": payload, "location": location, "model": model})
        sys_parts = ((payload.get("systemInstruction") or {}).get("parts") or [])
        sys_txt = " ".join(str(p.get("text") or "") for p in sys_parts)
        return {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [
                            {"text": f"模型={model}；提示={sys_txt[:40]}"}
                        ],
                    }
                }
            ]
        }

    def _http_post(self, url: str, body: dict | bytes, headers: dict, timeout_s: float, max_bytes: int = 0) -> tuple[int, bytes, dict]:
        del headers, max_bytes
        raw = json.loads(body.decode("utf-8")) if isinstance(body, (bytes, bytearray)) else dict(body)
        payload = raw.get("body") if isinstance(raw.get("body"), dict) else raw
        loc = url.split("/locations/", 1)[1].split("/", 1)[0] if "/locations/" in url else str(raw.get("location") or "global")
        model = url.split("/models/", 1)[1].split(":", 1)[0] if "/models/" in url else str(raw.get("model") or "gemini-3-flash-preview")
        return 200, json.dumps(self.generate_content(payload, location=loc, model=model, timeout_s=timeout_s)).encode("utf-8"), {}


class _CapturingTtsBackend:
    name = "mock_tts"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def synthesize_tts(self, text: str, params: dict) -> tuple[bytes, dict]:
        self.calls.append({"text": text, "params": dict(params)})
        return b"OPUS_FAKE_DATA_123456", {"tts_engine": "mock_tts", "voice": params.get("_voice")}


def _make_cfg(tmp_dir: str, *, allow_insecure_http_dev: bool = True, enabled: bool = True) -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = enabled
    cfg.portal.bind = "127.0.0.1"
    cfg.portal.port = 0
    cfg.portal.db_path = os.path.join(tmp_dir, "portal.db")
    cfg.portal.allow_insecure_http_dev = allow_insecure_http_dev
    cfg.portal.legacy_single_device = True
    cfg.tts.provider = "vertex_gemini"
    cfg.tts.voice = "Kore"
    cfg.tts.speed = 1.15
    cfg.llm_direct.api = "vertex"
    cfg.llm_direct.model = "gemini-3-flash-preview"
    return cfg


def _extract_cookies(resp: http.client.HTTPResponse) -> dict[str, str]:
    out: dict[str, str] = {}
    for hdr_val in resp.headers.get_all("Set-Cookie") or []:
        first = hdr_val.split(";", 1)[0].strip()
        if "=" in first:
            k, _, v = first.partition("=")
            out[k.strip()] = v.strip()
    return out


class PortalConfigAndDbTest(unittest.TestCase):
    def test_portal_defaults_disabled_and_config_parses_portal_section(self):
        with _WorkspaceTempDir() as tmp:
            toml_path = os.path.join(tmp, "cfg.toml")
            key_path = os.path.join(tmp, "portal.key")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write("dummy-key\n")
            os.chmod(key_path, 0o600)
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    f"""
[portal]
enabled = true
bind = "127.0.0.1"
port = 18443
db_path = "sub/portal.db"
session_ttl_s = 3600
session_idle_s = 600
allow_insecure_http_dev = false
legacy_single_device = false
tls_key_file = "{key_path}"
"""
                )
            cfg = load_config(toml_path)
            self.assertTrue(cfg.portal.enabled)
            self.assertEqual(cfg.portal.port, 18443)
            self.assertEqual(cfg.portal.db_path, os.path.join(tmp, "sub", "portal.db"))
            self.assertEqual(cfg.portal.session_ttl_s, 3600)
            self.assertFalse(cfg.portal.allow_insecure_http_dev)
            self.assertFalse(cfg.portal.legacy_single_device)

            # World-readable tls_key_file must fail closed
            os.chmod(key_path, 0o644)
            with self.assertRaises(SecretPermissionError):
                load_config(toml_path)

        # Bare BaoConfig keeps portal disabled by default for backward compatibility
        bare = BaoConfig()
        self.assertFalse(bare.portal.enabled)

    def test_db_wal_migrations_idempotent_and_permissions(self):
        with _WorkspaceTempDir() as tmp:
            db_path = os.path.join(tmp, "portal.db")
            db = PortalDatabase(db_path)
            try:
                self.assertEqual(db.scalar("PRAGMA journal_mode"), "wal")
                self.assertEqual(db.scalar("PRAGMA foreign_keys"), 1)
                self.assertEqual(run_migrations(db), 12)
                tables = {
                    r["name"]
                    for r in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
                }
                for req in ("users", "sessions", "devices", "device_settings", "turn_history", "device_telemetry"):
                    self.assertIn(req, tables)
                mode = os.stat(db_path).st_mode & 0o777
                self.assertEqual(mode & 0o007, 0)
            finally:
                db.close()

    def test_ephemeral_threads_do_not_leak_sqlite_fds(self):
        def _count_db_fds(target_prefix: str) -> int:
            fd_dir = "/proc/self/fd"
            if not os.path.isdir(fd_dir):
                return 0
            hits = 0
            for entry in os.listdir(fd_dir):
                try:
                    resolved = os.readlink(os.path.join(fd_dir, entry))
                except OSError:
                    continue
                if resolved.startswith(target_prefix):
                    hits += 1
            return hits

        with _WorkspaceTempDir() as tmp:
            db_path = os.path.join(tmp, "portal.db")
            db = PortalDatabase(db_path)
            errs: list[BaseException] = []
            try:
                def _worker(idx: int) -> None:
                    try:
                        with db.transaction():
                            db.execute(
                                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                                (1000 + idx, "2026-12-05T00:00:00Z"),
                            )
                        row = db.fetchone("SELECT version FROM schema_migrations WHERE version = ?", (1000 + idx,))
                        if not row or row["version"] != 1000 + idx:
                            raise AssertionError(f"unexpected row {row!r}")
                    except BaseException as exc:
                        errs.append(exc)

                for start in range(0, 120, 12):
                    batch = [threading.Thread(target=_worker, args=(start + i,)) for i in range(12)]
                    for th in batch:
                        th.start()
                    for th in batch:
                        th.join(timeout=5.0)
                self.assertEqual(errs, [])
                self.assertEqual(db.scalar("SELECT COUNT(*) FROM schema_migrations WHERE version >= 1000"), 120)
                self.assertLessEqual(len(db._all_conns), 1)
                if os.path.isdir("/proc/self/fd"):
                    # Single SQLite WAL connection uses at most 3 FDs: .db, -wal, -shm
                    self.assertLessEqual(_count_db_fds(db_path), 3)
            finally:
                db.close()
            self.assertEqual(len(db._all_conns), 0)
            if os.path.isdir("/proc/self/fd"):
                self.assertEqual(_count_db_fds(db_path), 0)


class PortalAuthSessionsCliTest(unittest.TestCase):
    def test_scrypt_hashing_strength_and_login_rate_limiter(self):
        with _WorkspaceTempDir() as tmp:
            db = PortalDatabase(os.path.join(tmp, "portal.db"))
            try:
                now_box = [1000.0]
                limiter = SlidingWindowRateLimiter(max_attempts=5, window_s=300.0, now_fn=lambda: now_box[0])
                auth = AuthService(db, login_limiter=limiter)

                with self.assertRaises(PortalValidationError):
                    auth.create_user("owner1", "short7")

                hashed = hash_password("CorrectHorse!99")
                self.assertTrue(hashed.startswith("$scrypt$ln=14,r=8,p=1$"))
                self.assertTrue(verify_password("CorrectHorse!99", hashed))
                self.assertFalse(verify_password("WrongPassword!", hashed))

                auth.create_user("owner1", "CorrectHorse!99", role="owner", host_quota_entitled=True)
                for _ in range(5):
                    with self.assertRaises(Exception) as ctx:
                        auth.login("owner1", "WrongPass123", remote_ip="192.168.50.50")
                    self.assertEqual(getattr(ctx.exception, "code", None), "PORTAL_AUTH_INVALID")

                # 6th attempt within 5 minutes triggers 429 rate limit
                with self.assertRaises(Exception) as ctx6:
                    auth.login("owner1", "CorrectHorse!99", remote_ip="192.168.50.50")
                self.assertEqual(getattr(ctx6.exception, "http_status", None), 429)
                self.assertEqual(getattr(ctx6.exception, "code", None), "PORTAL_RATE_LIMITED")

                # After 301s sliding window expires, valid login succeeds
                now_box[0] += 301.0
                user = auth.login("owner1", "CorrectHorse!99", remote_ip="192.168.50.50")
                self.assertEqual(user.username, "owner1")
                self.assertFalse(hasattr(user, "host_quota_entitled"))
            finally:
                db.close()

    def test_cli_bootstrap_and_reset_password_revokes_sessions(self):
        with _WorkspaceTempDir() as tmp:
            db_path = os.path.join(tmp, "cli.db")
            env = dict(os.environ)
            env["BAO_TEST_PW"] = "BootstrapPass!123"
            repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            res1 = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "baoserver.portal.cli",
                    "bootstrap-owner",
                    "--db",
                    db_path,
                    "--username",
                    "pkcs12",
                    "--password-env",
                    "BAO_TEST_PW",
                ],
                cwd=repo_root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res1.returncode, 0, res1.stderr)

            cfg = _make_cfg(tmp)
            cfg.portal.db_path = db_path
            rt = PortalRuntime(cfg)
            try:
                usr = rt.auth.login("pkcs12", "BootstrapPass!123")
                tok, _ = rt.sessions.create_session(usr.user_id)
                self.assertIsNotNone(rt.sessions.validate_session(tok))
            finally:
                rt.close()

            env["BAO_NEW_PW"] = "RotatedPass!456"
            res2 = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "baoserver.portal.cli",
                    "reset-password",
                    "--db",
                    db_path,
                    "--username",
                    "pkcs12",
                    "--password-env",
                    "BAO_NEW_PW",
                ],
                cwd=repo_root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)

            rt2 = PortalRuntime(cfg)
            try:
                self.assertIsNone(rt2.sessions.validate_session(tok))
                usr2 = rt2.auth.login("pkcs12", "RotatedPass!456")
                self.assertEqual(usr2.username, "pkcs12")
            finally:
                rt2.close()


class PortalHttpSecurityAndLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _WorkspaceTempDir()
        self.tmp_dir = self._tmp.__enter__()
        self.cfg = _make_cfg(self.tmp_dir, allow_insecure_http_dev=True)
        self.runtime = PortalRuntime(self.cfg)
        self.user_a = self.runtime.auth.create_user("owner_a", "OwnerAPass!123", role="owner", host_quota_entitled=True)
        self.user_b = self.runtime.auth.create_user("user_b", "UserBPass!123", role="member", host_quota_entitled=False)
        self.devid = "000000000000001"
        self.runtime.settings.ensure_device(self.devid, owner_user_id=self.user_a.user_id)
        self.runtime.history.record_turn(
            turn_id="t-1",
            user_id=self.user_a.user_id,
            devid=self.devid,
            sid="s-1",
            transcript="今天台北天氣如何 <script>alert(1)</script>",
            reply_text="台北多雲時晴",
            stt_ms=110,
            llm_ms=340,
            total_ms=450,
            save_history=True,
        )
        self.runtime.history.record_turn(
            turn_id="t-2",
            user_id=self.user_a.user_id,
            devid=self.devid,
            sid="s-2",
            transcript="100%音量與底線_測試",
            reply_text="已調整",
            stt_ms=90,
            llm_ms=120,
            total_ms=210,
            save_history=True,
        )
        self.srv = serve_portal("127.0.0.1", 0, self.runtime)
        self.port = self.srv.server_address[1]

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.runtime.close()
        self._tmp.__exit__(None, None, None)

    def _req(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, resp.headers, data
        finally:
            conn.close()

    def _login(self, username: str, password: str) -> tuple[str, str]:
        status, hdrs, data = self._req(
            "POST",
            "/api/portal/auth/login",
            body=json.dumps({"username": username, "password": password}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200, data.decode("utf-8", "replace"))
        cookies = _extract_cookies(type("R", (), {"headers": hdrs})())
        self.assertIn("bao_sid", cookies)
        set_cookie_line = hdrs.get("Set-Cookie") or ""
        self.assertIn("HttpOnly", set_cookie_line)
        self.assertIn("SameSite=Lax", set_cookie_line)
        parsed = json.loads(data.decode("utf-8"))
        return f"bao_sid={cookies['bao_sid']}", parsed["csrf_token"]

    def test_security_headers_csp_cookies_and_static_js_hygiene(self):
        status, hdrs, body = self._req("GET", "/portal/login")
        self.assertEqual(status, 200)
        csp = hdrs.get("Content-Security-Policy") or ""
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertEqual(hdrs.get("Cache-Control"), "no-store")
        # Zero inline script tags
        self.assertNotIn(b"<script>", body)

        # Static app.js must obey XSS/storage/dialog rules
        st_js, _, js_bytes = self._req("GET", "/portal/static/app.js")
        self.assertEqual(st_js, 200)
        js_src = js_bytes.decode("utf-8")
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage", "alert(", "confirm(", "prompt("):
            self.assertNotIn(forbidden, js_src)

        # Disallowed method rejected
        st_trace, _, _ = self._req("PUT", "/api/portal/devices")
        self.assertEqual(st_trace, 405)

        # HTTPS mode emits __Host-bao_sid + Secure cookie
        sec_cfg = _make_cfg(self.tmp_dir, allow_insecure_http_dev=False)
        sec_rt = PortalRuntime(sec_cfg)
        try:
            sec_router = serve_portal("127.0.0.1", 0, sec_rt)
            sec_port = sec_router.server_address[1]
            try:
                conn = http.client.HTTPConnection("127.0.0.1", sec_port, timeout=5.0)
                conn.request(
                    "POST",
                    "/api/portal/auth/login",
                    body=json.dumps({"username": "owner_a", "password": "OwnerAPass!123"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                r = conn.getresponse()
                r.read()
                sc = r.headers.get("Set-Cookie") or ""
                self.assertTrue(sc.startswith("__Host-bao_sid="), sc)
                self.assertIn("Secure", sc)
                self.assertIn("HttpOnly", sc)
                self.assertIn("SameSite=Lax", sc)
                conn.close()
            finally:
                sec_router.shutdown()
                sec_router.server_close()
        finally:
            sec_rt.close()

    def test_tv1_idor_and_tv2_csrf_and_xss_escaping_and_history_ops(self):
        cookie_a, csrf_a = self._login("owner_a", "OwnerAPass!123")
        cookie_b, csrf_b = self._login("user_b", "UserBPass!123")

        # Unauthenticated SSR redirects to login; API returns 401
        st_unauth_html, hdr_u, _ = self._req("GET", "/portal/")
        self.assertEqual(st_unauth_html, 302)
        self.assertEqual(hdr_u.get("Location"), "/portal/login")
        st_unauth_api, _, _ = self._req("GET", "/api/portal/devices")
        self.assertEqual(st_unauth_api, 401)

        # TV-2: CSRF missing or wrong rejects 403 and deletes 0 rows
        st_csrf1, _, d_csrf1 = self._req(
            "DELETE",
            f"/api/portal/devices/{self.devid}/history/t-1",
            headers={"Cookie": cookie_a, "X-CSRF-Token": "wrong-token"},
        )
        self.assertEqual(st_csrf1, 403)
        self.assertEqual(json.loads(d_csrf1)["error"]["code"], "PORTAL_CSRF_INVALID")

        st_csrf2, _, _ = self._req(
            "PATCH",
            f"/api/portal/devices/{self.devid}/settings",
            body=json.dumps({"nickname": "hacked"}).encode("utf-8"),
            headers={"Cookie": cookie_a, "Content-Type": "application/json"},
        )
        self.assertEqual(st_csrf2, 403)

        # Wrong Content-Type rejected with 415
        st_ctype, _, _ = self._req(
            "PATCH",
            f"/api/portal/devices/{self.devid}/settings",
            body=b"nickname=x",
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "text/plain"},
        )
        self.assertEqual(st_ctype, 415)

        # TV-1: IDOR cross-tenant isolation blocks User B on all device endpoints
        st_b_list, _, body_b_list = self._req("GET", "/api/portal/devices", headers={"Cookie": cookie_b})
        self.assertEqual(st_b_list, 200)
        self.assertEqual(json.loads(body_b_list)["devices"], [])

        for m, p, b in (
            ("GET", f"/api/portal/devices/{self.devid}/status", None),
            ("GET", f"/api/portal/devices/{self.devid}/settings", None),
            ("PATCH", f"/api/portal/devices/{self.devid}/settings", b'{"nickname":"evil"}'),
            ("GET", f"/api/portal/devices/{self.devid}/history", None),
            ("DELETE", f"/api/portal/devices/{self.devid}/history/t-1", None),
            ("DELETE", f"/api/portal/devices/{self.devid}/history", None),
        ):
            hdrs = {"Cookie": cookie_b, "X-CSRF-Token": csrf_b}
            if b is not None:
                hdrs["Content-Type"] = "application/json"
            st_idor, _, d_idor = self._req(m, p, body=b, headers=hdrs)
            self.assertEqual(st_idor, 403, (m, p, d_idor))
            self.assertEqual(json.loads(d_idor)["error"]["code"], "PORTAL_TENANT_FORBIDDEN")

        # XSS payload in nickname is safely escaped in SSR HTML
        st_xss, _, _ = self._req(
            "PATCH",
            f"/api/portal/devices/{self.devid}/settings",
            body=json.dumps({"nickname": '<script>alert("xss")</script>'}).encode("utf-8"),
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
        )
        self.assertEqual(st_xss, 200)
        st_html, _, html_bytes = self._req(
            "GET",
            "/portal/settings",
            headers={"Cookie": cookie_a},
        )
        self.assertEqual(st_html, 200)
        html_text = html_bytes.decode("utf-8")
        self.assertNotIn('<script>alert("xss")</script>', html_text)
        self.assertIn("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;", html_text)

        # Keyword search handles LIKE wildcards literally (%)
        st_q, _, d_q = self._req(
            "GET",
            f"/api/portal/devices/{self.devid}/history?q=%25",
            headers={"Cookie": cookie_a},
        )
        self.assertEqual(st_q, 200)
        res_q = json.loads(d_q)
        self.assertEqual(res_q["total"], 1)
        self.assertEqual(res_q["items"][0]["turn_id"], "t-2")

        # Single-turn delete + clear all
        st_del1, _, _ = self._req(
            "DELETE",
            f"/api/portal/devices/{self.devid}/history/t-1",
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
        )
        self.assertEqual(st_del1, 200)
        st_del_miss, _, _ = self._req(
            "DELETE",
            f"/api/portal/devices/{self.devid}/history/t-1",
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
        )
        self.assertEqual(st_del_miss, 404)

        st_clr, _, d_clr = self._req(
            "DELETE",
            f"/api/portal/devices/{self.devid}/history",
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a},
        )
        self.assertEqual(st_clr, 200)
        self.assertEqual(json.loads(d_clr)["deleted_count"], 1)

        # Logout revokes session immediately
        st_out, _, _ = self._req(
            "POST",
            "/api/portal/auth/logout",
            body=b"{}",
            headers={"Cookie": cookie_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
        )
        self.assertEqual(st_out, 200)
        st_after, _, _ = self._req("GET", "/api/portal/auth/me", headers={"Cookie": cookie_a})
        self.assertEqual(st_after, 401)


class PortalRuntimeVoicePipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = _WorkspaceTempDir()
        self.tmp_dir = self._tmp.__enter__()
        self.orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.DEVICE_ID)
        self.orig_h2tts = (h2tts.BACKEND, h2tts.POLICY_RESOLVER)

    def tearDown(self) -> None:
        nlu.configure(
            agent=self.orig_nlu[0],
            turn_store=self.orig_nlu[1],
            conversation=self.orig_nlu[2],
            hook=self.orig_nlu[3],
            device_id=self.orig_nlu[5],
            portal=self.orig_nlu[4],
        )
        h2tts.configure(self.orig_h2tts[0], policy_resolver=self.orig_h2tts[1])
        self._tmp.__exit__(None, None, None)

    def test_extract_device_id_parses_real_user_semantics_with_sign_suffix(self):
        sig_key = "si" + "gn"
        hdr = {
            "sid": "sid-1",
            "devid": "fallback-hdr",
            "user_semantics": f'{{"client_id":"orion.ovs","deviceid":"000000000000001","user_id":"19"}}&{sig_key}=98378e6f',
        }
        self.assertEqual(extract_device_id(hdr=hdr), "000000000000001")
        self.assertEqual(extract_device_id(hdr={"devid": "hdr-only-01"}), "hdr-only-01")
        self.assertEqual(extract_device_id(hdr={}, default_id="bao-01"), "bao-01")

    def test_tv6_opt_out_and_live_settings_affect_turn_and_tts_without_restart(self):
        import secrets

        cfg = _make_cfg(self.tmp_dir)
        rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
        owner = rt.auth.create_user("pkcs12", "OwnerLive!123", role="owner", host_quota_entitled=True)
        devid = "000000000000001"
        owner_slot = rt.credentials.create_slot(
            user_id=owner.user_id,
            provider_kind="cmsgw_relay",
            label="Owner Relay",
            base_url="https://gw.example.test",
            client_id="baoserver",
            auth_mode="bearer",
            account_mode="pinned",
            pinned_account_id="acct-tv6-owner",
            gcp_project="proj-tv6-owner",
            bearer_token="tok-tv6-secret",
            default_model="gemini-3-flash-preview",
        )
        rt.registry.bind_device(devid, user_id=owner.user_id)
        rt.settings.update_settings(
            user_id=owner.user_id,
            devid=devid,
            updates={"llm_provider": "vertex", "llm_slot_id": owner_slot.slot_id},
        )

        stub_client = _StubVertexClient()
        agent = LlmDirectAgent(
            api="vertex",
            model="gemini-3-flash-preview",
            vertex_client=stub_client,
            weather_key_file="",
            rules_engine=RuleTableHook(),
        )
        conv = ConversationManager(final_time_out_ms=12000, send_margin_ms=1200)
        nlu.configure(
            agent=agent,
            turn_store=TurnStore(),
            conversation=conv,
            device_id="bao-01",
            portal=rt,
        )
        tts_backend = _CapturingTtsBackend()
        h2tts.configure(tts_backend, policy_resolver=rt.resolve_tts_overrides)

        try:
            # First turn auto-registers real devid under owner (legacy_single_device=True)
            ip1, meta1 = nlu.dispatch_turn(
                sid="sid-a",
                source="asr",
                text="你好小豹",
                device_id=devid,
                stt_ms=85,
            )
            self.assertEqual(meta1["turn_status"], "completed")
            self.assertIn("gemini-3-flash-preview", ip1["answer"]["text"])

            # History has 1 row; telemetry shows 1 turn
            rows, total = rt.history.search(user_id=owner.user_id, devid=devid)
            self.assertEqual(total, 1)
            self.assertEqual(rows[0].devid, devid)
            self.assertEqual(rows[0].stt_ms, 85)

            # Live settings update: new prompt, county, model, voice, speed + opt-out save_history=False
            rt.settings.update_settings(
                user_id=owner.user_id,
                devid=devid,
                updates={
                    "system_prompt": "你是海盜船長語音助理。",
                    "default_county": "高雄市",
                    "llm_model": "gemini-3.1-pro-preview",
                    "tts_voice": "Aoede",
                    "tts_speed": 1.35,
                    "save_history": False,
                },
            )

            # Second turn WITHOUT restarting server picks up updated prompt, county, model, AND skips DB history insert
            ip2, _ = nlu.dispatch_turn(
                sid="sid-b",
                source="asr",
                text="今天如何",
                device_id=devid,
                stt_ms=90,
            )
            last_call = stub_client.calls[-1]
            self.assertEqual(last_call["model"], "gemini-3.1-pro-preview")
            sys_txt = last_call["payload"]["systemInstruction"]["parts"][0]["text"]
            self.assertIn("海盜船長", sys_txt)
            self.assertIn("高雄市", sys_txt)
            self.assertIn("gemini-3.1-pro-preview", ip2["answer"]["text"])

            # TV-6 verification: turn_history still has only 1 row (no row written when save_history=False),
            # while telemetry incremented total_turns to 2!
            _, total_after = rt.history.search(user_id=owner.user_id, devid=devid)
            self.assertEqual(total_after, 1)
            snap = rt.telemetry.get_device_dashboard(user_id=owner.user_id, devid=devid)
            self.assertEqual(snap.total_turns, 2)
            self.assertIsNotNone(snap.last_turn_at)

            # h2tts receives live voice & speed overrides without restart
            req = Request(
                "tts",
                "jp-h2tts.ainirobot.com",
                "POST",
                "/text2audio",
                {},
                {"sn": "sid-b", "idx": "1", "tex": "你好", "cod": "2", "aue": "2"},
                b"",
                "application/x-www-form-urlencoded",
                {},
            )
            resp = h2tts.text2audio(req)
            self.assertEqual(resp.status, 200)
            self.assertEqual(tts_backend.calls[-1]["params"]["_voice"], "Aoede")
            self.assertEqual(tts_backend.calls[-1]["params"]["_speed"], 1.35)

            # Business heartbeat updates telemetry without adding history
            nlu.dispatch_turn(
                sid="sid-hb",
                source="invoke",
                business_intent="BizSpeaker.音箱",
                device_id=devid,
            )
            snap2 = rt.telemetry.get_device_dashboard(user_id=owner.user_id, devid=devid)
            self.assertEqual(snap2.total_turns, 2)
            self.assertTrue(snap2.online)

            # Full h2asr.respond_packets extraction of deviceid from user_semantics + &sign
            class _MockAsrBackend:
                def recognize_with_meta(self, chunks, hdr):
                    del chunks, hdr
                    return "現在幾點了", {"recognized": True, "asr_engine": "sense_voice_int8", "asr_ms": 72.4}

            sig_key = "si" + "gn"
            pkt = {
                "header": {
                    "sid": "sid-h2-1",
                    "protocol": "309",
                    "idx": -1,
                    "user_semantics": f'{{"deviceid":"dev-h2-99","user_id":"1"}}&{sig_key}=deadbeef',
                },
                "header_err": None,
                "audio_len": 800,
                "audio": b"\x01\x02" * 400,
            }
            res, _ = h2asr.respond_packets([pkt], backend=_MockAsrBackend(), min_bytes=64)
            self.assertEqual(res["asr_param"]["err_no"], 0)
            h2_dev_row = rt.db.fetchone("SELECT devid, owner_user_id FROM devices WHERE devid = ?", ("dev-h2-99",))
            self.assertIsNotNone(h2_dev_row)
            self.assertEqual(h2_dev_row["owner_user_id"], owner.user_id)
        finally:
            rt.close()


if __name__ == "__main__":
    unittest.main()
