"""Playwright Chromium CDP verification for BaoServer Portal Runbook M3 (5 viewports x dual theme)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import shutil
import threading
import unittest

try:
    from playwright.sync_api import sync_playwright
    _HAS_PLAYWRIGHT = True
except ImportError:  # pragma: no cover - skipped in minimal stdlib runs
    sync_playwright = None
    _HAS_PLAYWRIGHT = False

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


class _FakeBroker:
    def is_listening(self) -> bool: return True
    def broker_port(self) -> int: return 1883
    def is_device_online(self, _d: str) -> bool: return True
    def is_device_subscribed(self, _d: str) -> bool: return True
    def publish_push_protocol(self, _d: str, *, domain: str, intent: str, data: dict):
        return {"pushed": True, "message_id": "m-cdp-m3", "qos": 1}


_ROUTES = (
    ("dashboard", "/portal/"),
    ("alarms", "/portal/alarms"),
    ("media", "/portal/media"),
    ("history", "/portal/history"),
    ("settings", "/portal/settings"),
    ("admin", "/portal/admin"),
    ("info", "/portal/info"),
)

_VIEWPORTS = (
    ("mobile_390", 390, 844, 3),
    ("mobile_375", 375, 667, 2),
    ("tablet_820", 820, 1180, 2),
    ("desktop_1280", 1280, 800, 1),
    ("desktop_1440", 1440, 900, 1),
)


@unittest.skipUnless(_HAS_PLAYWRIGHT, "playwright package unavailable")
class PortalRunbookM3CdpTests(unittest.TestCase):
    def test_five_viewports_dual_theme_all_routes_and_overlays(self) -> None:
        cache_home = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        out_dir = os.path.join(cache_home, "scratch", "baobao-portal-runbook-cdp")
        db_dir = os.path.join(out_dir, "runtime")
        shutil.rmtree(db_dir, ignore_errors=True)
        os.makedirs(out_dir, mode=0o700, exist_ok=True)
        os.makedirs(db_dir, mode=0o700, exist_ok=True)

        cfg = BaoConfig()
        cfg.portal.enabled = True
        cfg.portal.allow_insecure_http_dev = True
        cfg.portal.db_path = os.path.join(db_dir, "portal.db")
        cfg.ytlite.enabled = True

        rt = PortalRuntime(cfg, master_key=os.urandom(32))
        rt.set_mqtt_broker(_FakeBroker())
        owner = rt.auth.create_user("cdp_owner", "OwnerPass!123", role="owner")
        devid = "000000000000001"
        rt.registry.bind_device(devid, user_id=owner.user_id)
        rt.box_controls.create_alarm(
            user_id=owner.user_id, devid=devid, time_hhmm="07:30", repeat_mask="daily",
            label="早起鬧鐘", ringtone_type="default", ringtone_source="", alarm_mode="nag",
        )
        pl = rt.playlists.create_playlist(owner.user_id, name="早安音樂")
        rt.playlists.add_items(
            owner.user_id,
            pl["playlist_id"],
            [MediaTrack.from_dict({"video_id": "dQw4w9WgXcQ", "title": "Morning Song", "author": "Ch"})],
        )
        rt.agents.create_agent(owner.user_id, display_name="客廳語音助理", devids=[devid])
        tok, _ = rt.sessions.create_session(owner.user_id)
        router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=5000, window_s=60.0))

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a): pass
            def _run(self, m: str) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                b = self.rfile.read(n) if n > 0 else b""
                r = router.handle(m, self.path, {k: v for k, v in self.headers.items()}, b)
                self.send_response(r.status)
                self.send_header("Content-Type", r.content_type)
                for k, v in (r.headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(r.body)))
                self.end_headers()
                if m != "HEAD" and r.body:
                    self.wfile.write(r.body)
            def do_GET(self): self._run("GET")
            def do_HEAD(self): self._run("HEAD")
            def do_POST(self): self._run("POST")
            def do_PATCH(self): self._run("PATCH")
            def do_PUT(self): self._run("PUT")
            def do_DELETE(self): self._run("DELETE")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        base_url = f"http://127.0.0.1:{srv.server_address[1]}"

        def _audit(pg) -> dict:
            return pg.evaluate("""() => {
              const doc = document.documentElement;
              const header = document.querySelector('header.portal-topbar');
              const dock = document.getElementById('global-playback-dock');
              const h1 = document.querySelector('main > h1');
              const dockBottom = dock ? Math.round(dock.getBoundingClientRect().bottom) : 0;
              const btns = [...document.querySelectorAll('.portal-topbar button, .dock-compact-row button')].filter((b) => b.offsetParent !== null);
              const minTouch = btns.reduce((acc, b) => {
                const r = b.getBoundingClientRect();
                return Math.min(acc, Math.round(r.width), Math.round(r.height));
              }, 999);
              const playBtn = document.getElementById('dock-play-btn');
              const playRect = playBtn ? playBtn.getBoundingClientRect() : null;
              const assets = [...document.querySelectorAll('link[rel="stylesheet"], script[src]')].map((n) => n.href || n.src || '');
              return {
                theme: doc.dataset.theme || '',
                bodyBg: getComputedStyle(document.body).backgroundColor,
                overflowX: Math.max(0, doc.scrollWidth - window.innerWidth),
                headerH: header ? Math.round(header.getBoundingClientRect().height) : 0,
                topChromeH: dockBottom,
                h1Top: h1 ? Math.round(h1.getBoundingClientRect().top) : dockBottom,
                minTouch,
                playW: playRect ? Math.round(playRect.width) : 0,
                groups: [...document.querySelectorAll('.nav-audience-group .nav-group-summary')].map((n) => n.textContent.trim()),
                navKeys: [...document.querySelectorAll('.sidebar-nav .nav-leaf')].map((n) => n.getAttribute('data-nav-key')),
                assets,
                styleAttrCount: document.querySelectorAll('[style]').length,
                inlineScriptCount: [...document.querySelectorAll('script:not([src])')].length,
                hasDock: Boolean(dock),
              };
            }""")

        shots_saved = []
        surface_bgs: dict[str, set[str]] = {"light": set(), "dark": set()}
        console_errs, page_errs, bad_resps = [], [], []
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                for theme in ("light", "dark"):
                    for vname, vw, vh, dpr in _VIEWPORTS:
                        ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=dpr)
                        ctx.add_cookies([{"name": "bao_sid", "value": tok, "url": base_url}])
                        ctx.add_init_script(f"localStorage.setItem('bao_theme', '{theme}'); localStorage.setItem('bao_font_px', '16');")
                        pg = ctx.new_page()
                        tag = f"{vname}/{theme}"
                        pg.on("console", lambda msg, t=tag: console_errs.append(f"{t}:{msg.text}") if msg.type == "error" else None)
                        pg.on("pageerror", lambda err, t=tag: page_errs.append(f"{t}:{err}"))
                        pg.on("response", lambda r, t=tag: bad_resps.append(f"{t}:{r.status}:{r.url}") if r.status >= 400 and "/api/portal/devices/" not in r.url else None)

                        for rname, rpath in _ROUTES:
                            pg.goto(f"{base_url}{rpath}", wait_until="networkidle")
                            pg.wait_for_timeout(60)
                            m = _audit(pg)
                            self.assertEqual(m["theme"], theme, f"{tag}/{rname}")
                            self.assertEqual(m["overflowX"], 0, f"{tag}/{rname} overflowX={m['overflowX']}")
                            self.assertGreater(m["headerH"], 0)
                            if vw >= 768:
                                self.assertLessEqual(m["headerH"], 64, f"{tag}/{rname} headerH={m['headerH']}")
                                self.assertLessEqual(m["topChromeH"], 140, f"{tag}/{rname} topChromeH={m['topChromeH']}")
                            else:
                                # Narrow mobile wraps Row 1 TTS form onto a second sub-row so TTS stays always visible
                                self.assertLessEqual(m["headerH"], 114, f"{tag}/{rname} headerH={m['headerH']}")
                                self.assertLessEqual(m["topChromeH"], 172, f"{tag}/{rname} topChromeH={m['topChromeH']}")
                            self.assertGreaterEqual(m["h1Top"], m["topChromeH"], f"{tag}/{rname}")
                            self.assertGreaterEqual(m["minTouch"], 44, f"{tag}/{rname} minTouch={m['minTouch']}")
                            self.assertGreaterEqual(m["playW"], 52, f"{tag}/{rname} playW={m['playW']}")
                            self.assertEqual(m["styleAttrCount"], 0, f"{tag}/{rname} inline style= found")
                            self.assertEqual(m["inlineScriptCount"], 0, f"{tag}/{rname} inline script found")
                            self.assertEqual(m["groups"], ["日常使用", "設定與系統"])
                            self.assertEqual(m["navKeys"], ["dashboard", "alarms", "media", "history", "settings", "admin", "info"])
                            for asset in m["assets"]:
                                self.assertNotIn("?v=33", asset)
                                self.assertRegex(asset, r"\?v=[0-9a-f]{12}$", f"{tag}/{rname} unhashed asset: {asset}")
                            surface_bgs[theme].add(m["bodyBg"])

                            if (vname, theme, rname) == ("desktop_1440", "light", "media"):
                                self.assertIsNone(pg.query_selector("#studio-device-select"))
                                self.assertTrue(pg.is_visible("#dock-dev-select"))
                                self.assertTrue(pg.is_visible("#dock-tts-input"))
                                self.assertTrue(pg.is_visible("#studio-playlist-select"))
                                self.assertTrue(pg.locator("tr.track-row").count() >= 1)
                                pg.screenshot(path=os.path.join(out_dir, "desktop_1440_light_media.png"))
                                shots_saved.append("desktop_1440_light_media.png")
                            elif (vname, theme, rname) == ("desktop_1440", "dark", "media"):
                                pg.click("#media-tab-history")
                                pg.wait_for_timeout(80)
                                self.assertEqual(pg.get_attribute("#history-collapse-btn", "aria-expanded"), "true")
                                pg.screenshot(path=os.path.join(out_dir, "desktop_1440_dark_media.png"))
                                shots_saved.append("desktop_1440_dark_media.png")
                            elif (vname, theme, rname) == ("desktop_1280", "dark", "alarms"):
                                self.assertIsNone(pg.query_selector("#dock-expand-btn"))
                                self.assertIsNone(pg.query_selector("#device-select"))
                                self.assertTrue(pg.is_visible("#dock-dev-select"))
                                self.assertTrue(pg.is_visible("#dock-tts-input"))
                                self.assertEqual(_audit(pg)["overflowX"], 0)
                                pg.screenshot(path=os.path.join(out_dir, "desktop_1280_dark_alarms.png"))
                                shots_saved.append("desktop_1280_dark_alarms.png")
                            elif (vname, theme, rname) == ("tablet_820", "dark", "alarms"):
                                pg.screenshot(path=os.path.join(out_dir, "tablet_820_dark_alarms.png"))
                                shots_saved.append("tablet_820_dark_alarms.png")
                            elif (vname, theme, rname) == ("tablet_820", "light", "settings"):
                                pg.click("#settings-tab-agents")
                                pg.wait_for_timeout(80)
                                self.assertEqual(_audit(pg)["overflowX"], 0)
                                pg.screenshot(path=os.path.join(out_dir, "tablet_820_light_settings.png"))
                                shots_saved.append("tablet_820_light_settings.png")
                            elif (vname, theme, rname) == ("mobile_390", "dark", "alarms"):
                                pg.screenshot(path=os.path.join(out_dir, "mobile_390_dark_collapsed_dock.png"))
                                shots_saved.append("mobile_390_dark_collapsed_dock.png")
                                pg.click("#sidebar-toggle-btn")
                                pg.wait_for_timeout(200)
                                self.assertTrue(pg.evaluate("() => document.body.classList.contains('sidebar-open')"))
                                pg.screenshot(path=os.path.join(out_dir, "mobile_390_dark_sidebar_prefs.png"))
                                shots_saved.append("mobile_390_dark_sidebar_prefs.png")
                            elif (vname, theme, rname) == ("mobile_390", "light", "media"):
                                trig = pg.locator("details.action-overflow summary.action-overflow-trigger").first
                                trig.click()
                                pg.wait_for_timeout(60)
                                pg.evaluate("() => window.BaoPortalCommon && window.BaoPortalCommon.setBanner(document.getElementById('media-status'), '已載入播放清單', false)")
                                pg.wait_for_timeout(60)
                                self.assertEqual(_audit(pg)["overflowX"], 0)
                                pg.screenshot(path=os.path.join(out_dir, "mobile_390_light_overflow_menu.png"))
                                shots_saved.append("mobile_390_light_overflow_menu.png")
                            elif (vname, theme, rname) == ("mobile_375", "dark", "admin"):
                                pg.screenshot(path=os.path.join(out_dir, "mobile_375_dark_admin.png"))
                                shots_saved.append("mobile_375_dark_admin.png")
                        ctx.close()

                browser.close()
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)
            rt.close()

        self.assertEqual(console_errs, [], f"console errors: {console_errs}")
        self.assertEqual(page_errs, [], f"page errors: {page_errs}")
        self.assertEqual(bad_resps, [], f"http >=400 errors: {bad_resps}")
        self.assertNotEqual(surface_bgs["light"], surface_bgs["dark"], "light and dark surfaces must differ")
        self.assertEqual(len(shots_saved), 9, f"expected 9 screenshots, got {shots_saved}")


if __name__ == "__main__":
    unittest.main()
