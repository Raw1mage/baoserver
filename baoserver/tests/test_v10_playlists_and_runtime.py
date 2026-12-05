"""Offline tests for SQLite v10 migration, PlaylistStore, cold-start hydration, PortalRuntime split, and ringtone binding (W4-1..W4-3)."""
from __future__ import annotations

import ast
import os
import tempfile
import unittest

from baoserver.core.config import BaoConfig
from baoserver.core.media_models import MediaTrack
from baoserver.core.media_queue import MediaQueueManager
from baoserver.portal.auth import AuthService
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalForbiddenError,
    PortalNotFoundError,
    PortalValidationError,
    run_migrations,
)
from baoserver.portal.migrations import apply_v10_migration
from baoserver.portal.playlists import PlaylistStore
from baoserver.portal.runtime import PortalRuntime


class V10PlaylistsAndRuntimeTests(unittest.TestCase):
    def test_no_import_cycle_between_db_and_migrations(self):
        mig_path = os.path.join("baoserver", "portal", "migrations.py")
        with open(mig_path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=mig_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = str(node.module or "")
                self.assertNotEqual(mod, "baoserver.portal.db")
                self.assertFalse(mod.endswith(".db"))
                if node.level > 0:
                    self.assertNotEqual(node.module, "db")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name, "baoserver.portal.db")
                    self.assertFalse(alias.name.endswith(".db"))

    def test_v10_migration_idempotent_and_tables_present(self):
        db = PortalDatabase(":memory:")
        self.assertGreaterEqual(run_migrations(db), 11)
        apply_v10_migration(db)
        tables = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertTrue(
            {"media_playlists", "media_playlist_items", "device_playback_state", "media_play_history"}.issubset(tables)
        )
        db.close()

    def test_playlist_crud_dedup_reorder_tenant_isolation_and_history(self):
        db = PortalDatabase(":memory:")
        auth = AuthService(db)
        u1 = auth.create_user("owner1", "StrongPass123!", role="owner")
        u2 = auth.create_user("owner2", "StrongPass123!", role="owner")
        store = PlaylistStore(db)

        pl = store.create_playlist(u1.user_id, name="睡前故事", alias="故事", pinned=True)
        with self.assertRaises(PortalConflictError):
            store.create_playlist(u1.user_id, name="睡前故事")

        # Tenant isolation across u1 and u2
        with self.assertRaises(PortalNotFoundError):
            store.get_playlist(u2.user_id, pl["playlist_id"])
        with self.assertRaises(PortalNotFoundError):
            store.add_items(u2.user_id, pl["playlist_id"], [{"video_id": "abc12345678", "title": "x"}])

        add_res = store.add_items(
            u1.user_id,
            pl["playlist_id"],
            [
                MediaTrack(video_id="vid_000001", title="第一首", author="作者A", length_seconds=120),
                MediaTrack(video_id="vid_000002", title="第二首", author="作者B", length_seconds=240),
                MediaTrack(video_id="vid_000001", title="重複首", author="作者A", length_seconds=120),
                MediaTrack(video_id="vid_000003", title="第三首", author="作者C", length_seconds=180),
            ],
            deduplicate=True,
        )
        self.assertEqual(add_res["added_count"], 3)
        self.assertEqual(add_res["skipped_duplicates"], 1)
        items = add_res["items"]
        self.assertEqual([i["position"] for i in items], [0, 1, 2])

        # Reorder cleanly avoids UNIQUE(playlist_id, position) collision
        reversed_ids = [items[2]["item_id"], items[0]["item_id"], items[1]["item_id"]]
        reordered = store.reorder_items(u1.user_id, pl["playlist_id"], reversed_ids)
        self.assertEqual([i["video_id"] for i in reordered], ["vid_000003", "vid_000001", "vid_000002"])
        self.assertEqual([i["position"] for i in reordered], [0, 1, 2])

        # Remove middle item and check contiguous positions
        after_rm = store.remove_item(u1.user_id, pl["playlist_id"], reordered[1]["item_id"])
        self.assertEqual([i["video_id"] for i in after_rm], ["vid_000003", "vid_000002"])
        self.assertEqual([i["position"] for i in after_rm], [0, 1])

        # History tenant isolation
        store.record_history(u1.user_id, devid="bao-01", video_id="vid_000003", title="第三首", source="voice")
        self.assertEqual(len(store.list_history(u1.user_id)), 1)
        self.assertEqual(len(store.list_history(u2.user_id)), 0)
        db.close()

    def test_runtime_cold_start_hydration_sync_and_ringtone_from_track(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.db_path = os.path.join(td, "portal.db")
            rt = PortalRuntime(cfg, master_key=os.urandom(32))
            try:
                owner = rt.auth.create_user("alice", "StrongPass123!", role="owner")
                other = rt.auth.create_user("bob01", "StrongPass123!", role="owner")
                rt.registry.bind_device("bao-01", user_id=owner.user_id)

                pl = rt.playlists.create_playlist(owner.user_id, name="早晨新聞", alias="新聞")
                rt.playlists.add_items(
                    owner.user_id,
                    pl["playlist_id"],
                    [
                        MediaTrack(video_id="dQw4w9WgXcQ", title="News 1", author="CH", length_seconds=90),
                        MediaTrack(video_id="M7lc1UVf-VE", title="News 2", author="CH", length_seconds=110),
                    ],
                )

                # Set queue via rt.media_queue -> persists to SQLite device_playback_state automatically
                tracks = rt.playlists.get_tracks_for_voice("新聞", owner_user_id=owner.user_id)
                self.assertEqual(len(tracks), 2)
                rt.media_queue.set_queue(
                    "bao-01",
                    tracks,
                    playlist_id=pl["playlist_id"],
                    playlist_title=pl["name"],
                    play_mode="repeat_all",
                )
                rt.set_device_play_mode("bao-01", "shuffle")
                rt.sync_playback_status("bao-01", {"play_state": "paused"})

                # Fresh queue manager cold-start hydration
                fresh_mq = MediaQueueManager(ttl_s=3600)
                snap = rt.playlists.hydrate_media_queue("bao-01", fresh_mq)
                self.assertIsNotNone(snap)
                assert snap is not None
                self.assertEqual(snap["playlist_id"], pl["playlist_id"])
                self.assertEqual(snap["play_mode"], "shuffle")
                self.assertEqual(snap["play_state"], "paused")
                self.assertEqual(snap["track_count"], 2)

                # Facade delegations stay intact
                summary = rt.get_routing_summary(user_id=owner.user_id, devid="bao-01")
                self.assertIn("llm", summary)
                self.assertIn("tts", summary)

                # 1-click playlist track -> alarm ringtone binding + validation/ownership
                created_alarm = rt.box_controls.set_alarm_ringtone_from_track(
                    owner.user_id,
                    "bao-01",
                    {"time_hhmm": "07:30", "label": "早安音樂", "video_id": "dQw4w9WgXcQ", "title": "News 1"},
                )
                self.assertEqual(created_alarm["ringtone_type"], "youtube")
                self.assertEqual(created_alarm["ringtone_video_id"], "dQw4w9WgXcQ")
                self.assertEqual(created_alarm["ringtone_title"], "News 1")

                updated_alarm = rt.box_controls.set_alarm_ringtone_from_track(
                    owner.user_id,
                    "bao-01",
                    created_alarm["alarm_id"],
                    video_id="M7lc1UVf-VE",
                    title="News 2",
                )
                self.assertEqual(updated_alarm["ringtone_video_id"], "M7lc1UVf-VE")

                with self.assertRaises(PortalForbiddenError):
                    rt.box_controls.set_alarm_ringtone_from_track(
                        other.user_id,
                        "bao-01",
                        created_alarm["alarm_id"],
                        video_id="dQw4w9WgXcQ",
                        title="Hijack",
                    )
                with self.assertRaises(PortalValidationError):
                    rt.box_controls.set_alarm_ringtone_from_track(
                        owner.user_id,
                        "bao-01",
                        created_alarm["alarm_id"],
                        video_id="bad!!",
                        title="Invalid",
                    )
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
