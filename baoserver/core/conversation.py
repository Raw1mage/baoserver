"""D-2 Conversation deadline, late-reply capture, replay, and bounded history manager.

Implements design §4.3, §5.4, and §9:
- Computes `agent_deadline_ms = max(500, final_time_out_ms - send_margin_ms - elapsed_ms)`.
- Executes a callable or Future within `agent_deadline_ms`:
  - On timely completion: appends to per-device rolling multi-turn history and returns the real answer.
  - On deadline expiry: immediately returns filler `"這題我想一下，過幾秒你可以問我剛剛呢"`, keeps capturing the background result
    for up to `late_capture_timeout_s` (default 30 s), and stores the late reply for `late_ttl_s = 600` (10 min).
- Handles replay triggers (`"剛剛呢"`, `"剛剛說什麼"`, `"剛才呢"`, `"重說一次"`): consumes and returns
  the stored non-expired late answer, or returns a polite notice if pending/expired/absent.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field
import re
import threading
import time
from typing import Any, Callable
import uuid

DEFAULT_FINAL_TIME_OUT_MS = 12000
DEFAULT_SEND_MARGIN_MS = 1200
MIN_AGENT_DEADLINE_MS = 500
DEFAULT_LATE_CAPTURE_TIMEOUT_S = 30.0
DEFAULT_LATE_TTL_S = 600.0
DEFAULT_MAX_HISTORY_TURNS = 6
DEFAULT_SESSION_IDLE_S = 600.0

DEFAULT_FILLER_TEXT = "這題我想一下，過幾秒你可以問我剛剛呢"
DEFAULT_PENDING_NOTICE_TEXT = "還在處理中，請等一下再問我剛剛呢。"
DEFAULT_EXPIRED_NOTICE_TEXT = "剛才的回覆已經超過保留時間，請再問一次。"
DEFAULT_EMPTY_NOTICE_TEXT = "目前沒有還沒說完的回覆。"

REPLAY_TRIGGERS: tuple[str, ...] = (
    "剛剛呢",
    "剛剛說什麼",
    "剛才呢",
    "重說一次",
)

_PUNCT_RX = re.compile(r"[\s，,。\.？\?！!、；;：「」『』\"']+")


def compute_agent_deadline_ms(
    final_time_out_ms: int = DEFAULT_FINAL_TIME_OUT_MS,
    send_margin_ms: int = DEFAULT_SEND_MARGIN_MS,
    *,
    elapsed_ms: int = 0,
) -> int:
    """Compute per-turn agent deadline bounded below by 500 ms (design §4.3)."""
    remaining = int(final_time_out_ms) - int(send_margin_ms) - max(0, int(elapsed_ms))
    return max(MIN_AGENT_DEADLINE_MS, remaining)


def normalize_utterance_text(text: str) -> str:
    return _PUNCT_RX.sub("", (text or "").strip())


def is_replay_trigger(
    transcript: str,
    triggers: tuple[str, ...] = REPLAY_TRIGGERS,
) -> bool:
    norm = normalize_utterance_text(transcript)
    if not norm:
        return False
    for trig in triggers:
        norm_trig = normalize_utterance_text(trig)
        if not norm_trig:
            continue
        if norm == norm_trig or norm_trig in norm:
            return True
    return False


def _extract_speak_text(answer: Any) -> str:
    if answer is None:
        return ""
    if isinstance(answer, str):
        return answer
    if isinstance(answer, dict):
        spoken = str(answer.get("speak_text") or answer.get("text") or "").strip()
        if spoken:
            return spoken
        summary = str(answer.get("history_summary") or "").strip()
        if summary:
            return summary
        media_title = str(answer.get("media_title") or "").strip()
        if media_title:
            return f"[已播放：{media_title}]"
        if answer.get("audio_url"):
            return "[已播放音訊]"
        if answer.get("commands"):
            return "[已執行]"
        return ""
    if hasattr(answer, "speak_text"):
        spoken = str(getattr(answer, "speak_text") or "").strip()
        if spoken:
            return spoken
        summary = str(getattr(answer, "history_summary", "") or "").strip()
        if summary:
            return summary
        media_title = str(getattr(answer, "media_title", "") or "").strip()
        if media_title:
            return f"[已播放：{media_title}]"
        if getattr(answer, "audio_url", None):
            return "[已播放音訊]"
        if getattr(answer, "commands", None):
            return "[已執行]"
        return ""
    return str(answer)


@dataclass
class ConversationTurn:
    """One turn message entry stored in per-device rolling context history."""

    turn_id: str
    role: str  # "user" | "agent"
    text: str
    created_at: float
    meta: dict[str, Any] = field(default_factory=dict)

    def to_context_item(self) -> dict[str, str]:
        return {"role": self.role, "text": self.text}


@dataclass
class PendingLateReply:
    """Tracks a timed-out turn whose background work may still finish within capture timeout."""

    turn_id: str
    device_id: str
    session_id: str
    user_text: str
    status: str  # "pending" | "ready" | "failed" | "consumed" | "expired"
    created_at: float
    capture_deadline_at: float
    ready_at: float | None = None
    expires_at: float | None = None
    answer: Any = None
    error: str | None = None


@dataclass
class TurnOutcome:
    """Result returned synchronously to the caller within `agent_deadline_ms`."""

    turn_id: str
    status: str  # "answered" | "deadline_filler" | "replay" | "replay_pending" | "replay_expired" | "replay_empty"
    answer: Any
    timed_out: bool = False
    replayed: bool = False
    deadline_ms: int = 0
    elapsed_ms: float = 0.0


class ConversationManager:
    """Thread-safe D-2 deadline, late-reply store/replay, and multi-turn history manager."""

    def __init__(
        self,
        *,
        final_time_out_ms: int = DEFAULT_FINAL_TIME_OUT_MS,
        send_margin_ms: int = DEFAULT_SEND_MARGIN_MS,
        late_capture_timeout_s: float = DEFAULT_LATE_CAPTURE_TIMEOUT_S,
        late_ttl_s: float = DEFAULT_LATE_TTL_S,
        max_history_turns: int = DEFAULT_MAX_HISTORY_TURNS,
        session_idle_s: float = DEFAULT_SESSION_IDLE_S,
        filler_text: str = DEFAULT_FILLER_TEXT,
        pending_notice_text: str = DEFAULT_PENDING_NOTICE_TEXT,
        expired_notice_text: str = DEFAULT_EXPIRED_NOTICE_TEXT,
        empty_notice_text: str = DEFAULT_EMPTY_NOTICE_TEXT,
        replay_triggers: tuple[str, ...] = REPLAY_TRIGGERS,
        clock: Callable[[], float] | None = None,
    ):
        self.final_time_out_ms = int(final_time_out_ms)
        self.send_margin_ms = int(send_margin_ms)
        self.late_capture_timeout_s = max(0.1, float(late_capture_timeout_s))
        self.late_ttl_s = max(0.0, float(late_ttl_s))
        self.max_history_turns = max(0, int(max_history_turns))
        self.session_idle_s = max(0.0, float(session_idle_s))
        self.filler_text = filler_text
        self.pending_notice_text = pending_notice_text
        self.expired_notice_text = expired_notice_text
        self.empty_notice_text = empty_notice_text
        self.replay_triggers = tuple(replay_triggers)
        self._clock = clock or time.monotonic

        self._lock = threading.RLock()
        self._histories: dict[str, deque[ConversationTurn]] = {}
        self._history_last_at: dict[str, float] = {}

        # Late replies ordered most-recent last; keyed by (device_id, session_id)
        self._late_by_key: dict[tuple[str, str], PendingLateReply] = {}
        self._late_by_turn: dict[str, PendingLateReply] = {}
        self._bg_threads: dict[str, threading.Thread] = {}
        self._bg_done_events: dict[str, threading.Event] = {}

    def compute_deadline_ms(self, *, elapsed_ms: int = 0) -> int:
        return compute_agent_deadline_ms(
            self.final_time_out_ms,
            self.send_margin_ms,
            elapsed_ms=elapsed_ms,
        )

    def _evict_expired_locked(self, now: float) -> None:
        # Evict idle multi-turn histories
        if self.session_idle_s > 0:
            stale_devs = [
                dev
                for dev, last_at in self._history_last_at.items()
                if (now - last_at) >= self.session_idle_s
            ]
            for dev in stale_devs:
                self._histories.pop(dev, None)
                self._history_last_at.pop(dev, None)

        # Mark expired ready late replies; purge very old consumed/expired/failed entries
        purge_keys: list[tuple[str, str]] = []
        for key, entry in self._late_by_key.items():
            if entry.status == "ready" and entry.expires_at is not None and now >= entry.expires_at:
                entry.status = "expired"
                entry.answer = None
            elif entry.status == "pending" and now >= entry.capture_deadline_at:
                entry.status = "expired"
                entry.expires_at = now
            elif entry.status == "expired" and entry.expires_at is not None and (now - entry.expires_at) >= max(
                self.late_ttl_s, 60.0
            ):
                purge_keys.append(key)
            elif entry.status in ("consumed", "failed") and (now - entry.created_at) >= max(self.late_ttl_s, 60.0):
                purge_keys.append(key)

        for key in purge_keys:
            ent = self._late_by_key.pop(key, None)
            if ent is not None:
                self._late_by_turn.pop(ent.turn_id, None)

    def evict_expired(self) -> None:
        with self._lock:
            self._evict_expired_locked(self._clock())

    def append_turn(
        self,
        device_id: str,
        role: str,
        text: str,
        *,
        turn_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        if self.max_history_turns <= 0:
            return
        clean = (text or "").strip()
        if not clean:
            return
        now = self._clock()
        with self._lock:
            self._evict_expired_locked(now)
            dq = self._histories.get(device_id)
            if dq is None:
                dq = deque(maxlen=self.max_history_turns * 2)
                self._histories[device_id] = dq
            dq.append(
                ConversationTurn(
                    turn_id=turn_id or str(uuid.uuid4()),
                    role=role,
                    text=clean,
                    created_at=now,
                    meta=dict(meta or {}),
                )
            )
            self._history_last_at[device_id] = now

    def _record_exchange_locked(
        self,
        device_id: str,
        turn_id: str,
        user_text: str,
        answer_text: str,
        now: float,
    ) -> None:
        if self.max_history_turns <= 0:
            return
        dq = self._histories.get(device_id)
        if dq is None:
            dq = deque(maxlen=self.max_history_turns * 2)
            self._histories[device_id] = dq
        if (user_text or "").strip():
            dq.append(
                ConversationTurn(
                    turn_id=turn_id,
                    role="user",
                    text=user_text.strip(),
                    created_at=now,
                )
            )
        if (answer_text or "").strip():
            dq.append(
                ConversationTurn(
                    turn_id=turn_id,
                    role="agent",
                    text=answer_text.strip(),
                    created_at=now,
                )
            )
        self._history_last_at[device_id] = now

    def get_history(self, device_id: str) -> list[ConversationTurn]:
        now = self._clock()
        with self._lock:
            self._evict_expired_locked(now)
            dq = self._histories.get(device_id)
            return list(dq) if dq else []

    def get_context_history(self, device_id: str) -> list[dict[str, str]]:
        return [t.to_context_item() for t in self.get_history(device_id)]

    def clear_history(self, device_id: str) -> None:
        with self._lock:
            self._histories.pop(device_id, None)
            self._history_last_at.pop(device_id, None)

    def _find_late_entry_locked(
        self,
        device_id: str,
        session_id: str | None = None,
    ) -> tuple[tuple[str, str], PendingLateReply] | None:
        if session_id:
            exact_key = (device_id, session_id)
            if exact_key in self._late_by_key:
                return exact_key, self._late_by_key[exact_key]
        # Next wake on a speaker carries a new session_id; look up the latest entry for device_id
        best: tuple[tuple[str, str], PendingLateReply] | None = None
        for key, entry in self._late_by_key.items():
            if key[0] != device_id:
                continue
            if entry.status == "consumed":
                continue
            if best is None or entry.created_at >= best[1].created_at:
                best = (key, entry)
        return best

    def get_pending_late_reply(
        self,
        device_id: str,
        session_id: str | None = None,
    ) -> PendingLateReply | None:
        now = self._clock()
        with self._lock:
            self._evict_expired_locked(now)
            found = self._find_late_entry_locked(device_id, session_id)
            return found[1] if found else None

    def consume_late_reply(
        self,
        device_id: str,
        session_id: str | None = None,
        *,
        turn_id: str = "",
        user_text: str = "",
    ) -> TurnOutcome:
        now = self._clock()
        tid = turn_id or str(uuid.uuid4())
        with self._lock:
            self._evict_expired_locked(now)
            found = self._find_late_entry_locked(device_id, session_id)
            if found is None:
                return TurnOutcome(
                    turn_id=tid,
                    status="replay_empty",
                    answer=self.empty_notice_text,
                    replayed=False,
                )
            key, entry = found
            if entry.status == "pending":
                return TurnOutcome(
                    turn_id=tid,
                    status="replay_pending",
                    answer=self.pending_notice_text,
                    replayed=False,
                )
            if entry.status == "expired":
                self._late_by_key.pop(key, None)
                self._late_by_turn.pop(entry.turn_id, None)
                return TurnOutcome(
                    turn_id=tid,
                    status="replay_expired",
                    answer=self.expired_notice_text,
                    replayed=False,
                )
            if entry.status == "ready":
                ans = entry.answer
                entry.status = "consumed"
                self._late_by_key.pop(key, None)
                self._late_by_turn.pop(entry.turn_id, None)
                self._record_exchange_locked(
                    device_id,
                    entry.turn_id,
                    entry.user_text or user_text,
                    _extract_speak_text(ans),
                    now,
                )
                return TurnOutcome(
                    turn_id=tid,
                    status="replay",
                    answer=ans,
                    replayed=True,
                )
            # failed or consumed
            self._late_by_key.pop(key, None)
            self._late_by_turn.pop(entry.turn_id, None)
            return TurnOutcome(
                turn_id=tid,
                status="replay_empty",
                answer=self.empty_notice_text,
                replayed=False,
            )

    def wait_late_capture(self, turn_id: str, timeout_s: float = 5.0) -> PendingLateReply | None:
        """Wait for a timed-out turn's background capture watcher to finish (test/ops helper)."""
        with self._lock:
            ev = self._bg_done_events.get(turn_id)
        if ev is not None:
            ev.wait(timeout=timeout_s)
        with self._lock:
            self._evict_expired_locked(self._clock())
            return self._late_by_turn.get(turn_id)

    def execute_turn(
        self,
        *,
        device_id: str,
        user_text: str,
        handler: Callable[[], Any] | Future[Any],
        session_id: str = "",
        turn_id: str | None = None,
        elapsed_ms: int = 0,
        deadline_ms: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> TurnOutcome:
        """Run a conversation turn bounded by D-2 deadline, handling replay triggers."""
        tid = turn_id or str(uuid.uuid4())
        sess = session_id or device_id
        t_start = self._clock()

        with self._lock:
            self._evict_expired_locked(t_start)

        if is_replay_trigger(user_text, self.replay_triggers):
            return self.consume_late_reply(
                device_id,
                session_id or None,
                turn_id=tid,
                user_text=user_text,
            )

        eff_deadline_ms = (
            max(MIN_AGENT_DEADLINE_MS, int(deadline_ms))
            if deadline_ms is not None
            else self.compute_deadline_ms(elapsed_ms=elapsed_ms)
        )
        deadline_s = eff_deadline_ms / 1000.0

        ready_event = threading.Event()
        watcher_done = threading.Event()
        box: dict[str, Any] = {}
        box_lock = threading.Lock()

        if isinstance(handler, Future):
            fut = handler

            def _on_fut_done(f: Future[Any]) -> None:
                with box_lock:
                    try:
                        box["result"] = f.result()
                    except BaseException as exc:  # noqa: BLE001
                        box["error"] = exc
                ready_event.set()

            fut.add_done_callback(_on_fut_done)
        else:
            def _run_callable() -> None:
                try:
                    res = handler()
                    with box_lock:
                        box["result"] = res
                except BaseException as exc:  # noqa: BLE001
                    with box_lock:
                        box["error"] = exc
                finally:
                    ready_event.set()

            worker = threading.Thread(target=_run_callable, name=f"baobao-turn-{tid[:8]}", daemon=True)
            worker.start()

        finished = ready_event.wait(timeout=deadline_s)
        dt_ms = (self._clock() - t_start) * 1000.0

        if finished:
            with box_lock:
                err = box.get("error")
                res = box.get("result")
            if err is not None:
                raise err
            now = self._clock()
            with self._lock:
                self._record_exchange_locked(
                    device_id,
                    tid,
                    user_text,
                    _extract_speak_text(res),
                    now,
                )
            return TurnOutcome(
                turn_id=tid,
                status="answered",
                answer=res,
                timed_out=False,
                replayed=False,
                deadline_ms=eff_deadline_ms,
                elapsed_ms=dt_ms,
            )

        # Deadline missed: signal cancellation, store pending entry, return filler immediately, capture late reply in background
        if cancel_event is not None:
            cancel_event.set()
        now = self._clock()
        entry = PendingLateReply(
            turn_id=tid,
            device_id=device_id,
            session_id=sess,
            user_text=user_text,
            status="pending",
            created_at=now,
            capture_deadline_at=now + self.late_capture_timeout_s,
        )
        key = (device_id, sess)
        with self._lock:
            self._late_by_key[key] = entry
            self._late_by_turn[tid] = entry
            self._bg_done_events[tid] = watcher_done

        def _watch_late() -> None:
            try:
                got = ready_event.wait(timeout=self.late_capture_timeout_s)
                done_now = self._clock()
                with self._lock:
                    if not got:
                        if entry.status == "pending":
                            entry.status = "expired"
                            entry.expires_at = done_now
                        return
                    with box_lock:
                        err = box.get("error")
                        res = box.get("result")
                    if err is not None:
                        entry.status = "failed"
                        entry.error = f"{type(err).__name__}: {err}"
                        return
                    if entry.status == "pending":
                        entry.status = "ready"
                        entry.answer = res
                        entry.ready_at = done_now
                        entry.expires_at = done_now + self.late_ttl_s
            finally:
                watcher_done.set()

        watcher = threading.Thread(target=_watch_late, name=f"baobao-late-{tid[:8]}", daemon=True)
        with self._lock:
            self._bg_threads[tid] = watcher
        watcher.start()

        return TurnOutcome(
            turn_id=tid,
            status="deadline_filler",
            answer=self.filler_text,
            timed_out=True,
            replayed=False,
            deadline_ms=eff_deadline_ms,
            elapsed_ms=dt_ms,
        )


__all__ = [
    "ConversationManager",
    "ConversationTurn",
    "DEFAULT_EMPTY_NOTICE_TEXT",
    "DEFAULT_EXPIRED_NOTICE_TEXT",
    "DEFAULT_FILLER_TEXT",
    "DEFAULT_FINAL_TIME_OUT_MS",
    "DEFAULT_LATE_CAPTURE_TIMEOUT_S",
    "DEFAULT_LATE_TTL_S",
    "DEFAULT_MAX_HISTORY_TURNS",
    "DEFAULT_PENDING_NOTICE_TEXT",
    "DEFAULT_SEND_MARGIN_MS",
    "DEFAULT_SESSION_IDLE_S",
    "MIN_AGENT_DEADLINE_MS",
    "PendingLateReply",
    "REPLAY_TRIGGERS",
    "TurnOutcome",
    "compute_agent_deadline_ms",
    "is_replay_trigger",
]
