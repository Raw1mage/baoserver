"""Offline unit tests for baoserver.core.conversation (D-2 deadline & replay)."""
from __future__ import annotations

from concurrent.futures import Future
import threading
import time
import unittest

from baoserver.core.conversation import (
    ConversationManager,
    DEFAULT_FILLER_TEXT,
    compute_agent_deadline_ms,
    is_replay_trigger,
)


class ConversationManagerTest(unittest.TestCase):
    def test_deadline_computation_and_floor(self):
        self.assertEqual(compute_agent_deadline_ms(12000, 1200), 10800)
        self.assertEqual(compute_agent_deadline_ms(6000, 1200), 4800)
        self.assertEqual(compute_agent_deadline_ms(12000, 1200, elapsed_ms=1500), 9300)
        self.assertEqual(compute_agent_deadline_ms(1000, 1200), 500)
        self.assertEqual(compute_agent_deadline_ms(6000, 1200, elapsed_ms=5000), 500)

    def test_replay_trigger_matching(self):
        for phrase in ("剛剛呢", "剛剛呢？", "剛剛說什麼", "剛才呢！", "請重說一次"):
            self.assertTrue(is_replay_trigger(phrase), msg=phrase)
        for normal in ("明天台北天氣", "音量調到五", ""):
            self.assertFalse(is_replay_trigger(normal), msg=normal)

    def test_timely_completion_records_bounded_history_and_idle_expiry(self):
        now = [1000.0]
        mgr = ConversationManager(
            final_time_out_ms=12000,
            send_margin_ms=1200,
            max_history_turns=3,
            session_idle_s=600.0,
            clock=lambda: now[0],
        )

        for i in range(5):
            now[0] += 10.0
            out = mgr.execute_turn(
                device_id="bao-01",
                session_id=f"s-{i}",
                user_text=f"問題{i}",
                handler=lambda idx=i: {"speak_text": f"回答{idx}", "commands": [], "session": "continue"},
            )
            self.assertEqual(out.status, "answered")
            self.assertFalse(out.timed_out)
            self.assertEqual(out.answer["speak_text"], f"回答{i}")

        # Bounded to max_history_turns=3 exchanges (6 ConversationTurn entries)
        hist = mgr.get_context_history("bao-01")
        self.assertEqual(len(hist), 6)
        self.assertEqual(hist[0], {"role": "user", "text": "問題2"})
        self.assertEqual(hist[-1], {"role": "agent", "text": "回答4"})

        # Idle expiry after session_idle_s
        now[0] += 601.0
        self.assertEqual(mgr.get_context_history("bao-01"), [])

    def test_deadline_timeout_returns_filler_captures_late_and_replays_once(self):
        now = [2000.0]
        gate = threading.Event()
        mgr = ConversationManager(
            final_time_out_ms=1000,
            send_margin_ms=1000,  # clamped to min 500 ms -> 0.5 s deadline
            late_capture_timeout_s=5.0,
            late_ttl_s=600.0,
            clock=lambda: now[0],
        )

        def slow_agent():
            gate.wait(timeout=2.0)
            return {"speak_text": "台北明天晴時多雲，氣溫十八到二十五度。", "commands": [], "session": "continue"}

        out1 = mgr.execute_turn(
            device_id="bao-01",
            session_id="sid-1",
            turn_id="turn-slow-1",
            user_text="明天台北天氣",
            handler=slow_agent,
            deadline_ms=100,  # test helper still enforces MIN_AGENT_DEADLINE_MS=500 -> 0.5s
        )
        self.assertEqual(out1.status, "deadline_filler")
        self.assertTrue(out1.timed_out)
        self.assertEqual(out1.answer, DEFAULT_FILLER_TEXT)
        self.assertEqual(out1.deadline_ms, 500)

        # While still pending, replay trigger returns polite pending notice
        out_pending = mgr.execute_turn(
            device_id="bao-01",
            session_id="sid-2",
            user_text="剛剛呢",
            handler=lambda: "unused",
        )
        self.assertEqual(out_pending.status, "replay_pending")
        self.assertFalse(out_pending.replayed)

        # Release background agent and wait for capture
        gate.set()
        late = mgr.wait_late_capture("turn-slow-1", timeout_s=2.0)
        self.assertIsNotNone(late)
        self.assertEqual(late.status, "ready")

        # Next wake (new session_id) with replay trigger consumes stored late reply
        now[0] += 10.0
        out_replay = mgr.execute_turn(
            device_id="bao-01",
            session_id="sid-3",
            user_text="剛剛呢？",
            handler=lambda: "unused",
        )
        self.assertEqual(out_replay.status, "replay")
        self.assertTrue(out_replay.replayed)
        self.assertEqual(out_replay.answer["speak_text"], "台北明天晴時多雲，氣溫十八到二十五度。")

        # History updated with original user question and late answer
        hist = mgr.get_context_history("bao-01")
        self.assertEqual(hist[-2]["text"], "明天台北天氣")
        self.assertEqual(hist[-1]["text"], "台北明天晴時多雲，氣溫十八到二十五度。")

        # Consumed entry cannot be replayed twice
        out_empty = mgr.execute_turn(
            device_id="bao-01",
            session_id="sid-4",
            user_text="剛才呢",
            handler=lambda: "unused",
        )
        self.assertEqual(out_empty.status, "replay_empty")
        self.assertFalse(out_empty.replayed)

    def test_future_support_and_late_ttl_expiry(self):
        now = [5000.0]
        mgr = ConversationManager(
            late_capture_timeout_s=5.0,
            late_ttl_s=600.0,
            clock=lambda: now[0],
        )

        fut: Future[str] = Future()
        out = mgr.execute_turn(
            device_id="bao-02",
            session_id="sid-a",
            turn_id="turn-fut-1",
            user_text="幫我查資料",
            handler=fut,
            deadline_ms=500,
        )
        self.assertEqual(out.status, "deadline_filler")
        self.assertEqual(out.answer, DEFAULT_FILLER_TEXT)

        # Complete the Future after deadline
        fut.set_result("查詢結果是正常的")
        late = mgr.wait_late_capture("turn-fut-1", timeout_s=2.0)
        self.assertIsNotNone(late)
        self.assertEqual(late.status, "ready")

        # Advance past 600s TTL
        now[0] += 601.0
        out_exp = mgr.execute_turn(
            device_id="bao-02",
            session_id="sid-b",
            user_text="重說一次",
            handler=lambda: "unused",
        )
        self.assertEqual(out_exp.status, "replay_expired")
        self.assertFalse(out_exp.replayed)

    def test_concurrent_devices_isolation(self):
        mgr = ConversationManager()
        results = {}
        errors = []

        def worker(dev_id: str, idx: int):
            try:
                out = mgr.execute_turn(
                    device_id=dev_id,
                    user_text=f"hi {idx}",
                    handler=lambda: f"reply {dev_id} {idx}",
                )
                results[dev_id] = out.answer
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(f"dev-{i}", i)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 6)
        for i in range(6):
            self.assertEqual(results[f"dev-{i}"], f"reply dev-{i} {i}")
            self.assertEqual(len(mgr.get_history(f"dev-{i}")), 2)

    def test_silent_media_and_command_turns_record_synthetic_agent_history(self):
        from baoserver.core.turns import CommandAction, TurnReply

        mgr = ConversationManager(max_history_turns=6, session_idle_s=600.0)
        out1 = mgr.execute_turn(
            device_id="bao-01",
            session_id="s-1",
            user_text="播放我是一隻牛",
            handler=lambda: TurnReply(
                speak_text="",
                commands=[],
                session="end_session",
                audio_url="http://127.0.0.1/yt/t1.m4a",
                domain="music",
                intent="play_audio",
                history_summary="[已播放：黃明志 我是一隻牛]",
            ),
        )
        self.assertEqual(out1.status, "answered")
        out2 = mgr.execute_turn(
            device_id="bao-01",
            session_id="s-2",
            user_text="靜音",
            handler=lambda: TurnReply(
                speak_text="",
                commands=[CommandAction("mute")],
                session="end_session",
            ),
        )
        self.assertEqual(out2.status, "answered")
        out3 = mgr.execute_turn(
            device_id="bao-01",
            session_id="s-3",
            user_text="播放成語任務",
            handler=lambda: TurnReply(
                speak_text="",
                commands=[],
                session="end_session",
                audio_url="http://127.0.0.1/yt/t2.m4a",
                domain="music",
                intent="play_audio",
            ),
        )
        self.assertEqual(out3.status, "answered")

        hist = mgr.get_context_history("bao-01")
        self.assertEqual(
            hist,
            [
                {"role": "user", "text": "播放我是一隻牛"},
                {"role": "agent", "text": "[已播放：黃明志 我是一隻牛]"},
                {"role": "user", "text": "靜音"},
                {"role": "agent", "text": "[已執行]"},
                {"role": "user", "text": "播放成語任務"},
                {"role": "agent", "text": "[已播放音訊]"},
            ],
        )


if __name__ == "__main__":
    unittest.main()
