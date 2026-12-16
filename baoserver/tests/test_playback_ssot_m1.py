"""Unit tests for M1 playback SSOT core: v13 migration, models, EventBus, DevicePlaybackActor, and MediaQueueManager."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
import unittest

from baoserver.core.media_models import (
    MediaTrack,
    PlaybackSnapshot,
    VALID_INTERRUPT_STATES,
    VALID_MEDIA_STATES,
    project_legacy_play_state,
)
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.playback_actor import DevicePlaybackActor, PlaybackEffect
from baoserver.core.playback_event_bus import KEEPALIVE_FRAME, PlaybackEventBus
from baoserver.portal.db import PortalDatabase, apply_v12_migration, apply_v13_migration, run_migrations
from baoserver.portal.migrations import table_columns
from baoserver.portal.playlists import PlaylistStore


def _scratch_dir(name: str) -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    root = os.path.join(base, "scratch", "baoserver-ssot-m1-tests", name)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root, mode=0o700, exist_ok=True)
    return root


def _tracks(n: int = 3) -> list[MediaTrack]:
    return [MediaTrack(video_id=f"vidSsot000{i}", title=f"Track {i}", author="Artist", length_seconds=90 + i) for i in range(n)]


def _seed_user_and_device(db: PortalDatabase, devid: str = "dev-ssot-01") -> str:
    uid = f"usr-{devid}"
    now = "2026-12-07T00:00:00Z"
    with db.transaction():
        db.execute(
            "INSERT INTO users (user_id, username, password_hash, role, created_at) VALUES (?, ?, ?, 'owner', ?)",
            (uid, f"ssot_{devid}", "hash", now),
        )
        db.execute(
            "INSERT INTO devices (devid, owner_user_id) VALUES (?, ?)",
            (devid, uid),
        )
    return uid


class PlaybackSsotM1Test(unittest.TestCase):
    def test_v13_migration_idempotent_and_play_state_projection(self) -> None:
        td = _scratch_dir("v13-mig")
        try:
            db = PortalDatabase(os.path.join(td, "portal.db"))
            try:
                # run_migrations runs through v15
                ver = run_migrations(db)
                self.assertEqual(ver, 15)
                cols = table_columns(db, "device_playback_state")
                for col in (
                    "media_state", "state_seq", "epoch_id", "interrupt_state", "interrupted_by",
                    "resume_eligible", "last_intent_id", "last_source", "last_speaker_report_at", "error_code",
                ):
                    self.assertIn(col, cols)

                # Idempotent repeat invocation preserves custom values
                uid = _seed_user_and_device(db, "dev-m1")
                store = PlaylistStore(db)
                for ms, expected_ps in (
                    ("idle", "stopped"),
                    ("playing", "playing"),
                    ("paused", "paused"),
                    ("stopped", "stopped"),
                    ("interrupted", "paused"),
                    ("error", "stopped"),
                ):
                    saved = store.save_playback_state(
                        "dev-m1",
                        {
                            "devid": "dev-m1",
                            "media_state": ms,
                            "state_seq": 4,
                            "epoch_id": 2,
                            "interrupt_state": "alarm_nag" if ms == "interrupted" else "none",
                            "interrupted_by": "alarm_nag" if ms == "interrupted" else None,
                            "resume_eligible": False,
                            "error_code": "http_502" if ms == "error" else None,
                            "tracks": [t.to_dict() for t in _tracks(2)],
                        },
                        user_id=uid,
                    )
                    self.assertIsNotNone(saved)
                    self.assertEqual(saved["play_state"], expected_ps)
                    self.assertEqual(saved["media_state"], ms)

                apply_v13_migration(db)
                after = store.get_playback_state("dev-m1")
                self.assertEqual(after["media_state"], "error")
                self.assertEqual(after["error_code"], "http_502")
                self.assertEqual(after["state_seq"], 4)
            finally:
                db.close()

            # Pre-v13 DB upgraded in place backfills media_state from play_state
            db2 = PortalDatabase(os.path.join(td, "legacy.db"), auto_migrate=False)
            try:
                from baoserver.portal.migrations import _apply_v1_migration, apply_v2_migration, apply_v3_migration, apply_v4_migration, apply_v5_migration, apply_v6_migration, apply_v7_migration, apply_v8_migration, apply_v9_migration, apply_v10_migration, apply_v11_migration
                with db2.transaction():
                    _apply_v1_migration(db2)
                    for fn in (apply_v2_migration, apply_v3_migration, apply_v4_migration, apply_v5_migration, apply_v6_migration):
                        fn(db2)
                    apply_v7_migration(db2, utc_now_iso_fn=lambda: "2026-12-07T00:00:00Z")
                    for fn in (apply_v8_migration, apply_v9_migration, apply_v10_migration, apply_v11_migration, apply_v12_migration):
                        fn(db2)
                uid2 = _seed_user_and_device(db2, "dev-leg")
                with db2.transaction():
                    db2.execute(
                        "INSERT INTO device_playback_state (devid, user_id, current_index, play_mode, play_state, updated_at) VALUES (?, ?, 0, 'sequential', 'playing', '2026-12-07T00:00:00Z')",
                        ("dev-leg", uid2),
                    )
                apply_v13_migration(db2)
                apply_v13_migration(db2)
                row = db2.fetchone("SELECT play_state, media_state FROM device_playback_state WHERE devid = ?", ("dev-leg",))
                self.assertEqual(row["play_state"], "playing")
                self.assertEqual(row["media_state"], "playing")
            finally:
                db2.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_models_backward_compatibility(self) -> None:
        self.assertEqual(VALID_MEDIA_STATES, ("idle", "playing", "paused", "stopped", "interrupted", "error"))
        self.assertEqual(VALID_INTERRUPT_STATES, ("none", "wakeup", "alarm_local", "alarm_nag", "tts_broadcast", "mcp_voice"))
        self.assertEqual(project_legacy_play_state("interrupted"), "paused")
        self.assertEqual(project_legacy_play_state("error"), "stopped")
        snap = PlaybackSnapshot(devid="d1").to_dict()
        self.assertEqual(snap["devid"], "d1")
        self.assertEqual(snap["media_state"], "idle")
        self.assertEqual(snap["interrupt_state"], "none")
        self.assertEqual(snap["state_seq"], 0)
        self.assertEqual(snap["epoch_id"], 0)

    def test_actor_dual_channel_preemption_and_resume_policy(self) -> None:
        now_box = [100.0]
        wall_box = [1700000000.0]
        effects: list[PlaybackEffect] = []
        bus = PlaybackEventBus(keepalive_s=0.05)
        actor = DevicePlaybackActor(
            event_bus=bus,
            dispatch_fn=effects.append,
            clock=lambda: now_box[0],
            wall_clock=lambda: wall_box[0],
            debounce_s=0.0,
            wakeup_suppress_s=3.0,
            tts_suppress_s=5.0,
        )
        dev = "dev-dual-1"
        res = actor.set_queue(dev, _tracks(3), source="portal")
        self.assertTrue(res.committed)
        self.assertEqual(res.snapshot["media_state"], "playing")
        start_epoch = res.snapshot["epoch_id"]

        # 1) wakeup -> resume_eligible=True + suppresses BoxStatus(action="0") for 3s -> resumes on interrupt_end
        s_wk = actor.interrupt_start(dev, "wakeup")
        self.assertEqual(s_wk["media_state"], "interrupted")
        self.assertEqual(s_wk["play_state"], "paused")
        self.assertTrue(s_wk["resume_eligible"])
        self.assertEqual(s_wk["epoch_id"], start_epoch)
        s_end_wk = actor.interrupt_end(dev, "wakeup")
        self.assertEqual(s_end_wk["media_state"], "playing")
        self.assertEqual(effects[-1].command, "resume")

        # Within 3s of wakeup start, speaker transient action="0" is suppressed
        now_box[0] = 101.0
        s_sup = actor.reconcile_box_status(dev, {"action": "0"})
        self.assertEqual(s_sup["media_state"], "playing")
        # After 3s window expires, action="0" outside suppress transitions playing -> paused
        now_box[0] = 105.0
        s_pau = actor.reconcile_box_status(dev, {"action": "0"})
        self.assertEqual(s_pau["media_state"], "paused")

        # Interrupting while paused must NOT auto-resume into playing
        actor.interrupt_start(dev, "alarm_local")
        s_still_pau = actor.interrupt_end(dev, "alarm_local")
        self.assertEqual(s_still_pau["media_state"], "paused")

        # 2) alarm_local while playing -> resumes
        actor.resume(dev)
        self.assertEqual(actor.interrupt_start(dev, "alarm_local")["media_state"], "interrupted")
        self.assertEqual(actor.interrupt_end(dev, "alarm_local")["media_state"], "playing")

        # 3) tts_broadcast while playing -> suppresses action="0" and resumes
        actor.interrupt_start(dev, "tts_broadcast")
        self.assertEqual(actor.reconcile_box_status(dev, {"action": "0"})["media_state"], "interrupted")
        self.assertEqual(actor.interrupt_end(dev, "tts_broadcast")["media_state"], "playing")

        # 4) alarm_nag while playing -> resume_eligible=False -> stays paused on ack/end
        s_nag = actor.interrupt_start(dev, "alarm_nag")
        self.assertFalse(s_nag["resume_eligible"])
        # Mismatched interrupt_end is ignored
        s_ignored = actor.interrupt_end(dev, "tts_broadcast")
        self.assertEqual(s_ignored["interrupt_state"], "alarm_nag")
        s_nag_end = actor.interrupt_end(dev, "alarm_nag")
        self.assertEqual(s_nag_end["media_state"], "paused")
        self.assertEqual(s_nag_end["interrupt_state"], "none")

        # 5) mcp_voice -> paused by default, playing when resume_media=True
        actor.resume(dev)
        actor.interrupt_start(dev, "mcp_voice")
        self.assertEqual(actor.interrupt_end(dev, "mcp_voice")["media_state"], "paused")
        actor.resume(dev)
        actor.interrupt_start(dev, "mcp_voice")
        self.assertEqual(actor.interrupt_end(dev, "mcp_voice", resume_media=True)["media_state"], "playing")
        actor.shutdown()

    def test_actor_concurrency_abort_gate_and_epoch_staleness(self) -> None:
        td = _scratch_dir("actor-conc")
        try:
            db = PortalDatabase(os.path.join(td, "portal.db"))
            try:
                run_migrations(db)
                uid = _seed_user_and_device(db, "dev-conc")
                store = PlaylistStore(db)
                persisted_seqs: list[int] = []
                bus = PlaybackEventBus()

                def _persist(devid: str, snap: dict) -> None:
                    persisted_seqs.append(int(snap["state_seq"]))
                    store.save_playback_state(devid, snap, user_id=uid)

                actor: DevicePlaybackActor | None = None
                dispatched_inside_lock: list[bool] = []

                def _dispatch(eff: PlaybackEffect) -> None:
                    # Must be safe to call actor read method without deadlock outside slot.lock
                    assert actor is not None
                    dispatched_inside_lock.append(actor.is_epoch_current(eff.devid, eff.epoch_id))

                actor = DevicePlaybackActor(
                    event_bus=bus,
                    persist_fn=_persist,
                    hydration_fn=store.hydrate_actor_state,
                    dispatch_fn=_dispatch,
                )

                # Cancelled voice commit aborts cleanly with zero mutation
                cancel_ev = threading.Event()
                cancel_ev.set()
                aborted = actor.commit_voice_queue("dev-conc", _tracks(2), cancel_ev=cancel_ev, source="voice")
                self.assertFalse(aborted.committed)
                self.assertEqual(aborted.reason, "PLAYBACK_DEADLINE_ABORTED")
                self.assertEqual(persisted_seqs, [])
                self.assertIsNone(store.get_playback_state("dev-conc"))

                # Commit valid queue
                r0 = actor.commit_voice_queue("dev-conc", _tracks(5), source="voice")
                self.assertTrue(r0.committed)
                ep1 = r0.snapshot["epoch_id"]
                self.assertTrue(all(dispatched_inside_lock))

                # Concurrent mutations must keep state_seq strictly monotonic and SQLite synced to final RAM snapshot
                errors: list[Exception] = []

                def _worker(tid: int) -> None:
                    try:
                        for j in range(15):
                            op = (tid + j) % 5
                            if op == 0:
                                actor.next_track("dev-conc", source=f"t{tid}")
                            elif op == 1:
                                actor.pause("dev-conc", source=f"t{tid}")
                            elif op == 2:
                                actor.resume("dev-conc", source=f"t{tid}")
                            elif op == 3:
                                actor.set_play_mode("dev-conc", "repeat_all", source=f"t{tid}")
                            else:
                                actor.jump_to("dev-conc", j % 5, source=f"t{tid}")
                    except Exception as exc:
                        errors.append(exc)

                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10)
                self.assertEqual(errors, [])
                self.assertEqual(persisted_seqs, list(range(1, len(persisted_seqs) + 1)))

                ram_snap = actor.get_snapshot("dev-conc")
                db_state = store.get_playback_state("dev-conc")
                self.assertIsNotNone(db_state)
                self.assertEqual(db_state["state_seq"], ram_snap["state_seq"])
                self.assertEqual(db_state["epoch_id"], ram_snap["epoch_id"])
                self.assertEqual(db_state["media_state"], ram_snap["media_state"])
                self.assertEqual(db_state["play_state"], ram_snap["play_state"])
                self.assertEqual(db_state["current_index"], ram_snap["current_index"])

                # Stale epoch report_stream_error is ignored; current epoch transitions to error
                actor.play("dev-conc")
                cur_ep = actor.current_epoch_id("dev-conc")
                self.assertGreater(cur_ep, ep1)
                ignored = actor.report_stream_error("dev-conc", epoch_id=ep1, error_code="http_502")
                self.assertIsNone(ignored["error_code"])
                erred = actor.report_stream_error("dev-conc", epoch_id=cur_ep, error_code="http_502")
                self.assertEqual(erred["media_state"], "error")
                self.assertEqual(erred["play_state"], "stopped")
                self.assertEqual(erred["error_code"], "http_502")

                # MQTT connect reset preserves queue & current_index while forcing stopped
                actor.jump_to("dev-conc", 2)
                reset_snap = actor.handle_mqtt_connect_reset("dev-conc")
                self.assertEqual(reset_snap["media_state"], "stopped")
                self.assertEqual(reset_snap["current_index"], 2)
                self.assertEqual(reset_snap["track_count"], 5)

                # Cold restart actor hydrates state_seq & epoch_id monotonically from SQLite
                actor2 = DevicePlaybackActor(persist_fn=_persist, hydration_fn=store.hydrate_actor_state)
                r_cold = actor2.get_snapshot("dev-conc")
                self.assertEqual(r_cold["state_seq"], reset_snap["state_seq"])
                self.assertEqual(r_cold["epoch_id"], reset_snap["epoch_id"])
                actor.shutdown()
                actor2.shutdown()
            finally:
                db.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_media_queue_eviction_and_clear_do_not_resurrect_playing(self) -> None:
        td = _scratch_dir("mq-evict")
        try:
            db = PortalDatabase(os.path.join(td, "portal.db"))
            try:
                run_migrations(db)
                _seed_user_and_device(db, "dev-ttl")
                store = PlaylistStore(db)
                now_box = [1000.0]
                mq = MediaQueueManager(
                    ttl_s=60.0,
                    clock=lambda: now_box[0],
                    hydration_fn=store.hydrate_device_queue,
                    persist_fn=store.save_playback_state,
                )
                mq.set_queue("dev-ttl", _tracks(2), play_state="playing")
                self.assertEqual(store.get_playback_state("dev-ttl")["play_state"], "playing")

                # Advance clock past TTL and trigger eviction via stats()/snapshot()
                now_box[0] = 1070.0
                self.assertEqual(mq.stats()["active_queues"], 0)
                db_row = store.get_playback_state("dev-ttl")
                self.assertEqual(db_row["play_state"], "stopped")
                self.assertEqual(db_row["media_state"], "stopped")

                # Re-hydrating a fresh MediaQueueManager must NOT resurrect 'playing'
                mq_reborn = MediaQueueManager(
                    ttl_s=60.0,
                    hydration_fn=store.hydrate_device_queue,
                    persist_fn=store.save_playback_state,
                )
                snap_reborn = mq_reborn.snapshot("dev-ttl", hydrate=True)
                self.assertEqual(snap_reborn["play_state"], "stopped")

                # clear_device persists idle/empty state so hydration yields None/stopped
                res_clr = mq_reborn.clear_device("dev-ttl")
                self.assertTrue(res_clr["cleared"])
                self.assertIsNone(store.hydrate_device_queue("dev-ttl"))
                self.assertEqual(store.get_playback_state("dev-ttl")["media_state"], "idle")
            finally:
                db.close()
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_event_bus_backpressure_keepalive_replay_and_unsubscribe(self) -> None:
        bus = PlaybackEventBus(max_queue_size=32, keepalive_s=0.03)
        dev = "dev-sse"
        stop_ev = threading.Event()
        gen = bus.subscribe(dev, initial_snapshot={"devid": dev, "state_seq": 0, "media_state": "idle"})
        first = next(gen)
        self.assertIn(b"event: snapshot\nid: 0\n", first)
        self.assertEqual(bus.subscriber_count(dev), 1)

        # Keepalive emitted when idle
        ka = next(gen)
        self.assertEqual(ka, KEEPALIVE_FRAME)

        # Push 45 updates without consuming -> queue caps cleanly at 32 & coalesces to latest (seq=45)
        t0 = time.monotonic()
        for seq in range(1, 46):
            bus.publish(dev, {"devid": dev, "state_seq": seq, "media_state": "playing"})
        self.assertLess(time.monotonic() - t0, 0.5)

        received_seqs: list[int] = []
        for _ in range(32):
            frame = next(gen).decode("utf-8")
            data_line = next(line for line in frame.splitlines() if line.startswith("data: "))
            received_seqs.append(json.loads(data_line[6:])["state_seq"])
        self.assertEqual(received_seqs[-1], 45)
        self.assertEqual(len(received_seqs), 32)
        gen.close()
        self.assertEqual(bus.subscriber_count(dev), 0)

        # Last-Event-ID replay for covered gap vs resync for large/stale gap
        gen_replay = bus.subscribe(dev, last_event_id="42")
        replayed = [json.loads(next(gen_replay).decode("utf-8").split("data: ", 1)[1])["state_seq"] for _ in range(3)]
        self.assertEqual(replayed, [43, 44, 45])
        gen_replay.close()

        gen_stale = bus.subscribe(dev, last_event_id="999", stop_event=stop_ev)
        resynced = json.loads(next(gen_stale).decode("utf-8").split("data: ", 1)[1])["state_seq"]
        self.assertEqual(resynced, 45)
        gen_stale.close()
        self.assertEqual(bus.subscriber_count(), 0)
        bus.close()


if __name__ == "__main__":
    unittest.main()
