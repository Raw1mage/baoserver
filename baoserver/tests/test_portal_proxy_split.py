"""Unit tests for A1 trusted proxy verification, dual-mode cookies, standalone config, and web_app split."""
from __future__ import annotations

import os
import tempfile
import unittest

from baoserver.core.config import BaoConfig, ConfigError, load_config
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.proxy import ClientOriginContext, resolve_client_context
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.sessions import PRE_CSRF_COOKIE_DEV, PRE_CSRF_COOKIE_SECURE, SESSION_COOKIE_DEV, SESSION_COOKIE_SECURE
from baoserver.portal.web_app import PortalRouter


class PortalProxyAndSplitTest(unittest.TestCase):
    def test_tv1_untrusted_lan_spoof_ignored(self):
        events: list[dict] = []
        ctx = resolve_client_context(
            {
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "203.0.113.99",
                "X-Real-IP": "198.51.100.77",
            },
            remote_ip="192.168.50.55",
            is_tls_conn=False,
            trusted_proxy_ips=["192.168.50.89"],
            allow_insecure_http_dev=True,
            log_fn=events.append,
        )
        self.assertFalse(ctx.via_trusted_proxy)
        self.assertTrue(ctx.spoof_ignored)
        self.assertEqual(ctx.client_ip, "192.168.50.55")
        self.assertFalse(ctx.is_https)
        self.assertFalse(ctx.cookie_secure)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "portal.proxy.untrusted_spoof_ignored")
        self.assertEqual(events[0]["peer_ip"], "192.168.50.55")

    def test_tv2_trusted_ct509_rightmost_untrusted_xff_and_https(self):
        ctx = resolve_client_context(
            {
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "10.200.0.1, 198.51.100.12, 192.168.50.89",
            },
            remote_ip="192.168.50.89",
            is_tls_conn=False,
            trusted_proxy_ips=["192.168.50.89"],
            allow_insecure_http_dev=True,
        )
        self.assertTrue(ctx.via_trusted_proxy)
        self.assertFalse(ctx.spoof_ignored)
        self.assertEqual(ctx.client_ip, "198.51.100.12")
        self.assertTrue(ctx.is_https)
        self.assertTrue(ctx.cookie_secure)

    def test_dual_mode_cookies_across_proxy_vs_lan_http(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.trusted_proxy_ips = ["192.168.50.89"]
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))

                # 1. Spoofed LAN peer -> non-secure bao_pre_csrf cookie
                r_spoof = router.handle(
                    "GET",
                    "/portal/login",
                    headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.1"},
                    remote_ip="192.168.50.55",
                )
                self.assertEqual(r_spoof.status, 200)
                self.assertTrue((r_spoof.cookies or [""])[0].startswith(f"{PRE_CSRF_COOKIE_DEV}="))
                self.assertNotIn("Secure", (r_spoof.cookies or [""])[0])

                # 2. Trusted CT 509 proxy HTTPS -> hardened __Host-bao_pre_csrf + Secure
                r_tls = router.handle(
                    "GET",
                    "/portal/login",
                    headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "198.51.100.12, 192.168.50.89"},
                    remote_ip="192.168.50.89",
                )
                self.assertEqual(r_tls.status, 200)
                self.assertTrue((r_tls.cookies or [""])[0].startswith(f"{PRE_CSRF_COOKIE_SECURE}="))
                self.assertIn("Secure", (r_tls.cookies or [""])[0])

                pre_tok = (r_tls.cookies or [""])[0].split("=", 1)[1].split(";", 1)[0]
                r_login = router.handle(
                    "POST",
                    "/api/portal/auth/login",
                    headers={
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-For": "198.51.100.12",
                        "Cookie": f"{PRE_CSRF_COOKIE_SECURE}={pre_tok}",
                        "X-CSRF-Token": pre_tok,
                    },
                    body=b'{"username":"owner1","password":"OwnerPass!123"}',
                    remote_ip="192.168.50.89",
                )
                self.assertEqual(r_login.status, 200)
                self.assertTrue((r_login.cookies or [""])[0].startswith(f"{SESSION_COOKIE_SECURE}="))
                self.assertIn("Secure", (r_login.cookies or [""])[0])

                # 3. Direct LAN HTTP login emits bao_sid without Secure
                r_lan = router.handle(
                    "POST",
                    "/api/portal/auth/login",
                    headers={"Content-Type": "application/json"},
                    body=b'{"username":"owner1","password":"OwnerPass!123"}',
                    remote_ip="192.168.50.20",
                )
                self.assertEqual(r_lan.status, 200)
                self.assertTrue((r_lan.cookies or [""])[0].startswith(f"{SESSION_COOKIE_DEV}="))
                self.assertNotIn("Secure", (r_lan.cookies or [""])[0])
            finally:
                rt.close()

    def test_standalone_config_skips_token_file_and_external_requires_it(self):
        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "bao.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[portal]\n'
                    'enabled = false\n'
                    'trusted_proxy_ips = ["192.168.50.89"]\n'
                    'public_origin = "https://baoserver.example.com/"\n'
                    'default_ytlite_entitled = true\n'
                    '[ytlite]\n'
                    'enabled = true\n'
                    'engine_mode = "standalone"\n'
                    'token_file = ""\n'
                    'deno_bin = "/usr/local/bin/deno"\n'
                    'ytdlp_cache_ttl_s = 600\n'
                    'rss_cache_ttl_s = 300\n'
                    'rss_timeout_s = 8.0\n'
                )
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.portal.trusted_proxy_ips, ["192.168.50.89"])
            self.assertEqual(cfg.portal.public_origin, "https://baoserver.example.com")
            self.assertTrue(cfg.portal.default_ytlite_entitled)
            self.assertEqual(cfg.ytlite.engine_mode, "standalone")
            self.assertEqual(cfg.ytlite.ytdlp_cache_ttl_s, 600)

            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[ytlite]\nenabled = true\nengine_mode = "external_ytlite"\ntoken_file = ""\n')
            with self.assertRaises(ConfigError):
                load_config(toml_path, require_config=True)

            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[portal]\ntrusted_proxy_ips = ["not-an-ip"]\n')
            with self.assertRaises(ConfigError):
                load_config(toml_path, require_config=True)

    def test_web_app_split_below_900_loc(self):
        portal_dir = os.path.dirname(os.path.abspath(__file__))
        web_app_path = os.path.normpath(os.path.join(portal_dir, "..", "portal", "web_app.py"))
        http_srv_path = os.path.normpath(os.path.join(portal_dir, "..", "portal", "http_server.py"))
        self.assertTrue(os.path.isfile(http_srv_path))
        with open(web_app_path, encoding="utf-8") as f:
            loc = sum(1 for _ in f)
        self.assertLess(loc, 900, f"web_app.py grew to {loc} lines")


if __name__ == "__main__":
    unittest.main()
