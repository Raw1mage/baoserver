"""Tests for dev-only UXBR integration, strict origin/CSP guards, config/env overrides, and Chromium CDP."""
from __future__ import annotations

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import secrets
import shutil
import tempfile
import threading
import unittest
from unittest import mock

try:
    from playwright.sync_api import sync_playwright
    _HAS_PLAYWRIGHT = True
except ImportError:  # pragma: no cover - skipped cleanly when playwright absent
    sync_playwright = None
    _HAS_PLAYWRIGHT = False

from baoserver.core.config import BaoConfig, PortalConfig, load_config
from baoserver.core.config_schema import normalize_uxbr_origin
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.http_server import serve_portal
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.views_shell import _CSP_HEADER, build_csp_header
from baoserver.portal.web_app import PortalRouter


class PortalUxbrConfigAndRenderTests(unittest.TestCase):
    def test_default_off_emits_no_script_and_preserves_strict_csp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            self.assertFalse(cfg.portal.uxbr_enabled)
            self.assertEqual(build_csp_header(cfg.portal), _CSP_HEADER)

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            srv = serve_portal("127.0.0.1", 0, rt)
            try:
                owner = rt.auth.create_user("uxbr_own", "OwnerPass!123", role="owner")
                tok, _ = rt.sessions.create_session(owner.user_id)
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5.0)
                for path, cookie in (("/portal/login", ""), ("/portal/", f"bao_sid={tok}")):
                    hdrs = {"Cookie": cookie} if cookie else {}
                    conn.request("GET", path, headers=hdrs)
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    csp = resp.getheader("Content-Security-Policy") or ""
                    self.assertEqual(resp.status, 200, path)
                    self.assertNotIn("feedback/overlay.js", body, path)
                    self.assertEqual(csp, _CSP_HEADER, path)
                    self.assertIn("script-src 'self'", csp)
                    self.assertNotIn("unsafe-inline", csp)
                conn.close()
            finally:
                srv.shutdown()
                srv.server_close()
                rt.close()

    def test_toml_and_env_overrides_plus_strict_origin_validation(self) -> None:
        self.assertEqual(normalize_uxbr_origin("https://cms.example.org/"), "https://cms.example.org")
        self.assertEqual(normalize_uxbr_origin("http://127.0.0.1:4096"), "http://127.0.0.1:4096")
        for bad in (
            "",
            "http://127.0.0.1:4096/evil",
            "https://cms.example.org; script-src 'unsafe-inline'",
            "javascript:alert(1)",
            "http://user:pass@127.0.0.1:4096",
            "https://evil.test\r\nInjected: 1",
            "ftp://127.0.0.1:4096",
        ):
            self.assertEqual(normalize_uxbr_origin(bad), "", f"must reject {bad!r}")

        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[portal]\n'
                    'enabled = true\n'
                    'uxbr_enabled = true\n'
                    'uxbr_origin = "http://127.0.0.1:4096/"\n'
                    'uxbr_project = "/srv/baobao"\n'
                    'uxbr_notify_default = true\n'
                    'uxbr_position = "top-left"\n'
                    'uxbr_hotkey = "Alt+Shift+U"\n'
                )
            with mock.patch.dict(os.environ, {}, clear=False):
                cfg = load_config(toml_path)
            self.assertTrue(cfg.portal.uxbr_enabled)
            self.assertEqual(cfg.portal.uxbr_origin, "http://127.0.0.1:4096")
            self.assertEqual(cfg.portal.uxbr_project, "/srv/baobao")
            self.assertTrue(cfg.portal.uxbr_notify_default)
            self.assertEqual(cfg.portal.uxbr_position, "top-left")
            self.assertEqual(cfg.portal.uxbr_hotkey, "Alt+Shift+U")

            # [uxbr] section fallback + env one-switch disable + env override precedence
            toml_ux = os.path.join(td, "uxbr_sec.toml")
            with open(toml_ux, "w", encoding="utf-8") as f:
                f.write('[uxbr]\nenabled = true\norigin = "https://cms.example.org"\nnotify_default = false\n')
            with mock.patch.dict(
                os.environ,
                {
                    "BAOSERVER_UXBR_ENABLED": "true",
                    "BAOSERVER_UXBR_ORIGIN": "https://cms.example.org/",
                    "BAOSERVER_UXBR_PROJECT": "/home/user/projects/baobao",
                    "BAOSERVER_UXBR_NOTIFY_DEFAULT": "true",
                    "BAOSERVER_UXBR_POSITION": "bottom-left",
                    "BAOSERVER_UXBR_HOTKEY": "Alt+Shift+F",
                },
            ):
                cfg_env = load_config(toml_ux)
            self.assertTrue(cfg_env.portal.uxbr_enabled)
            self.assertEqual(cfg_env.portal.uxbr_origin, "https://cms.example.org")
            self.assertTrue(cfg_env.portal.uxbr_notify_default)
            self.assertEqual(cfg_env.portal.uxbr_position, "bottom-left")

            with mock.patch.dict(os.environ, {"BAOSERVER_UXBR_ENABLED": "false"}):
                cfg_off = load_config(toml_path)
            self.assertFalse(cfg_off.portal.uxbr_enabled)

    def test_enabled_routes_emit_attrs_and_scoped_csp_without_script_unsafe_inline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal = PortalConfig(
                enabled=True,
                allow_insecure_http_dev=True,
                db_path=os.path.join(td, "portal.db"),
                uxbr_enabled=True,
                uxbr_origin="http://127.0.0.1:4096/",
                uxbr_project='/home/user/projects/baobao"bad',
                uxbr_notify_default=True,
                uxbr_position="bottom-right",
                uxbr_hotkey="Alt+Shift+F",
            )
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            try:
                owner = rt.auth.create_user("ux_owner", "OwnerPass!123", role="owner")
                tok, _ = rt.sessions.create_session(owner.user_id)
                router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))

                for path, hdrs in (
                    ("/portal/login", {}),
                    ("/portal/register", {}),
                    ("/portal/", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/alarms", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/media", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/history", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/settings", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/admin", {"Cookie": f"bao_sid={tok}"}),
                    ("/portal/info", {"Cookie": f"bao_sid={tok}"}),
                ):
                    resp = router.handle("GET", path, hdrs)
                    self.assertEqual(resp.status, 200, path)
                    html_txt = resp.body.decode("utf-8")
                    csp = (resp.headers or {}).get("Content-Security-Policy") or ""
                    self.assertIn('src="http://127.0.0.1:4096/feedback/overlay.js"', html_txt, path)
                    self.assertIn('data-project="/home/user/projects/baobao&quot;bad"', html_txt, path)
                    self.assertIn('data-notify-default="true"', html_txt, path)
                    self.assertIn('data-token-storage="session"', html_txt, path)
                    self.assertIn('data-position="bottom-right"', html_txt, path)
                    self.assertIn('data-hotkey="Alt+Shift+F"', html_txt, path)
                    self.assertIn(" async></script>", html_txt, path)

                    self.assertIn("script-src 'self' http://127.0.0.1:4096;", csp, path)
                    self.assertIn("connect-src 'self' http://127.0.0.1:4096;", csp, path)
                    self.assertIn("style-src-elem 'self';", csp, path)
                    self.assertIn("data: blob:", csp, path)
                    script_dir = [p.strip() for p in csp.split(";") if p.strip().startswith("script-src ")][0]
                    self.assertNotIn("unsafe-inline", script_dir)
                    self.assertNotIn("unsafe-eval", script_dir)

                # Malformed uxbr_origin at runtime must be ignored safely
                rt.cfg.portal.uxbr_origin = "http://evil.com; script-src 'unsafe-inline'"
                resp_bad = router.handle("GET", "/portal/login", {})
                self.assertNotIn("feedback/overlay.js", resp_bad.body.decode("utf-8"))
                self.assertEqual((resp_bad.headers or {}).get("Content-Security-Policy"), _CSP_HEADER)
            finally:
                rt.close()

    @unittest.skipUnless(_HAS_PLAYWRIGHT, "playwright package unavailable")
    def test_chromium_cdp_uxbr_overlay_zero_csp_errors(self) -> None:
        cache_home = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        cached_overlay = os.path.join(cache_home, "scratch", "baobao-uxbr-cdp", "overlay.js")
        if not os.path.isfile(cached_overlay):
            self.skipTest("cached overlay.js snapshot absent in scratch")
        with open(cached_overlay, "rb") as f:
            overlay_bytes = f.read()

        class _StubUxbrDaemon(BaseHTTPRequestHandler):
            def log_message(self, *_a): pass
            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "authorization,content-type")
                self.end_headers()
            def do_GET(self):
                if self.path.split("?", 1)[0] == "/feedback/overlay.js":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript; charset=utf-8")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Length", str(len(overlay_bytes)))
                    self.end_headers()
                    self.wfile.write(overlay_bytes)
                    return
                self.send_response(404)
                self.end_headers()

        stub_srv = ThreadingHTTPServer(("127.0.0.1", 0), _StubUxbrDaemon)
        stub_th = threading.Thread(target=stub_srv.serve_forever, daemon=True)
        stub_th.start()
        ux_origin = f"http://127.0.0.1:{stub_srv.server_address[1]}"

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal = PortalConfig(
                enabled=True,
                allow_insecure_http_dev=True,
                db_path=os.path.join(td, "portal.db"),
                uxbr_enabled=True,
                uxbr_origin=ux_origin,
                uxbr_project="/home/user/projects/baobao",
                uxbr_notify_default=True,
                uxbr_position="bottom-right",
                uxbr_hotkey="Alt+Shift+F",
            )
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            owner = rt.auth.create_user("ux_cdp", "OwnerPass!123", role="owner")
            tok, _ = rt.sessions.create_session(owner.user_id)
            srv = serve_portal("127.0.0.1", 0, rt)
            base_url = f"http://127.0.0.1:{srv.server_address[1]}"

            csp_violations, console_errs, page_errs, overlay_statuses = [], [], [], []
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    for vname, vw, vh, dpr in (("desktop", 1280, 800, 1), ("mobile", 390, 844, 3)):
                        ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=dpr)
                        ctx.add_cookies([{"name": "bao_sid", "value": tok, "url": base_url}])
                        pg = ctx.new_page()
                        pg.add_init_script("document.addEventListener('securitypolicyviolation', (e) => { window.__cspViolations = (window.__cspViolations || []); window.__cspViolations.push(e.violatedDirective + ':' + (e.blockedURI || 'inline')); });")
                        pg.on("console", lambda msg, t=vname: console_errs.append(f"{t}:{msg.text}") if msg.type == "error" else None)
                        pg.on("pageerror", lambda err, t=vname: page_errs.append(f"{t}:{err}"))
                        pg.on("response", lambda r: overlay_statuses.append(r.status) if "/feedback/overlay.js" in r.url else None)

                        for route in ("/portal/login", "/portal/"):
                            pg.goto(f"{base_url}{route}", wait_until="networkidle")
                            pg.wait_for_timeout(120)
                            st = pg.evaluate("""() => {
                              const doc = document.documentElement;
                              const host = document.querySelector('cmsai-feedback-overlay');
                              const dock = document.getElementById('global-playback-dock');
                              return {
                                hasApi: Boolean(window.__cmsaiUXBR && typeof window.__cmsaiUXBR.toggle === 'function'),
                                hasHost: Boolean(host),
                                hostBox: host ? host.getBoundingClientRect() : null,
                                overflowX: Math.max(0, doc.scrollWidth - window.innerWidth),
                                topChromeH: dock ? Math.round(dock.getBoundingClientRect().bottom) : 0,
                                cspViolations: window.__cspViolations || [],
                              };
                            }""")
                            self.assertTrue(st["hasApi"], f"{vname}/{route}")
                            self.assertTrue(st["hasHost"], f"{vname}/{route}")
                            self.assertEqual(st["overflowX"], 0, f"{vname}/{route}")
                            if route == "/portal/":
                                self.assertLessEqual(st["topChromeH"], 140 if vw >= 768 else 172)
                            csp_violations.extend(st["cspViolations"])

                        # Open UXBR overlay panel cleanly via Alt+Shift+F without CSP violations
                        pg.keyboard.press("Alt+Shift+F")
                        pg.wait_for_timeout(350)
                        viols_after = pg.evaluate("() => window.__cspViolations || []")
                        csp_violations.extend(viols_after)
                        ctx.close()
                    browser.close()
            finally:
                srv.shutdown()
                srv.server_close()
                rt.close()
                stub_srv.shutdown()
                stub_srv.server_close()
                stub_th.join(timeout=2)

            self.assertEqual(csp_violations, [], f"CSP violations detected: {csp_violations}")
            self.assertEqual(console_errs, [], f"console errors: {console_errs}")
            self.assertEqual(page_errs, [], f"page errors: {page_errs}")
            self.assertTrue(overlay_statuses and all(s == 200 for s in overlay_statuses), f"overlay statuses: {overlay_statuses}")


if __name__ == "__main__":
    unittest.main()
