"""Per-device single-writer SSOT playback actor with atomic SQLite persistence and dual-channel FSM."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from baoserver.core.media_models import (
    VALID_INTERRUPT_STATES, VALID_MEDIA_STATES, VALID_PLAY_MODES, MediaTrack, project_legacy_play_state,
)
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.playback_event_bus import PlaybackEventBus

_INTERRUPT_RESUME_POLICY: dict[str, bool] = {
    "wakeup": True, "alarm_local": True, "alarm_nag": False, "tts_broadcast": True, "mcp_voice": False,
}


@dataclass(frozen=True)
class PlaybackEffect:
    """Side-effect descriptor emitted after releasing the device RLock."""
    devid: str
    epoch_id: int
    state_seq: int
    command: str
    intent_id: str | None = None
    source: str | None = None
    track: MediaTrack | None = None
    token: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class PlaybackResult:
    """Outcome returned by queue/track transition methods on `DevicePlaybackActor`."""
    committed: bool
    snapshot: dict[str, Any]
    track: MediaTrack | None = None
    token: str = ""
    has_next: bool = False
    reason: str = ""

@dataclass
class _DeviceSlot:
    lock: threading.RLock = field(default_factory=threading.RLock)
    state_seq: int = 0
    epoch_id: int = 0
    media_state: str = "idle"
    interrupt_state: str = "none"
    interrupted_by: str | None = None
    resume_eligible: bool = False
    error_code: str | None = None
    last_intent_id: str | None = None
    last_source: str | None = None
    last_speaker_report_at: float | None = None
    wakeup_until: float = 0.0
    tts_until: float = 0.0
    preload_until: float = 0.0
    nag_phase: str = "idle"
    nag_listen_until: float = 0.0
    preferred_play_mode: str | None = None
    hydrated: bool = False
    debounce_timer: threading.Timer | None = None

class DevicePlaybackActor:
    """Single-writer per-device SSOT playback state machine coordinating RAM, SQLite, SSE, and side effects."""

    def __init__(
        self, *, media_queue: MediaQueueManager | None = None, event_bus: PlaybackEventBus | None = None,
        persist_fn: Callable[[str, dict[str, Any]], Any] | None = None, hydration_fn: Callable[[str], Mapping[str, Any] | None] | None = None,
        dispatch_fn: Callable[[PlaybackEffect], Any] | None = None, clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], float] | None = None, debounce_s: float = 2.5, wakeup_suppress_s: float = 3.0, tts_suppress_s: float = 5.0,
    ) -> None:
        self.media_queue, self.event_bus = media_queue or MediaQueueManager(), event_bus or PlaybackEventBus()
        self._persist_fn, self._hydration_fn, self._dispatch_fn = persist_fn, hydration_fn, dispatch_fn
        self._clock, self._wall_clock = clock or time.monotonic, wall_clock or time.time
        self._debounce_s, self._wakeup_suppress_s, self._tts_suppress_s = max(0.0, float(debounce_s)), max(0.0, float(wakeup_suppress_s)), max(0.0, float(tts_suppress_s))
        self._slots_guard, self._slots = threading.Lock(), {}

    def _slot(self, devid: str) -> tuple[str, _DeviceSlot]:
        dev = (devid or "").strip()
        if not dev: raise ValueError("device_id must not be empty")
        with self._slots_guard: return dev, self._slots.setdefault(dev, _DeviceSlot())
    def current_epoch_id(self, devid: str) -> int:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            return slot.epoch_id
    def is_epoch_current(self, devid: str, epoch_id: int) -> bool: return self.current_epoch_id(devid) == int(epoch_id)
    def _cancel_debounce_locked(self, slot: _DeviceSlot) -> None:
        tmr, slot.debounce_timer = slot.debounce_timer, None
        if tmr is not None: tmr.cancel()
    def _clear_interrupt_locked(self, slot: _DeviceSlot) -> None:
        slot.interrupt_state, slot.interrupted_by, slot.resume_eligible, slot.nag_phase, slot.nag_listen_until = "none", None, False, "idle", 0.0
    def _is_suppressed_locked(self, slot: _DeviceSlot, now: float) -> bool:
        return slot.interrupt_state != "none" or now < slot.wakeup_until or now < slot.tts_until or now < slot.preload_until
    def _set_queue_state_locked(self, dev: str, play_state: str) -> None:
        if self.media_queue.has_active_queue(dev):
            with self.media_queue.suppress_persistence(): self.media_queue.set_play_state(dev, play_state)

    def _hydrate_locked(self, dev: str, slot: _DeviceSlot) -> None:
        if slot.hydrated:
            return
        slot.hydrated = True
        raw: Mapping[str, Any] | None = None
        if self._hydration_fn is not None:
            try:
                raw = self._hydration_fn(dev)
            except Exception:
                raw = None
        if not isinstance(raw, Mapping):
            mq_snap = self.media_queue.snapshot(dev, hydrate=True)
            if mq_snap.get("track_count"):
                ms = str(mq_snap.get("play_state") or "stopped").strip().lower()
                slot.media_state = ms if ms in VALID_MEDIA_STATES else "stopped"
            return
        slot.state_seq, slot.epoch_id = max(0, int(raw.get("state_seq") or 0)), max(0, int(raw.get("epoch_id") or 0))
        ms = str(raw.get("media_state") or raw.get("play_state") or "idle").strip().lower()
        slot.media_state = ms if ms in VALID_MEDIA_STATES else "idle"
        intr = str(raw.get("interrupt_state") or "none").strip().lower()
        slot.interrupt_state = intr if intr in VALID_INTERRUPT_STATES else "none"
        slot.interrupted_by, slot.resume_eligible = raw.get("interrupted_by"), bool(raw.get("resume_eligible"))
        slot.error_code, slot.last_intent_id = raw.get("error_code"), raw.get("last_intent_id")
        slot.last_source, slot.last_speaker_report_at = raw.get("last_source"), raw.get("last_speaker_report_at")
        raw_pm = str(raw.get("play_mode") or "").strip().lower()
        if raw_pm in VALID_PLAY_MODES:
            slot.preferred_play_mode = raw_pm
        tracks_raw = raw.get("tracks") or ()
        if tracks_raw and not self.media_queue.has_active_queue(dev):
            tracks = [t for t in (x if isinstance(x, MediaTrack) else MediaTrack.from_dict(dict(x)) for x in tracks_raw) if t.video_id]
            if tracks:
                pm = str(raw.get("play_mode") or "sequential").strip().lower()
                with self.media_queue.suppress_persistence():
                    self.media_queue.set_queue(
                        dev, tracks, playlist_id=str(raw.get("playlist_id") or ""), playlist_title=str(raw.get("playlist_title") or ""),
                        play_mode=(pm if pm in VALID_PLAY_MODES else "sequential"), current_index=int(raw.get("current_index") or 0),
                        play_state=project_legacy_play_state(slot.media_state), shuffle_order=raw.get("shuffle_order") or None,
                    )
        elif not tracks_raw and slot.media_state == "playing":
            slot.media_state = "idle"

    def _snapshot_locked(self, dev: str, slot: _DeviceSlot) -> dict[str, Any]:
        snap = self.media_queue.snapshot(dev, hydrate=False)
        has_q = self.media_queue.has_active_queue(dev)
        if not has_q and slot.preferred_play_mode in VALID_PLAY_MODES:
            snap["play_mode"] = slot.preferred_play_mode
        if slot.media_state in ("playing", "interrupted") and not has_q:
            slot.media_state = "stopped"
            self._clear_interrupt_locked(slot)
        snap.update(
            state_seq=slot.state_seq, epoch_id=slot.epoch_id, media_state=slot.media_state,
            play_state=project_legacy_play_state(slot.media_state), interrupt_state=slot.interrupt_state,
            interrupted_by=slot.interrupted_by, resume_eligible=bool(slot.resume_eligible), nag_phase=slot.nag_phase,
            error_code=slot.error_code, last_intent_id=slot.last_intent_id, last_source=slot.last_source, last_speaker_report_at=slot.last_speaker_report_at,
        )
        return snap

    def _commit_locked(
        self, dev: str, slot: _DeviceSlot, *, bump_seq: bool = True, bump_epoch: bool = False,
        intent_id: str | None = None, source: str | None = None, persist: bool = True, publish: bool = True,
    ) -> dict[str, Any]:
        if bump_seq:
            slot.state_seq += 1
        if bump_epoch:
            slot.epoch_id += 1
        if intent_id is not None:
            slot.last_intent_id = intent_id
        if source is not None:
            slot.last_source = source
        snap = self._snapshot_locked(dev, slot)
        self.media_queue.bind_device_epoch(dev, slot.epoch_id)
        if persist and self._persist_fn is not None:
            self._persist_fn(dev, snap)
        if publish:
            self.event_bus.publish(dev, snap)
        return snap

    def _finish_playing_locked(self, dev: str, slot: _DeviceSlot, tr: MediaTrack | None, tok: str, *, command: str, bump_epoch: bool, intent_id: str | None, source: str | None) -> tuple[dict[str, Any], PlaybackEffect]:
        slot.media_state, slot.error_code = "playing", None
        self._clear_interrupt_locked(slot)
        snap = self._commit_locked(dev, slot, bump_seq=True, bump_epoch=bump_epoch, intent_id=intent_id, source=source)
        return snap, PlaybackEffect(dev, slot.epoch_id, slot.state_seq, command, intent_id=intent_id, source=source, track=tr, token=tok)

    def _dispatch_effect(self, effect: PlaybackEffect | None) -> None:
        if effect is None or self._dispatch_fn is None: return
        if effect.command in ("play_url", "play_track", "resume") and not self.is_epoch_current(effect.devid, effect.epoch_id): return
        try: self._dispatch_fn(effect)
        except Exception: pass

    def _terminal_locked(self, dev: str, slot: _DeviceSlot, next_state: str, *, error_code: str | None = None, clear_queue: bool = False, intent_id: str | None = None, source: str | None = None) -> dict[str, Any]:
        self._cancel_debounce_locked(slot)
        if clear_queue:
            with self.media_queue.suppress_persistence(): self.media_queue.clear_device(dev)
            slot.media_state = "idle"
        else:
            self._set_queue_state_locked(dev, "stopped")
            slot.media_state = next_state
        slot.error_code = error_code
        self._clear_interrupt_locked(slot)
        return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=True, intent_id=intent_id, source=source)

    def get_snapshot(self, devid: str, *, hydrate: bool = True) -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            if hydrate: self._hydrate_locked(dev, slot)
            return self._snapshot_locked(dev, slot)

    def set_queue(
        self, devid: str, tracks: MediaTrack | Sequence[MediaTrack], *, playlist_id: str = "", playlist_title: str = "",
        play_mode: str | None = None, current_index: int = 0, play_state: str = "playing", shuffle_order: Sequence[int] | None = None,
        intent_id: str | None = None, source: str | None = "portal", cancel_ev: threading.Event | None = None, deadline_monotonic: float | None = None,
    ) -> PlaybackResult:
        dev, slot = self._slot(devid)
        effect: PlaybackEffect | None = None
        with slot.lock:
            self._hydrate_locked(dev, slot)
            if (cancel_ev is not None and cancel_ev.is_set()) or (deadline_monotonic is not None and self._clock() > deadline_monotonic):
                return PlaybackResult(False, self._snapshot_locked(dev, slot), reason="PLAYBACK_DEADLINE_ABORTED")
            self._cancel_debounce_locked(slot)
            with self.media_queue.suppress_persistence():
                eff_pm = slot.preferred_play_mode if (play_mode is None and slot.preferred_play_mode in VALID_PLAY_MODES) else ("sequential" if play_mode is None else play_mode)
                tr, tok, has_next = self.media_queue.set_queue(
                    dev, tracks, playlist_id=playlist_id, playlist_title=playlist_title,
                    play_mode=eff_pm, current_index=current_index, play_state=play_state, shuffle_order=shuffle_order,
                )
            slot.preferred_play_mode = str(self.media_queue.snapshot(dev, hydrate=False).get("play_mode") or "sequential")
            eff_state = str(self.media_queue.snapshot(dev, hydrate=False).get("play_state") or "playing")
            if eff_state == "playing":
                snap, effect = self._finish_playing_locked(dev, slot, tr, tok, command="play_url", bump_epoch=True, intent_id=intent_id, source=source)
            else:
                slot.media_state, slot.error_code = eff_state, None
                self._clear_interrupt_locked(slot)
                snap = self._commit_locked(dev, slot, bump_seq=True, bump_epoch=True, intent_id=intent_id, source=source)
        self._dispatch_effect(effect)
        return PlaybackResult(True, snap, track=tr, token=tok, has_next=has_next)

    def commit_voice_queue(self, devid: str, tracks: MediaTrack | Sequence[MediaTrack], *, cancel_ev: threading.Event | None = None, deadline_monotonic: float | None = None, playlist_id: str = "", playlist_title: str = "", play_mode: str = "sequential", current_index: int = 0, intent_id: str | None = None, source: str | None = "voice") -> PlaybackResult:
        return self.set_queue(devid, tracks, playlist_id=playlist_id, playlist_title=playlist_title, play_mode=play_mode, current_index=current_index, play_state="playing", intent_id=intent_id, source=source, cancel_ev=cancel_ev, deadline_monotonic=deadline_monotonic)

    def play(self, devid: str, *, tracks: MediaTrack | Sequence[MediaTrack] | None = None, playlist_id: str = "", playlist_title: str = "", play_mode: str | None = None, current_index: int = 0, intent_id: str | None = None, source: str | None = "portal", cancel_ev: threading.Event | None = None) -> PlaybackResult:
        if tracks is not None:
            return self.set_queue(devid, tracks, playlist_id=playlist_id, playlist_title=playlist_title, play_mode=play_mode, current_index=current_index, play_state="playing", intent_id=intent_id, source=source, cancel_ev=cancel_ev)
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            if not self.media_queue.has_active_queue(dev):
                return PlaybackResult(False, self._snapshot_locked(dev, slot), reason="NO_ACTIVE_QUEUE")
            self._cancel_debounce_locked(slot)
            with self.media_queue.suppress_persistence():
                if play_mode is not None:
                    self.media_queue.set_play_mode(dev, play_mode)
                self.media_queue.set_play_state(dev, "playing")
                cur = self.media_queue.current_track(dev)
            tr, tok, has_next = cur if cur is not None else (None, "", False)
            reissue = slot.media_state in ("error", "stopped", "idle")
            snap, effect = self._finish_playing_locked(dev, slot, tr, tok, command="play_track" if reissue else "play", bump_epoch=reissue, intent_id=intent_id, source=source)
        self._dispatch_effect(effect)
        return PlaybackResult(True, snap, track=tr, token=tok, has_next=has_next)

    def pause(self, devid: str, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            self._cancel_debounce_locked(slot)
            self._set_queue_state_locked(dev, "paused")
            if self.media_queue.has_active_queue(dev) or slot.media_state in ("playing", "paused", "interrupted"):
                slot.media_state = "paused"
            self._clear_interrupt_locked(slot)
            snap = self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source)
            effect = PlaybackEffect(dev, slot.epoch_id, slot.state_seq, "pause", intent_id=intent_id, source=source)
        self._dispatch_effect(effect)
        return snap

    def resume(self, devid: str, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self.play(devid, intent_id=intent_id, source=source).snapshot

    def stop(self, devid: str, *, clear_queue: bool = False, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            snap = self._terminal_locked(dev, slot, "stopped", clear_queue=clear_queue, intent_id=intent_id, source=source)
            effect = PlaybackEffect(dev, slot.epoch_id, slot.state_seq, "stop", intent_id=intent_id, source=source)
        self._dispatch_effect(effect)
        return snap

    def clear_queue(self, devid: str, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self.stop(devid, clear_queue=True, intent_id=intent_id, source=source)

    def _activate_locked_result(self, devid: str, op_fn: Callable[[str], tuple[MediaTrack, str, bool] | None], *, auto_next: bool = False, intent_id: str | None = None, source: str | None = "portal") -> PlaybackResult:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            self._cancel_debounce_locked(slot)
            with self.media_queue.suppress_persistence():
                stepped = op_fn(dev)
            if stepped is None:
                if auto_next and slot.media_state == "playing":
                    return PlaybackResult(True, self._terminal_locked(dev, slot, "stopped", intent_id=intent_id, source=source), reason="END_OF_QUEUE_STOPPED")
                return PlaybackResult(False, self._snapshot_locked(dev, slot), reason="END_OF_QUEUE")
            tr, tok, has_next = stepped
            snap, effect = self._finish_playing_locked(dev, slot, tr, tok, command="play_track", bump_epoch=True, intent_id=intent_id, source=source)
        self._dispatch_effect(effect)
        return PlaybackResult(True, snap, track=tr, token=tok, has_next=has_next)

    def next_track(self, devid: str, *, auto_next: bool = False, intent_id: str | None = None, source: str | None = "portal") -> PlaybackResult:
        return self._activate_locked_result(devid, self.media_queue.next_track, auto_next=auto_next, intent_id=intent_id, source=source)
    def prev_track(self, devid: str, *, intent_id: str | None = None, source: str | None = "portal") -> PlaybackResult:
        return self._activate_locked_result(devid, self.media_queue.prev_track, intent_id=intent_id, source=source)
    def jump_to(self, devid: str, index: int, *, intent_id: str | None = None, source: str | None = "portal") -> PlaybackResult:
        return self._activate_locked_result(devid, lambda d: self.media_queue.jump_to(d, int(index)), intent_id=intent_id, source=source)

    def _run_queue_edit(self, devid: str, fn: Callable[[str], None], *, intent_id: str | None, source: str | None, check_empty: bool = False) -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            had = self.media_queue.has_active_queue(dev)
            with self.media_queue.suppress_persistence():
                fn(dev)
            has_now = self.media_queue.has_active_queue(dev)
            if not had and has_now:
                slot.media_state = "playing"
            elif check_empty and not has_now:
                slot.media_state = "idle"
                self._clear_interrupt_locked(slot)
            return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=((not had and has_now) or (check_empty and not has_now)), intent_id=intent_id, source=source)

    def set_play_mode(self, devid: str, play_mode: str, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            with self.media_queue.suppress_persistence():
                mode_snap = self.media_queue.set_play_mode(dev, play_mode)
            slot.preferred_play_mode = str(mode_snap.get("play_mode") or play_mode)
            return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source)

    def publish_state_ping(self, devid: str, *, source: str | None = "telemetry") -> dict[str, Any]:
        """Bump state_seq without altering media_state/epoch_id and publish enriched bus event."""
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, persist=False, publish=True, source=source)
    def insert_next(self, devid: str, tracks: MediaTrack | Sequence[MediaTrack], *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self._run_queue_edit(devid, lambda d: self.media_queue.insert_next(d, tracks), intent_id=intent_id, source=source)
    def append(self, devid: str, tracks: MediaTrack | Sequence[MediaTrack], *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self._run_queue_edit(devid, lambda d: self.media_queue.append(d, tracks), intent_id=intent_id, source=source)
    def reorder(self, devid: str, from_index: int, to_index: int, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self._run_queue_edit(devid, lambda d: self.media_queue.reorder(d, from_index, to_index), intent_id=intent_id, source=source)
    def remove(self, devid: str, index: int, *, intent_id: str | None = None, source: str | None = "portal") -> dict[str, Any]:
        return self._run_queue_edit(devid, lambda d: self.media_queue.remove(d, index), intent_id=intent_id, source=source, check_empty=True)

    def interrupt_start(self, devid: str, interrupt_source: str, *, intent_id: str | None = None, source: str | None = None, suppress_s: float | None = None, resume_eligible_override: bool | None = None) -> dict[str, Any]:
        intr = str(interrupt_source or "").strip().lower()
        if intr not in _INTERRUPT_RESUME_POLICY:
            raise ValueError(f"invalid interrupt_source: {interrupt_source!r}")
        dev, slot = self._slot(devid)
        now = self._clock()
        policy_resume = _INTERRUPT_RESUME_POLICY[intr] if resume_eligible_override is None else bool(resume_eligible_override)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            self._cancel_debounce_locked(slot)
            if intr == "wakeup":
                slot.wakeup_until = max(slot.wakeup_until, now + (self._wakeup_suppress_s if suppress_s is None else max(0.0, float(suppress_s))))
            elif intr == "tts_broadcast":
                slot.tts_until = max(slot.tts_until, now + (self._tts_suppress_s if suppress_s is None else max(0.0, float(suppress_s))))
            elif intr == "alarm_nag":
                slot.nag_phase = "nag_playing"
            if slot.media_state == "playing":
                slot.media_state, slot.interrupted_by, slot.interrupt_state, slot.resume_eligible = "interrupted", intr, intr, policy_resume
                self._set_queue_state_locked(dev, "paused")
            elif slot.media_state == "interrupted":
                slot.interrupted_by, slot.interrupt_state, slot.resume_eligible = intr, intr, bool(slot.resume_eligible and policy_resume)
            else:
                slot.interrupt_state, slot.resume_eligible = intr, False
            return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source or intr)

    def interrupt_end(self, devid: str, interrupt_source: str | None = None, *, resume_media: bool | None = None, intent_id: str | None = None, source: str | None = None) -> dict[str, Any]:
        eff_src = str(interrupt_source or "").strip().lower() if interrupt_source is not None else None
        if eff_src is not None and eff_src not in _INTERRUPT_RESUME_POLICY:
            raise ValueError(f"invalid interrupt_source: {interrupt_source!r}")
        dev, slot = self._slot(devid)
        effect: PlaybackEffect | None = None
        with slot.lock:
            self._hydrate_locked(dev, slot)
            if (eff_src is not None and slot.interrupt_state != eff_src) or (slot.interrupt_state == "none" and slot.media_state != "interrupted"):
                return self._snapshot_locked(dev, slot)
            ended, slot.interrupt_state, slot.interrupted_by = slot.interrupt_state, "none", None
            if ended == "alarm_nag":
                slot.nag_phase, slot.nag_listen_until = "idle", 0.0
            if slot.media_state != "interrupted":
                slot.resume_eligible = False
                return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source or ended)
            should_resume = False if ended == "alarm_nag" else (
                bool(resume_media) if (ended == "mcp_voice" and resume_media is not None)
                else (bool(slot.resume_eligible) if resume_media is None else bool(resume_media and slot.resume_eligible))
            )
            slot.resume_eligible = False
            if should_resume and self.media_queue.has_active_queue(dev):
                with self.media_queue.suppress_persistence():
                    self.media_queue.set_play_state(dev, "playing")
                    cur = self.media_queue.current_track(dev)
                tr, tok, _ = cur if cur is not None else (None, "", False)
                snap, effect = self._finish_playing_locked(dev, slot, tr, tok, command="resume", bump_epoch=False, intent_id=intent_id, source=source or ended)
            else:
                slot.media_state = "paused" if self.media_queue.has_active_queue(dev) else "stopped"
                self._set_queue_state_locked(dev, slot.media_state)
                snap = self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source or ended)
        self._dispatch_effect(effect)
        return snap

    def mark_preload_window(self, devid: str, duration_s: float = 3.0) -> None:
        dev, slot = self._slot(devid)
        with slot.lock: slot.preload_until = max(slot.preload_until, self._clock() + max(0.0, float(duration_s)))
    def set_nag_phase(self, devid: str, phase: str, *, listen_until_ts: float | None = None) -> None:
        dev, slot = self._slot(devid)
        with slot.lock:
            slot.nag_phase = str(phase or "idle").strip() or "idle"
            if listen_until_ts is not None: slot.nag_listen_until = max(slot.nag_listen_until, float(listen_until_ts))
            elif slot.nag_phase == "idle": slot.nag_listen_until = 0.0
    def is_nag_listen_active(self, devid: str, *, now_ts: float | None = None) -> bool:
        dev, slot = self._slot(devid)
        with slot.lock: return slot.nag_phase in ("nag_playing", "nag_listening") and (self._wall_clock() if now_ts is None else float(now_ts)) < slot.nag_listen_until
    def _apply_debounced_pause(self, devid: str, expected_epoch: int, intent_id: str | None) -> None:
        dev, slot = self._slot(devid)
        with slot.lock:
            slot.debounce_timer = None
            if slot.epoch_id != expected_epoch or slot.media_state != "playing" or self._is_suppressed_locked(slot, self._clock()): return
            slot.media_state = "paused"
            self._set_queue_state_locked(dev, "paused")
            self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source="box_telemetry")

    def reconcile_box_status(self, devid: str, report: Mapping[str, Any], *, is_update_status: bool = False, debounce: bool = False, intent_id: str | None = None, source: str | None = "box_telemetry") -> dict[str, Any]:
        dev, slot = self._slot(devid)
        action, ps = str(report.get("action") or "").strip(), str(report.get("play_state") or "").strip().lower()
        is_play, is_pause_stop = (action == "1" or ps == "playing"), (action == "0" or ps in ("paused", "stopped"))
        av = report.get("action_vod")
        has_vod_track = isinstance(av, Mapping) and bool(str(av.get("track") or "").strip() or str(av.get("track_id") or "").strip())
        bt_conn = report.get("bluetooth_connected")
        if bt_conn is None and report.get("bluetooth_status") is not None:
            raw_bt = str(report.get("bluetooth_status") or "").strip().lower()
            bt_conn = True if raw_bt in ("1", "true", "on", "connected") else (False if raw_bt in ("0", "false", "off", "disconnected") else None)
        now = self._clock()
        with slot.lock:
            self._hydrate_locked(dev, slot)
            slot.last_speaker_report_at = self._wall_clock()
            if is_play:
                self._cancel_debounce_locked(slot)
                if slot.media_state in ("paused", "interrupted") and self.media_queue.has_active_queue(dev) and not (bt_conn is True and not has_vod_track):
                    self._set_queue_state_locked(dev, "playing")
                    slot.media_state, slot.error_code = "playing", None
                    self._clear_interrupt_locked(slot)
                    return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=False, intent_id=intent_id, source=source)
                return self._commit_locked(dev, slot, bump_seq=False, bump_epoch=False, persist=True, publish=False)
            if not is_pause_stop:
                return self._snapshot_locked(dev, slot)
            if self._is_suppressed_locked(slot, now) or slot.media_state != "playing":
                return self._commit_locked(dev, slot, bump_seq=False, bump_epoch=False, persist=True, publish=False)
            if debounce and self._debounce_s > 0 and not is_update_status:
                self._cancel_debounce_locked(slot)
                slot.debounce_timer = threading.Timer(self._debounce_s, self._apply_debounced_pause, args=(dev, slot.epoch_id, intent_id))
                slot.debounce_timer.daemon = True
                slot.debounce_timer.start()
                return self._commit_locked(dev, slot, bump_seq=False, bump_epoch=False, persist=True, publish=False)
            next_state = "stopped" if ((ps == "stopped" and not action) or (is_update_status and not self.media_queue.snapshot(dev, hydrate=False).get("has_next"))) else "paused"
            self._set_queue_state_locked(dev, next_state)
            slot.media_state = next_state
            return self._commit_locked(dev, slot, bump_seq=True, bump_epoch=(next_state == "stopped"), intent_id=intent_id, source=source)

    def _guarded_terminal(self, devid: str, guard_fn: Callable[[_DeviceSlot], bool], next_state: str, *, error_code: str | None = None, intent_id: str | None = None, source: str | None = None) -> dict[str, Any]:
        dev, slot = self._slot(devid)
        with slot.lock:
            self._hydrate_locked(dev, slot)
            if not guard_fn(slot):
                return self._snapshot_locked(dev, slot)
            return self._terminal_locked(dev, slot, next_state, error_code=error_code, intent_id=intent_id, source=source)

    def report_stream_error(self, devid: str, *, epoch_id: int | None = None, error_code: str = "STREAM_ERROR", intent_id: str | None = None, source: str | None = "range_proxy") -> dict[str, Any]:
        return self._guarded_terminal(devid, lambda s: (epoch_id is None or int(epoch_id) == s.epoch_id) and s.media_state == "playing", "error", error_code=str(error_code or "STREAM_ERROR"), intent_id=intent_id, source=source)
    def handle_eof_timeout(self, devid: str, *, epoch_id: int | None = None, intent_id: str | None = None, source: str | None = "eof_timer") -> dict[str, Any]:
        return self._guarded_terminal(devid, lambda s: (epoch_id is None or int(epoch_id) == s.epoch_id) and s.media_state == "playing" and not self._is_suppressed_locked(s, self._clock()), "stopped", intent_id=intent_id, source=source)
    def handle_mqtt_connect_reset(self, devid: str, *, intent_id: str | None = None, source: str | None = "mqtt_connect") -> dict[str, Any]:
        return self._guarded_terminal(devid, lambda s: s.media_state in ("playing", "interrupted") or s.interrupt_state != "none", "stopped", intent_id=intent_id, source=source)
    def shutdown(self) -> None:
        with self._slots_guard:
            slots = list(self._slots.values())
        for slot in slots:
            with slot.lock:
                self._cancel_debounce_locked(slot)
        self.event_bus.close()


__all__ = ["DevicePlaybackActor", "PlaybackEffect", "PlaybackResult"]
