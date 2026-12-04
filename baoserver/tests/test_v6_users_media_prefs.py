"""Unit tests for A2 v6 schema migration, owner /portal/users (D-13), and /portal/media isolation."""
from __future__ import annotations

import json
import os
import re
import tempfile
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.db import PortalDatabase, run_migrations
from baoserver.portal.media_prefs import MAX_CHANNELS_PER_USER
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter
from baoserver.providers.media.rss_channels import ResolvedChannel, RssChannelClient
from baoserver.providers.media.standalone import MediaRouterClient, StandaloneMediaClient
from baoserver.providers.media.ytlite import MediaTrack


def _cookie_kv(resp) -> str:
    return (resp.cookies or [""])[0].split(";", 1)[0]


def _make_runtime(td: str, *, rss_client: RssChannelClient | None = None) -> tuple[PortalRuntime, PortalRouter]:
    cfg = BaoConfig()
    cfg.portal.enabled = True
    cfg.portal.db_path = os.path.join(td, "portal.db")
    cfg.portal.allow_insecure_http_dev = True
    cfg.ytlite.enabled = True
    cfg.ytlite.engine_mode = "standalone"

    st = StandaloneMediaClient(enabled=True, rss_client=rss_client)
    router_client = MediaRouterClient(engine_mode="standalone", standalone=st, enabled=True)
    rt = PortalRuntime(cfg, master_key=os.urandom(32), ytlite_client=router_client)
    router = PortalRouter(rt, api_rate_limiter=SlidingWindowRateLimiter(max_attempts=500, window_s=60.0))
    return rt, router


