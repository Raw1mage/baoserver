"""Unit tests for MediaQueueManager play modes, queue mutations, snapshots, and hydration hooks (W1-3)."""
from __future__ import annotations

import random
import unittest

from baoserver.core.media_models import MediaTrack, PlaybackSnapshot
from baoserver.core.media_queue import MediaQueueManager


def _tracks(n: int = 3) -> list[MediaTrack]:
    return [MediaTrack(video_id=f"vidTrack00{i}", title=f"Track {i}", author="Ch", length_seconds=120 + i) for i in range(n)]


class MediaQueueModesTest(unittest.TestCase):
    def test_sequential_repeat_all_repeat_one_and_deterministic_shuffle(self):
        mq = MediaQueueManager(rng=random.Random(42))
        t0, t1, t2 = _tracks(3)
        mq.set_queue("dev-1", [t0, t1, t2], playlist_id="pl-1", playlist_title="晨間歌單")

        # sequential stops at boundaries
        self.assertIsNone(mq.prev_track("dev-1"))
        self.assertEqual(mq.next_track("dev-1")[0].video_id, t1.video_id)
        self.assertEqual(mq.next_track("dev-1")[0].video_id, t2.video_id)
        self.assertIsNone(mq.next_track("dev-1"))
        self.assertEqual(mq.prev_track("dev-1")[0].video_id, t1.video_id)

        # repeat_one stays on current track and sets has_next=True
        snap_r1 = mq.set_play_mode("dev-1", "repeat_one")
        self.assertEqual(snap_r1["play_mode"], "repeat_one")
        self.assertTrue(snap_r1["has_next"])
        tr_r1, _, has_n1 = mq.next_track("dev-1")
        self.assertEqual(tr_r1.video_id, t1.video_id)
        self.assertTrue(has_n1)

        # repeat_all wraps around cleanly in both directions
        mq.set_play_mode("dev-1", "repeat_all")
        self.assertEqual(mq.next_track("dev-1")[0].video_id, t2.video_id)
        self.assertEqual(mq.next_track("dev-1")[0].video_id, t0.video_id)
        self.assertEqual(mq.prev_track("dev-1")[0].video_id, t2.video_id)

        # shuffle starts from current track and covers every item once
        snap_shuf = mq.set_play_mode("dev-1", "shuffle")
        self.assertEqual(snap_shuf["play_mode"], "shuffle")
        seen = [mq.current_track("dev-1")[0].video_id]
        while True:
            nxt = mq.next_track("dev-1")
            if nxt is None:
                break
            seen.append(nxt[0].video_id)
        self.assertEqual(sorted(seen), sorted([t0.video_id, t1.video_id, t2.video_id]))

        with self.assertRaises(ValueError):
            mq.set_play_mode("dev-1", "invalid_mode")

    def test_insert_next_append_reorder_jump_to_remove_and_snapshot(self):
        mq = MediaQueueManager()
        t0, t1, t2 = _tracks(3)
        t_extra = MediaTrack(video_id="vidExtra009", title="Extra")
        t_tail = MediaTrack(video_id="vidTail0010", title="Tail")

        mq.set_queue("dev-2", [t0, t1, t2])
        snap = mq.insert_next("dev-2", t_extra)
        self.assertEqual([t["video_id"] for t in snap["tracks"]], [t0.video_id, t_extra.video_id, t1.video_id, t2.video_id])
        self.assertEqual(snap["current_index"], 0)

        snap = mq.append("dev-2", [t_tail])
        self.assertEqual([t["video_id"] for t in snap["tracks"]], [t0.video_id, t_extra.video_id, t1.video_id, t2.video_id, t_tail.video_id])

        # Jump to index 2 (t1) then move index 2 -> 4 preserves cur_index tracking t1
        tr_j, tok_j, _ = mq.jump_to("dev-2", 2)
        self.assertEqual(tr_j.video_id, t1.video_id)
        self.assertEqual(mq.resolve_token(tok_j), t1.video_id)
        snap = mq.reorder("dev-2", 2, 4)
        self.assertEqual(snap["current_index"], 4)
        self.assertEqual(snap["current_track"]["video_id"], t1.video_id)

        # Remove track before current adjusts index cleanly; removing last clears queue
        snap = mq.remove("dev-2", 0)
        self.assertEqual(snap["current_index"], 3)
        self.assertEqual(snap["current_track"]["video_id"], t1.video_id)

        mq.set_play_state("dev-2", "paused")
        self.assertEqual(mq.snapshot("dev-2")["play_state"], "paused")

        for _ in range(4):
            snap = mq.remove("dev-2", 0)
        self.assertEqual(snap["track_count"], 0)
        self.assertFalse(mq.has_active_queue("dev-2"))

    def test_lazy_hydration_and_persist_hooks_without_upward_imports(self):
        persisted: list[tuple[str, dict]] = []
        stored = {
            "playlist_id": "pl-db",
            "playlist_title": "睡前清單",
            "play_mode": "repeat_all",
            "play_state": "playing",
            "current_index": 1,
            "tracks": [t.to_dict() for t in _tracks(3)],
        }
        mq = MediaQueueManager(
            hydration_fn=lambda dev: stored if dev == "dev-warm" else None,
            persist_fn=lambda dev, snap: persisted.append((dev, snap)),
        )
        # Before hydration, next_track triggers hydration from external store without portal imports
        res = mq.next_track("dev-warm")
        self.assertIsNotNone(res)
        self.assertEqual(res[0].video_id, "vidTrack002")
        self.assertTrue(mq.has_active_queue("dev-warm"))
        self.assertEqual(persisted[-1][0], "dev-warm")
        self.assertEqual(persisted[-1][1]["playlist_id"], "pl-db")
        self.assertEqual(PlaybackSnapshot(devid="x").to_dict()["devid"], "x")


if __name__ == "__main__":
    unittest.main()
