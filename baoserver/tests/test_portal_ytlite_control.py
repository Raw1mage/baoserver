"""Integration & security test suite for baoserver/ytlite-control (TV-1..TV-10, schema v5, RBAC, hot-reload)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import unittest
import urllib.parse

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from baoserver.agent.llm_direct import LlmDirectAgent  # noqa: E402
from baoserver.core.config import BaoConfig, ConfigError, YtliteConfig, load_config  # noqa: E402
from baoserver.core.turns import TurnRequest  # noqa: E402
from baoserver.edge import http1, nlu  # noqa: E402
import baoserver.main as bao_main  # noqa: E402
from baoserver.portal.db import PortalDatabase, PortalForbiddenError, run_migrations  # noqa: E402
from baoserver.portal.runtime import PortalRuntime  # noqa: E402
from baoserver.portal.web_app import PortalRouter  # noqa: E402
from baoserver.providers.media.ytlite import MediaTrack, YtliteClient, YtliteError  # noqa: E402


class _ScratchDir:
    def __init__(self) -> None:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
        root = os.path.join(base, "scratch", "baoserver-test-ytlite-ctrl")
        os.makedirs(root, mode=0o700, exist_ok=True)
        self.path = os.path.join(root, f"run-{os.getpid()}-{secrets.token_hex(6)}")
        os.makedirs(self.path, mode=0o700, exist_ok=True)

    def __enter__(self) -> str:
        return self.path

    def __exit__(self, exc_type, exc, tb) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def _write_token_file(tmp: str, token: str = "yt-file-secret-001", mode: int = 0o640) -> str:
    path = os.path.join(tmp, "ytlite.token")
    with open(path, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    os.chmod(path, mode)
    return path


def _write_master_key(tmp: str) -> str:
    path = os.path.join(tmp, "portal-master.key")
    with open(path, "wb") as f:
        f.write(secrets.token_bytes(32))
    os.chmod(path, 0o600)
    return path


class _MockYtliteUpstream:
    def __init__(self, expected_token: str = "yt-file-secret-001") -> None:
        self.expected_token = expected_token
        self.mode = "ok"
        self.search_calls: list[dict[str, str]] = []
        self.audio_calls: list[dict[str, str]] = []
        self.sample_bytes = b"\x00\x00\x00\x20ftypM4A " + b"A" * 2048
        self.srv = self._start()
        self.base_url = f"http://127.0.0.1:{self.srv.server_port}"

    def _start(self) -> ThreadingHTTPServer:
        parent = self

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _auth_ok(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {parent.expected_token}"

            def do_HEAD(self):
                if self.path.startswith("/api/audio/"):
                    parent.audio_calls.append({"method": "HEAD", "path": self.path, "auth": self.headers.get("Authorization", "")})
                    if not self._auth_ok():
                        self.send_response(401)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(parent.sample_bytes)))
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                split = urllib.parse.urlsplit(self.path)
                if split.path == "/api/audio/search":
                    qs = urllib.parse.parse_qs(split.query)
                    auth = self.headers.get("Authorization", "")
                    parent.search_calls.append({"q": (qs.get("q") or [""])[0], "auth": auth, "mode": parent.mode})
                    if parent.mode == "leak_401" or not self._auth_ok():
                        msg = f"unauthorized token={parent.expected_token}".encode("utf-8")
                        self.send_response(401)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(msg)))
                        self.end_headers()
                        self.wfile.write(msg)
                        return
                    if parent.mode == "live_only":
                        results = [{"videoId": "live01AAAAA", "title": "24H Live", "lengthSeconds": 0, "liveNow": True}]
                    else:
                        results = [
                            {"videoId": "live01AAAAA", "title": "News Live", "author": "Live", "lengthSeconds": 0, "liveNow": True},
                            {"videoId": "vidShort001", "title": "Short Clip", "author": "Clip", "lengthSeconds": 30, "liveNow": False},
                            {"videoId": "vidTrack001", "title": "理財達人秀 2026", "author": "財經頻道", "lengthSeconds": 1800, "liveNow": False},
                            {"videoId": "vidTrack002", "title": "稻香", "author": "周杰倫", "lengthSeconds": 223, "liveNow": False},
                            {"videoId": "vidTrack003", "title": "晴天", "author": "周杰倫", "lengthSeconds": 269, "liveNow": False},
                        ]
                    body = json.dumps({"results": results}, ensure_ascii=False).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith("/api/audio/"):
                    parent.audio_calls.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization", "")})
                    if not self._auth_ok():
                        self.send_response(401)
                        self.end_headers()
                        return
                    data = parent.sample_bytes
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return

                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _setup_cfg(tmp: str, *, ytlite_enabled: bool = True, upstream_url: str = "http://192.168.50.41:1214", tok_file: str = "", master_key_file: str = "") -> BaoConfig:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(tmp, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.portal.legacy_single_device = False
    cfg.portal.master_key_file = master_key_file
    cfg.ytlite.enabled = ytlite_enabled
    cfg.ytlite.engine_mode = "external_ytlite"
    cfg.ytlite.base_url = upstream_url
    cfg.ytlite.public_base_url = "http://192.168.50.12"
    cfg.ytlite.token_file = tok_file
    cfg.ytlite.probe_rate_limit_rpm = 3
    return cfg


def _login(router: PortalRouter, username: str, password: str) -> tuple[str, str]:
    r_login_page = router.handle("GET", "/portal/login")
    pre_csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', r_login_page.body.decode()).group(1)
    pre_cookie = r_login_page.cookies[0].split(";", 1)[0]
    resp = router.handle(
        "POST",
        "/api/portal/auth/login",
        headers={"Content-Type": "application/json", "Cookie": pre_cookie, "X-CSRF-Token": pre_csrf},
        body=json.dumps({"username": username, "password": password}).encode("utf-8"),
    )
    assert resp.status == 200, resp.body
    data = json.loads(resp.body)
    sess_cookie = resp.cookies[0].split(";", 1)[0]
    return sess_cookie, data["csrf_token"]


def _make_turn_req(text: str, *, device_id: str, sid: str) -> TurnRequest:
    return TurnRequest.from_dict(
        {
            "turn_id": f"t-{sid}",
            "session": {"id": sid, "turn": 1},
            "device": {"id": device_id},
            "transcript": {"text": text},
            "context": {},
        }
    )


class PortalYtliteControlTest(unittest.TestCase):
    def test_v4_to_v5_idempotent_migration_preserves_existing_data(self):
        with _ScratchDir() as tmp:
            db_path = os.path.join(tmp, "portal.db")
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                INSERT INTO schema_migrations VALUES (1,'t'),(2,'t'),(3,'t'),(4,'t');
                CREATE TABLE users (user_id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'owner', host_quota_entitled INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                INSERT INTO users VALUES ('u1','owner1','h','owner',1,'t','t');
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
                tables = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")}
                self.assertIn("ytlite_settings", tables)
                self.assertIn("ytlite_audit_log", tables)
                self.assertEqual(db.fetchone("SELECT username FROM users WHERE user_id='u1'")["username"], "owner1")
            finally:
                db.close()

    def test_toml_config_new_fields_and_bounds(self):
        with _ScratchDir() as tmp:
            tpath = os.path.join(tmp, "bad.toml")
            with open(tpath, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nmember_access = "admin_all"\n')
            with self.assertRaises(ConfigError):
                load_config(tpath, require_config=True)

            with open(tpath, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nmin_duration_s = 500\nmax_duration_s = 100\n')
            with self.assertRaises(ConfigError):
                load_config(tpath, require_config=True)

            with open(tpath, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nenabled = false\nskip_live = false\nmin_duration_s = 60\nmember_access = "all_users"\n')
            cfg = load_config(tpath, require_config=True)
            self.assertFalse(cfg.ytlite.skip_live)
            self.assertEqual(cfg.ytlite.min_duration_s, 60)
            self.assertEqual(cfg.ytlite.member_access, "all_users")

    def test_tv1_tv2_tv3_tv4_rbac_csrf_ssrf_and_bounds(self):
        with _ScratchDir() as tmp:
            mkey = _write_master_key(tmp)
            tok = _write_token_file(tmp)
            cfg = _setup_cfg(tmp, ytlite_enabled=True, tok_file=tok, master_key_file=mkey)
            rt = PortalRuntime(cfg)
            try:
                owner = rt.auth.create_user("owner1", "strong-owner-password", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                rt.auth.register_with_invite(invite_code=inv["code"], username="rawmember", password="strong-member-password")
                router = PortalRouter(rt)

                c_owner, csrf_owner = _login(router, "owner1", "strong-owner-password")
                c_mem, csrf_mem = _login(router, "rawmember", "strong-member-password")

                # TV-1: owner sees 2-group 7-item sidebar; member denied 403 PORTAL_OWNER_REQUIRED on /portal/admin & /portal/ytlite
                r_dash_owner = router.handle("GET", "/portal/", headers={"Cookie": c_owner})
                owner_dash_html = r_dash_owner.body.decode("utf-8")
                self.assertIn("/portal/admin", owner_dash_html)
                self.assertIn("系統管理", owner_dash_html)
                self.assertIn("系統資訊", owner_dash_html)
                self.assertNotIn(">ytlite 媒體<", owner_dash_html)
                r_dash_mem = router.handle("GET", "/portal/", headers={"Cookie": c_mem})
                self.assertNotIn("/portal/admin", r_dash_mem.body.decode("utf-8"))
                self.assertNotIn("系統管理", r_dash_mem.body.decode("utf-8"))
                r_yt_own = router.handle("GET", "/portal/ytlite", headers={"Cookie": c_owner})
                self.assertEqual(r_yt_own.status, 302)
                self.assertEqual(r_yt_own.headers["Location"], "/portal/admin#ytlite")

                for method, path in (
                    ("GET", "/portal/admin"),
                    ("GET", "/portal/ytlite"),
                    ("GET", "/api/portal/admin/ytlite/config"),
                    ("POST", "/api/portal/admin/ytlite/test"),
                ):
                    hdrs = {"Cookie": c_mem, "X-CSRF-Token": csrf_mem}
                    if method == "POST":
                        hdrs["Content-Type"] = "application/json"
                    resp_m = router.handle(method, path, headers=hdrs, body=b"{}" if method == "POST" else b"")
                    self.assertEqual(resp_m.status, 403)
                    self.assertEqual(json.loads(resp_m.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                # TV-2: CSRF mismatch rejects mutation cleanly
                r_bad_csrf = router.handle(
                    "PUT",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": "invalid-csrf", "Content-Type": "application/json"},
                    body=json.dumps({"enabled": False}).encode("utf-8"),
                )
                self.assertEqual(r_bad_csrf.status, 403)
                self.assertEqual(json.loads(r_bad_csrf.body)["error"]["code"], "PORTAL_CSRF_INVALID")
                self.assertTrue(rt.ytlite_coordinator.is_enabled())

                # TV-3: SSRF metadata endpoints rejected while LAN HTTP accepted
                for bad_url in (
                    "http://169.254.169.254/latest",
                    "http://metadata.google.internal",
                    "http://user:pass@192.168.50.41:1214",
                    "ftp://192.168.50.41",
                ):
                    r_bad_u = router.handle(
                        "PUT",
                        "/api/portal/admin/ytlite/config",
                        headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                        body=json.dumps({"base_url": bad_url}).encode("utf-8"),
                    )
                    self.assertEqual(r_bad_u.status, 400, bad_url)
                    self.assertEqual(json.loads(r_bad_u.body)["error"]["code"], "PORTAL_INVALID_INPUT")

                for ok_url in ("http://192.168.50.41:1214", "https://ytlite.lan.example:8443", "http://192.168.50.12"):
                    r_ok_u = router.handle(
                        "PUT",
                        "/api/portal/admin/ytlite/config",
                        headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                        body=json.dumps({"base_url": ok_url}).encode("utf-8"),
                    )
                    self.assertEqual(r_ok_u.status, 200, ok_url)

                # M1.2: deno_bin path must be redacted from Portal config & status responses, with client overrides stripped
                r_adm_html = router.handle("GET", "/portal/admin?section=ytlite", headers={"Cookie": c_owner})
                self.assertEqual(r_adm_html.status, 200)
                adm_txt = r_adm_html.body.decode("utf-8")
                self.assertNotIn("yt-deno-bin", adm_txt)
                self.assertNotIn("/usr/local/bin/deno", adm_txt)
                r_cfg = router.handle("GET", "/api/portal/admin/ytlite/config", headers={"Cookie": c_owner})
                self.assertEqual(r_cfg.status, 200)
                cfg_json = json.loads(r_cfg.body)
                self.assertNotIn("deno_bin", cfg_json["config"])
                self.assertNotIn("deno_bin", cfg_json["baseline"])
                self.assertNotIn("/usr/local/bin/deno", r_cfg.body.decode("utf-8"))
                self.assertTrue(cfg_json["config"]["deno_configured"])
                r_st = router.handle("GET", "/api/portal/admin/ytlite/status", headers={"Cookie": c_owner})
                self.assertEqual(r_st.status, 200)
                st_json = json.loads(r_st.body)
                self.assertNotIn("deno_bin", st_json)
                self.assertNotIn("deno_bin", st_json["runtime_health"])
                self.assertTrue(st_json["deno_configured"])
                r_strip = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"deno_bin": "/tmp/evil/deno", "search_limit": 7}).encode("utf-8"),
                )
                self.assertEqual(r_strip.status, 200)
                strip_json = json.loads(r_strip.body)
                self.assertNotIn("deno_bin", strip_json["config"])
                self.assertNotIn("deno_bin", strip_json["config"]["overridden_fields"])
                self.assertNotIn("/tmp/evil/deno", r_strip.body.decode("utf-8"))
                self.assertEqual(rt.ytlite_store.resolve().deno_bin, "/usr/local/bin/deno")

                # TV-4: bounds checks + inverted duration range rejected leaving snapshot intact
                for bad_pl in (
                    {"timeout_s": 0.5},
                    {"search_limit": 50},
                    {"queue_ttl_s": 60},
                    {"min_duration_s": 600, "max_duration_s": 120},
                    {"member_access": "superuser"},
                ):
                    r_bad_p = router.handle(
                        "PATCH",
                        "/api/portal/admin/ytlite/config",
                        headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                        body=json.dumps(bad_pl).encode("utf-8"),
                    )
                    self.assertEqual(r_bad_p.status, 400, bad_pl)
                    self.assertEqual(json.loads(r_bad_p.body)["error"]["code"], "PORTAL_INVALID_INPUT")
            finally:
                rt.close()

    def test_tv5_tv6_tv9_encrypted_token_redaction_and_rate_limited_probe(self):
        with _ScratchDir() as tmp:
            srv = _MockYtliteUpstream(expected_token="yt-secret-live-token-xyz")
            mkey = _write_master_key(tmp)
            tok_file = _write_token_file(tmp, token="yt-file-token-initial-001")
            cfg = _setup_cfg(tmp, ytlite_enabled=False, upstream_url=srv.base_url, tok_file=tok_file, master_key_file=mkey)
            rt = PortalRuntime(cfg)
            try:
                rt.auth.create_user("owner1", "strong-owner-password", role="owner", host_quota_entitled=True)
                router = PortalRouter(rt)
                c_owner, csrf_owner = _login(router, "owner1", "strong-owner-password")

                # Booted with ytlite.enabled=false -> enable + set portal_encrypted token via PATCH (TV-5)
                secret_tok = "yt-secret-live-token-xyz"
                r_set = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"enabled": True, "token_mode": "portal_encrypted", "bearer_token": secret_tok}).encode("utf-8"),
                )
                self.assertEqual(r_set.status, 200)
                self.assertNotIn(secret_tok, r_set.body.decode("utf-8"))
                body_set = json.loads(r_set.body)
                self.assertEqual(body_set["token_status"]["token_mode"], "portal_encrypted")
                self.assertEqual(body_set["token_status"]["token_masked"], "yt-s...-xyz")

                # Verify AAD=system:ytlite_token ciphertext on disk
                row = rt.db.fetchone("SELECT nonce_b64, ciphertext_b64 FROM ytlite_settings WHERE settings_key='default'")
                self.assertTrue(row["ciphertext_b64"])
                self.assertEqual(
                    rt.crypto.decrypt_secret(user_id="system", provider_id="ytlite_token", nonce_b64=row["nonce_b64"], ciphertext_b64=row["ciphertext_b64"]),
                    secret_tok,
                )

                # TV-9: Live probe search + itag 140 HEAD returns <=3 top tracks + stream_probe
                r_probe = router.handle(
                    "POST",
                    "/api/portal/admin/ytlite/test",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"query": "理財達人秀", "check_stream": True}).encode("utf-8"),
                )
                self.assertEqual(r_probe.status, 200)
                dp = json.loads(r_probe.body)
                self.assertTrue(dp["ok"])
                self.assertLessEqual(len(dp["top_tracks"]), 3)
                self.assertTrue(dp["stream_probe"]["checked"])
                self.assertEqual(dp["stream_probe"]["http_status"], 200)

                # TV-6: Upstream 401 containing secret is redacted in API output and audit log
                srv.mode = "leak_401"
                r_err_probe = router.handle(
                    "POST",
                    "/api/portal/admin/ytlite/probe",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"query": "test", "check_stream": False}).encode("utf-8"),
                )
                self.assertEqual(r_err_probe.status, 200)
                raw_err = r_err_probe.body.decode("utf-8")
                self.assertNotIn(secret_tok, raw_err)
                self.assertIn("<REDACTED>", raw_err)

                # Exceeding probe_rate_limit_rpm=3 triggers 429
                srv.mode = "ok"
                r3 = router.handle(
                    "POST",
                    "/api/portal/admin/ytlite/test",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=b"{}",
                )
                self.assertEqual(r3.status, 200)
                r4 = router.handle(
                    "POST",
                    "/api/portal/admin/ytlite/test",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=b"{}",
                )
                self.assertEqual(r4.status, 429)

                # Audit log must never contain plaintext secret
                r_aud = router.handle("GET", "/api/portal/admin/ytlite/audit", headers={"Cookie": c_owner})
                self.assertEqual(r_aud.status, 200)
                self.assertNotIn(secret_tok, r_aud.body.decode("utf-8"))

                # Revert to file mode clears ciphertext
                r_rev = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"revert_token_to_file": True}).encode("utf-8"),
                )
                self.assertEqual(r_rev.status, 200)
                row_after = rt.db.fetchone("SELECT token_mode, ciphertext_b64 FROM ytlite_settings WHERE settings_key='default'")
                self.assertEqual(row_after["token_mode"], "file")
                self.assertEqual(row_after["ciphertext_b64"], "")
            finally:
                rt.close()
                srv.close()

    def test_master_key_missing_fails_closed_500(self):
        with _ScratchDir() as tmp:
            tok = _write_token_file(tmp)
            cfg = _setup_cfg(tmp, ytlite_enabled=False, tok_file=tok, master_key_file="")
            rt = PortalRuntime(cfg)
            try:
                rt.auth.create_user("owner1", "strong-owner-password", role="owner", host_quota_entitled=True)
                router = PortalRouter(rt)
                c_owner, csrf_owner = _login(router, "owner1", "strong-owner-password")
                r = router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"token_mode": "portal_encrypted", "bearer_token": "yt-secret-123456"}).encode("utf-8"),
                )
                self.assertEqual(r.status, 500)
                self.assertEqual(json.loads(r.body)["error"]["code"], "SECRET_MASTER_KEY_UNSAFE")
            finally:
                rt.close()

    def test_tv7_tv8_tv10_hot_kill_switch_duration_filter_member_access_and_queue_clear(self):
        with _ScratchDir() as tmp:
            srv = _MockYtliteUpstream(expected_token="yt-file-secret-001")
            mkey = _write_master_key(tmp)
            tok = _write_token_file(tmp, token="yt-file-secret-001")
            cfg = _setup_cfg(tmp, ytlite_enabled=True, upstream_url=srv.base_url, tok_file=tok, master_key_file=mkey)
            rt = PortalRuntime(cfg)
            old_client, old_queue, old_coord = bao_main.YTLITE_CLIENT, bao_main.MEDIA_QUEUE, bao_main.YTLITE_COORDINATOR
            old_nlu_portal, old_nlu_mq, old_nlu_coord = nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.YTLITE_COORDINATOR
            try:
                owner = rt.auth.create_user("owner1", "strong-owner-password", role="owner", host_quota_entitled=True)
                inv = rt.auth.create_invite(created_by_user_id=owner.user_id)
                member = rt.auth.register_with_invite(invite_code=inv["code"], username="raw", password="strong-member-password")
                dev_owner = "000000000000001"
                dev_member = "062201830009999"
                rt.registry.register_or_touch(dev_owner)
                rt.registry.register_or_touch(dev_member)
                rt.db.execute("UPDATE devices SET owner_user_id = ?, legacy_mode = 0 WHERE devid = ?", (owner.user_id, dev_owner))
                rt.db.execute("UPDATE devices SET owner_user_id = ?, legacy_mode = 0 WHERE devid = ?", (member.user_id, dev_member))

                bao_main.YTLITE_CLIENT = rt.ytlite_client
                bao_main.MEDIA_QUEUE = rt.media_queue
                bao_main.YTLITE_COORDINATOR = rt.ytlite_coordinator

                agent = LlmDirectAgent(
                    api="openai",
                    openai_base_url="http://127.0.0.1:1",
                    openai_api_key_file=tok,
                    ytlite_client=rt.ytlite_client,
                    media_queue=rt.media_queue,
                    ytlite_public_base_url="http://192.168.50.12",
                    ytlite_policy_fn=rt.resolve_llm_ytlite_policy,
                    ytlite_search_telemetry_fn=rt.ytlite_coordinator.record_search,
                    ytlite_denial_telemetry_fn=rt.ytlite_coordinator.record_denial,
                )
                nlu.configure(
                    agent=agent,
                    portal=rt,
                    media_queue=rt.media_queue,
                    ytlite_public_base_url="http://192.168.50.12",
                    ytlite_coordinator=rt.ytlite_coordinator,
                )

                router = PortalRouter(rt)
                c_owner, csrf_owner = _login(router, "owner1", "strong-owner-password")

                # Duration filtering via hot update: min_duration_s=120 excludes 30s track
                rt.ytlite_coordinator.update_and_reload(
                    actor_user_id=owner.user_id,
                    payload={"min_duration_s": 120},
                )
                tracks = rt.ytlite_client.search("test")
                self.assertEqual([t.video_id for t in tracks], ["vidTrack001", "vidTrack002", "vidTrack003"])

                # TV-8: Under member_access='owner_only', member speaker cannot see play_audio_program & fails closed
                req_mem = _make_turn_req("播放稻香", device_id=dev_member, sid="s-mem")
                req_own = _make_turn_req("播放稻香", device_id=dev_owner, sid="s-own")
                self.assertNotIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req_mem)])
                self.assertIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req_own)])

                pre_calls = len(srv.search_calls)
                rep_denied = agent._execute_play_audio_program({"query": "稻香"}, device_id=dev_member, request=req_mem)
                self.assertEqual(len(srv.search_calls), pre_calls)
                self.assertIn("管理員", rep_denied.speak_text)

                # Switching to all_users immediately exposes tool to member without restart
                router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"member_access": "all_users"}).encode("utf-8"),
                )
                self.assertIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req_mem)])

                # Owner starts playback -> TV-7 hot kill-switch preserves queue metadata & returns 503 on proxy
                rep_ok = agent._execute_play_audio_program({"query": "稻香"}, device_id=dev_owner, request=req_own)
                self.assertEqual(rep_ok.intent, "play_audio")
                stream_tok = rep_ok.audio_url.rsplit("/ainirobot/yt/", 1)[1].split(".m4a", 1)[0]

                # Proxy serves 200 while enabled=true
                p_ok = bao_main.ytlite_media_proxy(
                    http1.Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{stream_tok}.m4a", {}, {}, b"", "", {})
                )
                self.assertEqual(p_ok.status, 200)
                self.assertEqual(b"".join(p_ok.stream), srv.sample_bytes)

                # Hot toggle enabled=false -> proxy immediately 503, tool hidden, nav blocked, queue still visible!
                router.handle(
                    "PATCH",
                    "/api/portal/admin/ytlite/config",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=json.dumps({"enabled": False}).encode("utf-8"),
                )
                p_killed = bao_main.ytlite_media_proxy(
                    http1.Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{stream_tok}.m4a", {}, {}, b"", "", {})
                )
                self.assertEqual(p_killed.status, 503)
                self.assertNotIn("play_audio_program", [d["name"] for d in agent._vertex_function_declarations(req_own)])

                nav_killed, _ = nlu.dispatch_turn(sid="s-nav", source="asr", text="下一首", device_id=dev_owner)
                self.assertIn("未啟用", nav_killed["answer"]["text"])

                r_st = router.handle("GET", "/api/portal/admin/ytlite/status", headers={"Cookie": c_owner})
                st_data = json.loads(r_st.body)
                self.assertEqual(st_data["active_queues"], 1)
                self.assertEqual(st_data["queues"][0]["owner_username"], "owner1")

                # TV-10: Per-device queue clear invalidates opaque token (404 when re-enabled) + logs audit
                r_clr = router.handle(
                    "POST",
                    f"/api/portal/admin/ytlite/queues/{dev_owner}/clear",
                    headers={"Cookie": c_owner, "X-CSRF-Token": csrf_owner, "Content-Type": "application/json"},
                    body=b"{}",
                )
                self.assertEqual(r_clr.status, 200)
                clr_data = json.loads(r_clr.body)
                self.assertTrue(clr_data["cleared"])
                self.assertEqual(clr_data["active_queues"], 0)
                self.assertEqual(clr_data["active_tokens"], 0)

                rt.ytlite_coordinator.update_and_reload(actor_user_id=owner.user_id, payload={"enabled": True})
                p_gone = bao_main.ytlite_media_proxy(
                    http1.Request("media", "127.0.0.1", "GET", f"/ainirobot/yt/{stream_tok}.m4a", {}, {}, b"", "", {})
                )
                self.assertEqual(p_gone.status, 404)
            finally:
                bao_main.YTLITE_CLIENT, bao_main.MEDIA_QUEUE, bao_main.YTLITE_COORDINATOR = old_client, old_queue, old_coord
                nlu.PORTAL, nlu.MEDIA_QUEUE, nlu.YTLITE_COORDINATOR = old_nlu_portal, old_nlu_mq, old_nlu_coord
                rt.close()
                srv.close()

    def test_frontend_static_js_security_and_serving(self):
        with _ScratchDir() as tmp:
            mkey = _write_master_key(tmp)
            cfg = _setup_cfg(tmp, ytlite_enabled=False, master_key_file=mkey)
            rt = PortalRuntime(cfg)
            try:
                router = PortalRouter(rt)
                r_js = router.handle("GET", "/portal/static/ytlite.js")
                self.assertEqual(r_js.status, 200)
                txt = r_js.body.decode("utf-8")
                for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "localStorage", "sessionStorage"):
                    self.assertNotIn(unsafe, txt)
                r_admin = router.handle("GET", "/portal/static/admin_ctrl.js")
                self.assertEqual(r_admin.status, 200)
                admin_txt = r_admin.body.decode("utf-8")
                self.assertIn('loadAsset("ytlite.js")', admin_txt)
                self.assertNotIn("?v=33", admin_txt)
                r_app = router.handle("GET", "/portal/static/app.js")
                self.assertEqual(r_app.status, 200)
                app_txt = r_app.body.decode("utf-8")
                self.assertIn('assetUrl("admin_ctrl.js")', app_txt)
                self.assertNotIn("?v=33", app_txt)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