class V6UsersAndMediaPrefsTest(unittest.TestCase):
    def test_v5_to_v6_migration_idempotent_and_preserves_existing_rows(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "upgrade.db")
            db = PortalDatabase(db_path, auto_migrate=False)
            try:
                # Seed schema v1..v5 cleanly, then upgrade to v6.
                with db.transaction():
                    db.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
                from baoserver.portal.db import _MIGRATION_V1_STATEMENTS, _apply_v2_migration, _apply_v3_migration, _apply_v4_migration, _apply_v5_migration

                with db.transaction():
                    for stmt in _MIGRATION_V1_STATEMENTS:
                        db.execute(stmt)
                    _apply_v2_migration(db)
                    _apply_v3_migration(db)
                    _apply_v4_migration(db)
                    _apply_v5_migration(db)
                    for v in (1, 2, 3, 4, 5):
                        db.execute("INSERT INTO schema_migrations VALUES (?, '2026-12-03T00:00:00Z')", (v,))
                    db.execute(
                        "INSERT INTO users (user_id, username, password_hash, role, host_quota_entitled, created_at) VALUES ('u1', 'legacy_own', 'h', 'owner', 1, '2026-12-03T00:00:00Z')"
                    )
                self.assertEqual(run_migrations(db), 7)
                self.assertEqual(run_migrations(db), 7)
                vers = [r["version"] for r in db.fetchall("SELECT version FROM schema_migrations ORDER BY version")]
                self.assertEqual(vers, [1, 2, 3, 4, 5, 6, 7])
                u_row = db.fetchone("SELECT username, ytlite_entitled FROM users WHERE user_id = 'u1'")
                self.assertEqual(u_row["username"], "legacy_own")
                self.assertEqual(u_row["ytlite_entitled"], 1)
                for tbl in ("user_media_channels", "user_media_topics", "user_media_blocks"):
                    cnt = db.scalar(f"SELECT COUNT(*) FROM {tbl}", default=-1)
                    self.assertEqual(cnt, 0)
            finally:
                db.close()

    def test_tv3_tv4_owner_users_rbac_d13_isolation_session_revocation_and_last_owner(self):
        with tempfile.TemporaryDirectory() as td:
            rt, router = _make_runtime(td)
            try:
                owner = rt.auth.create_user("owner1", "OwnerPass!123", role="owner", host_quota_entitled=True)
                member = rt.auth.create_user("alice", "AlicePass!123", role="member", host_quota_entitled=True)

                _, ctx_owner = rt.sessions.create_session(owner.user_id)
                tok_owner = rt.sessions.create_session(owner.user_id)[0]
                tok_mem1, ctx_mem1 = rt.sessions.create_session(member.user_id)
                tok_mem2, _ = rt.sessions.create_session(member.user_id)
                c_owner = f"bao_sid={tok_owner}"
                c_mem1 = f"bao_sid={tok_mem1}"

                # Reload owner session via token to match csrf token cleanly
                ctx_own_real = rt.sessions.validate_session(tok_owner)
                assert ctx_own_real is not None

                # TV-3: Member denied 403 PORTAL_OWNER_REQUIRED on /portal/users and API
                r_m_page = router.handle("GET", "/portal/users", headers={"Cookie": c_mem1})
                self.assertEqual(r_m_page.status, 403)
                self.assertEqual(json.loads(r_m_page.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                r_m_patch = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={"Cookie": c_mem1, "X-CSRF-Token": ctx_mem1.csrf_token, "Content-Type": "application/json"},
                    body=json.dumps({"ytlite_entitled": False}).encode(),
                )
                self.assertEqual(r_m_patch.status, 403)
                self.assertEqual(json.loads(r_m_patch.body)["error"]["code"], "PORTAL_OWNER_REQUIRED")

                # TV-2 (v7): host_quota_entitled retired with 400 PORTAL_INVALID_INPUT; ytlite_entitled works independently
                r_o_retired = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"host_quota_entitled": True}).encode(),
                )
                self.assertEqual(r_o_retired.status, 400)
                self.assertEqual(json.loads(r_o_retired.body)["error"]["code"], "PORTAL_INVALID_INPUT")

                r_o_patch1 = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"ytlite_entitled": False}).encode(),
                )
                self.assertEqual(r_o_patch1.status, 200)
                u_after1 = json.loads(r_o_patch1.body)["user"]
                self.assertFalse(u_after1["ytlite_entitled"])
                self.assertNotIn("host_quota_entitled", u_after1)

                # Disabling member atomically deletes all active sessions
                self.assertEqual(rt.db.scalar("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (member.user_id,)), 2)
                r_o_patch2 = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{member.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"disabled": True}).encode(),
                )
                self.assertEqual(r_o_patch2.status, 200)
                self.assertTrue(json.loads(r_o_patch2.body)["user"]["disabled"])
                self.assertEqual(rt.db.scalar("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (member.user_id,)), 0)
                self.assertIsNone(rt.sessions.validate_session(tok_mem2))

                # Last active owner cannot be disabled (409 PORTAL_LAST_OWNER_PROTECTED)
                r_last = router.handle(
                    "PATCH",
                    f"/api/portal/admin/users/{owner.user_id}",
                    headers={
                        "Cookie": c_owner,
                        "X-CSRF-Token": ctx_own_real.csrf_token,
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"disabled": True}).encode(),
                )
                self.assertEqual(r_last.status, 409)
                self.assertEqual(json.loads(r_last.body)["error"]["code"], "PORTAL_LAST_OWNER_PROTECTED")
            finally:
                rt.close()

    def test_tv5_media_prefs_tenant_isolation_resolve_rss_preview_and_quotas(self):
        atom_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">'
            b"<title>Taiwan Bar</title>"
            b"<entry><yt:videoId>vidAtom0001</yt:videoId><title>EP 1 History</title>"
            b"<author><name>Taiwan Bar</name></author><yt:channelId>UC_x5XG1OV2P6uZZ5FSM9Ttw</yt:channelId></entry>"
            b"</feed>"
        )
        rss = RssChannelClient(
            http_get_fn=lambda _u, _t: atom_xml,
            resolve_fn=lambda _u, _t: ResolvedChannel("UC_x5XG1OV2P6uZZ5FSM9Ttw", "@taiwanbar", "Taiwan Bar"),
        )
        with tempfile.TemporaryDirectory() as td:
            rt, router = _make_runtime(td, rss_client=rss)
            try:
                u_a = rt.auth.create_user("alice", "AlicePass!123", role="member")
                u_b = rt.auth.create_user("bob", "BobPass!!123", role="member")
                tok_a, ctx_a = rt.sessions.create_session(u_a.user_id)
                tok_b, ctx_b = rt.sessions.create_session(u_b.user_id)
                h_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                h_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # Bob resolves @taiwanbar, saves it, and previews Atom RSS
                r_res = router.handle(
                    "POST",
                    "/api/portal/media/channels/resolve",
                    headers=h_b,
                    body=json.dumps({"input": "@taiwanbar", "preview": True, "save": True}).encode(),
                )
                self.assertEqual(r_res.status, 201)
                res_data = json.loads(r_res.body)
                bob_row_id = res_data["channel"]["id"]
                self.assertEqual(res_data["channel"]["channel_id"], "UC_x5XG1OV2P6uZZ5FSM9Ttw")
                self.assertEqual(len(res_data["videos"]), 1)
                self.assertEqual(res_data["videos"][0]["video_id"], "vidAtom0001")

                # TV-5: Alice attempting to delete or preview Bob's channel row gets 404 PORTAL_NOT_FOUND
                r_cross_del = router.handle("DELETE", f"/api/portal/media/channels/{bob_row_id}", headers=h_a)
                self.assertEqual(r_cross_del.status, 404)
                self.assertEqual(json.loads(r_cross_del.body)["error"]["code"], "PORTAL_NOT_FOUND")
                r_cross_prev = router.handle("GET", f"/api/portal/media/channels/{bob_row_id}/preview", headers=h_a)
                self.assertEqual(r_cross_prev.status, 404)
                self.assertEqual(len(rt.media_prefs.list_preferences(u_b.user_id)["channels"]), 1)

                # Invalid channel ID / invalid duration bounds rejected with 400
                r_bad = router.handle(
                    "POST",
                    "/api/portal/media/blocks",
                    headers=h_a,
                    body=json.dumps({"block_type": "channel", "pattern": "not-uc-id"}).encode(),
                )
                self.assertEqual(r_bad.status, 400)

                # Quota enforcement: > 50 channels -> 400 PORTAL_QUOTA_LIMIT
                for i in range(MAX_CHANNELS_PER_USER):
                    cid = f"UC{i:022d}"
                    rt.media_prefs.add_channel(u_a.user_id, channel_id=cid, title=f"Ch {i}")
                r_over = router.handle(
                    "POST",
                    "/api/portal/media/channels",
                    headers=h_a,
                    body=json.dumps({"channel_id": "UC9999999999999999999999", "title": "Overflow"}).encode(),
                )
                self.assertEqual(r_over.status, 400)
                self.assertEqual(json.loads(r_over.body)["error"]["code"], "PORTAL_QUOTA_LIMIT")
            finally:
                rt.close()

    def test_new_static_js_zero_unsafe_dom_sinks(self):
        static_dir = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "portal", "static")
        )
        unsafe_rx = re.compile(r"(innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\()")
        for fname in ("app.js", "ytlite.js", "users.js", "media_prefs.js"):
            p = os.path.join(static_dir, fname)
            self.assertTrue(os.path.isfile(p), fname)
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            self.assertIsNone(unsafe_rx.search(txt), f"unsafe DOM sink in {fname}")


if __name__ == "__main__":
    unittest.main()
