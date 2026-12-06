"""Offline tests for /api/portal/media/channels/search, CSP, rate limiting, and canonical fast-path."""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.http_server import _CSP_HEADER
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.rss_channels import ResolvedChannel, RssChannelClient
from baoserver.providers.media.standalone import MediaRouterClient, StandaloneMediaClient


class PortalMediaChannelSearchTest(unittest.TestCase):
    def test_channel_search_endpoint_csp_rate_limit_and_fast_path(self):
        self.assertIn("https://yt3.googleusercontent.com", _CSP_HEADER)
        atom_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            b"<title>EBC Money Show</title>"
            b"<entry><yt:videoId>vidEbc00001</yt:videoId><title>EP 10</title>"
            b"<author><name>EBC</name></author><yt:channelId>UCQvsuaih5lE0n_Ne54nNezg</yt:channelId></entry>"
            b"</feed>"
        )
        resolve_calls = [0]

        def fake_resolve(raw: str, _t: float) -> ResolvedChannel:
            resolve_calls[0] += 1
            return ResolvedChannel("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@taiwanbar", f"R:{raw}")

        def fake_search(q: str, _lim: int, _t: float):
            return [
                {
                    "_type": "url",
                    "ie_key": "YoutubeTab",
                    "id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                    "title": f"理財達人秀 ({q})",
                    "channel": "理財達人秀 EBCmoneyshow",
                    "uploader_id": "@EBCmoneyshow",
                    "channel_follower_count": 987000,
                    "thumbnails": [{"url": "//yt3.googleusercontent.com/ytc/ebc=s176"}],
                }
            ]

        rss = RssChannelClient(
            http_get_fn=lambda _u, _t: atom_xml,
            resolve_fn=fake_resolve,
            search_channels_fn=fake_search,
        )
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.ytlite.enabled = True
            cfg.ytlite.engine_mode = "standalone"

            st = StandaloneMediaClient(enabled=True, rss_client=rss)
            mr = MediaRouterClient(engine_mode="standalone", standalone=st, enabled=True)
            rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_client=mr)
            router = PortalRouter(
                rt,
                api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0),
                media_resolve_limiter=SlidingWindowRateLimiter(max_attempts=3, window_s=60.0),
            )
            try:
                u = rt.auth.create_user("search_user", "SearchPass!123", role="member")
                tok, ctx = rt.sessions.create_session(u.user_id)
                h = {"Cookie": f"bao_sid={tok}", "X-CSRF-Token": ctx.csrf_token, "Content-Type": "application/json"}

                # SSR page has floating search trigger and v=19 assets
                r_page = router.handle("GET", "/portal/media", headers={"Cookie": f"bao_sid={tok}"})
                self.assertEqual(r_page.status, 200)
                page_html = r_page.body.decode("utf-8")
                self.assertIn('id="mc-open-search-btn"', page_html)
                self.assertIn("portal-asset-manifest", page_html)
                self.assertIn("style_base.css?v=", page_html)
                self.assertNotIn("?v=33", page_html)
                self.assertNotIn("?v=32", page_html)

                # CSRF required on search POST
                r_nocsrf = router.handle(
                    "POST",
                    "/api/portal/media/channels/search",
                    headers={"Cookie": f"bao_sid={tok}", "Content-Type": "application/json"},
                    body=json.dumps({"query": "理財"}).encode(),
                )
                self.assertEqual(r_nocsrf.status, 403)

                # Invalid query / limit rejected with 400
                r_empty = router.handle(
                    "POST",
                    "/api/portal/media/channels/search",
                    headers=h,
                    body=json.dumps({"query": "   "}).encode(),
                )
                self.assertEqual(r_empty.status, 400)
                r_bad_lim = router.handle(
                    "POST",
                    "/api/portal/media/channels/search",
                    headers=h,
                    body=json.dumps({"query": "理財", "limit": True}).encode(),
                )
                self.assertEqual(r_bad_lim.status, 400)

                # Valid search succeeds cleanly (remaining limiter slot = 0 after this -> next call 429)
                r_ok = router.handle(
                    "POST",
                    "/api/portal/media/channels/search",
                    headers=h,
                    body=json.dumps({"query": "理財達人秀", "limit": 5}).encode(),
                )
                self.assertEqual(r_ok.status, 200)
                sdata = json.loads(r_ok.body)
                self.assertTrue(sdata["ok"])
                self.assertEqual(sdata["results"][0]["channel_id"], "UCQvsuaih5lE0n_Ne54nNezg")
                self.assertEqual(sdata["results"][0]["thumbnail"], "https://yt3.googleusercontent.com/ytc/ebc=s176")

                # Rate limit enforced
                r_rl = router.handle(
                    "POST",
                    "/api/portal/media/channels/search",
                    headers=h,
                    body=json.dumps({"query": "理財達人秀"}).encode(),
                )
                self.assertEqual(r_rl.status, 429)
                self.assertEqual(json.loads(r_rl.body)["error"]["code"], "PORTAL_RATE_LIMITED")

                # Canonical fast-path POST /channels requires ZERO resolve_fn network calls
                r_fast = router.handle(
                    "POST",
                    "/api/portal/media/channels",
                    headers=h,
                    body=json.dumps(
                        {
                            "channel_id": "UCQvsuaih5lE0n_Ne54nNezg",
                            "channel_handle": "@EBCmoneyshow",
                            "title": "理財達人秀 EBCmoneyshow",
                            "alias": "達人秀",
                            "pinned": True,
                        }
                    ).encode(),
                )
                self.assertEqual(r_fast.status, 201)
                self.assertEqual(resolve_calls[0], 0)

                # Invalid channel_id without input rejected cleanly with 400 without resolve_fn
                r_bad_cid = router.handle(
                    "POST",
                    "/api/portal/media/channels",
                    headers=h,
                    body=json.dumps({"channel_id": "not-uc-id"}).encode(),
                )
                self.assertEqual(r_bad_cid.status, 400)
                self.assertEqual(resolve_calls[0], 0)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
