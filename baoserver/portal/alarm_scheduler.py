"""Server-side nagging alarm scheduler with Taipei DND guard and dual-track ack state."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from baoserver.edge.mqtt_push import push_audio_to_speaker, push_tts_to_speaker
from baoserver.edge.tts_silence import OPEN_MIC_TRAILING_SILENCE_S
from baoserver.portal.db import parse_utc_iso, utc_now, utc_now_iso
from baoserver.portal.mqtt_routes import _is_broker_push_ready, _resolve_alarm_public_base

_TAIPEI_TZ = ZoneInfo("Asia/Taipei")
NAG_REPLY_CUE = "請說知道了關閉提醒。"
_END_SENTENCE_PUNCT = set("。！？!?；;，,、")


def _coerce_utc(dt: datetime | None) -> datetime:
    cur = dt or utc_now()
    if cur.tzinfo is None:
        return cur.replace(tzinfo=timezone.utc)
    return cur.astimezone(timezone.utc)


def _repeat_matches(repeat_mask: str, iso_weekday: int) -> bool:
    rep = str(repeat_mask or "").strip().lower()
    if not rep or rep == "daily":
        return True
    if rep == "weekdays":
        return 1 <= iso_weekday <= 5
    if rep == "weekends":
        return iso_weekday in (6, 7)
    days = {int(x) for x in rep.split(",") if x.isdigit() and 1 <= int(x) <= 7}
    return iso_weekday in days if days else True


def _hhmm_to_min(raw: str, default_min: int) -> int:
    h_s, _, m_s = str(raw or "").strip().partition(":")
    try:
        h, m = int(h_s), int(m_s)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except (TypeError, ValueError):
        pass
    return default_min


def is_in_dnd_window(dnd_config: dict[str, Any] | None, tpe_dt: datetime) -> bool:
    """Evaluate Taipei local time against device DND schedule (including overnight wrap)."""
    cfg = dnd_config or {}
    if not bool(cfg.get("enabled")):
        return False
    start_m = _hhmm_to_min(str(cfg.get("start_hhmm") or "23:00"), 23 * 60)
    end_m = _hhmm_to_min(str(cfg.get("end_hhmm") or "07:00"), 7 * 60)
    cur_m = tpe_dt.hour * 60 + tpe_dt.minute
    if start_m < end_m:
        return start_m <= cur_m < end_m
    if start_m > end_m:
        return cur_m >= start_m or cur_m < end_m
    return True


def build_nag_prompt_text(alarm: dict[str, Any]) -> str:
    """Build concise prompt text for TTS/default nag alerts with explicit reply cue and no '确认'."""
    rtype = str(alarm.get("ringtone_type") or "default").strip().lower()
    if rtype == "tts":
        raw = str(alarm.get("ringtone_source") or "").strip()
        base = raw if raw else "時間到了"
    else:
        lbl = str(alarm.get("label") or "").strip()
        base = f"{lbl}，時間到了" if lbl else "時間到了"
    clean = (base.replace("确认", "確認").strip()) or "時間到了"
    stripped = clean.rstrip("。！？!?.,，、；; ")
    if stripped.endswith("請說知道了關閉提醒") or stripped.endswith("知道了關閉提醒"):
        return clean[:200]
    sep = "" if clean[-1] in _END_SENTENCE_PUNCT else "，"
    max_body = 200 - len(sep) - len(NAG_REPLY_CUE)
    if len(clean) > max_body:
        clean = clean[:max_body].rstrip()
        sep = "" if not clean or clean[-1] in _END_SENTENCE_PUNCT else "，"
    return f"{clean}{sep}{NAG_REPLY_CUE}"[:200]


def build_audio_nag_followup_text(alarm: dict[str, Any]) -> str:
    """Build concise follow-up QuerySession open-mic prompt after audio nag playback ends."""
    lbl = str(alarm.get("label") or "").strip()
    raw = f"{lbl}，請說知道了關閉提醒。" if lbl else "請說知道了關閉提醒。"
    return raw.replace("确认", "確認")[:200]


class AlarmNagScheduler:
    """Background tick scheduler + SQLite state machine for recurring nag alarms."""

    def __init__(
        self,
        runtime: Any,
        *,
        tick_interval_s: float = 2.0,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
        listen_window_s: float = 12.0,
        audio_followup_delay_s: float = 0.5,
        default_audio_playback_s: float = 15.0,
        tts_synth_headroom_s: float = 6.0,
    ) -> None:
        self.runtime = runtime
        self._tick_interval_s = max(0.2, float(tick_interval_s))
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn
        self._listen_window_s = max(0.0, float(listen_window_s))
        self._audio_followup_delay_s = max(0.0, float(audio_followup_delay_s))
        self._default_audio_playback_s = max(1.0, float(default_audio_playback_s))
        self._tts_synth_headroom_s = max(0.0, float(tts_synth_headroom_s))
        self._stop_event = threading.Event()
        self._tick_lock = threading.Lock()
        self._phase_lock = threading.Lock()
        self._pending_audio_nags: dict[str, dict[str, Any]] = {}
        self._listen_windows: dict[str, tuple[datetime, datetime, str]] = {}
        self._nag_retry_counts: dict[str, int] = {}
        self._followup_timers: dict[str, threading.Timer] = {}
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="alarm-nag-scheduler", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop_event.set()
        with self._phase_lock:
            timers = list(self._followup_timers.values())
            self._followup_timers.clear()
            self._pending_audio_nags.clear()
            self._listen_windows.clear()
            self._nag_retry_counts.clear()
        for tmr in timers:
            tmr.cancel()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop_event.wait(self._tick_interval_s):
            try:
                self.tick()
            except Exception as exc:
                self._emit({"kind": "alarm_scheduler", "outcome": "nag_tick_error", "detail": str(exc)})

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def _upsert_state(
        self,
        al: dict[str, Any],
        status: str,
        *,
        last_fired_minute: str,
        started_at: str | None,
        next_nag_at: str | None,
        attempt_count: int,
        updated_at: str,
    ) -> None:
        with self.runtime.db.transaction():
            self.runtime.db.execute(
                """
                INSERT INTO alarm_nag_state (
                    alarm_id, devid, user_id, status, last_fired_minute,
                    started_at, next_nag_at, attempt_count, acked_at, ack_reason, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, '', ?)
                ON CONFLICT(alarm_id) DO UPDATE SET
                    devid = excluded.devid, user_id = excluded.user_id, status = excluded.status,
                    last_fired_minute = excluded.last_fired_minute, started_at = excluded.started_at,
                    next_nag_at = excluded.next_nag_at, attempt_count = excluded.attempt_count,
                    acked_at = NULL, ack_reason = '', updated_at = excluded.updated_at
                """,
                (al["alarm_id"], al["devid"], al["user_id"], status, last_fired_minute, started_at, next_nag_at, int(attempt_count), updated_at),
            )

    def has_active_nags(self, devid: str) -> bool:
        clean_dev = (devid or "").strip()
        if not clean_dev:
            return False
        row = self.runtime.db.fetchone(
            "SELECT 1 AS ok FROM alarm_nag_state WHERE devid = ? AND status = 'nagging' LIMIT 1",
            (clean_dev,),
        )
        return row is not None

    def list_active_nags(self, *, devid: str, user_id: str | None = None) -> list[dict[str, Any]]:
        clean_dev = (devid or "").strip()
        if not clean_dev:
            return []
        params: list[Any] = [clean_dev]
        uid_clause = ""
        if user_id:
            uid_clause = "AND s.user_id = ?"
            params.append(user_id)
        rows = self.runtime.db.fetchall(
            f"""
            SELECT s.alarm_id, s.attempt_count, a.nag_max_attempts, a.label, a.ringtone_title, a.time_hhmm,
                   s.started_at, s.next_nag_at
            FROM alarm_nag_state s
            JOIN box_alarms a ON a.alarm_id = s.alarm_id
            WHERE s.devid = ? {uid_clause} AND s.status = 'nagging' AND a.enabled = 1 AND a.alarm_mode = 'nag'
            ORDER BY s.started_at ASC
            """,
            tuple(params),
        )
        return [
            {
                "alarm_id": r["alarm_id"],
                "attempt_count": int(r.get("attempt_count") or 0),
                "nag_max_attempts": int(r.get("nag_max_attempts") or 10),
                "label": str(r.get("label") or ""),
                "ringtone_title": str(r.get("ringtone_title") or ""),
                "time_hhmm": str(r.get("time_hhmm") or ""),
                "started_at": r.get("started_at"),
                "next_nag_at": r.get("next_nag_at"),
            }
            for r in rows
        ]

    def ack_alarm(
        self,
        *,
        alarm_id: str,
        devid: str,
        user_id: str | None = None,
        reason: str = "portal_manual",
        now_dt: datetime | None = None,
    ) -> dict[str, Any]:
        clean_aid = (alarm_id or "").strip()
        clean_dev = (devid or "").strip()
        now_s = utc_now_iso(_coerce_utc(now_dt or self._now_fn()))
        with self.runtime.db.transaction():
            row = self.runtime.db.fetchone(
                "SELECT * FROM alarm_nag_state WHERE alarm_id = ? AND devid = ?",
                (clean_aid, clean_dev),
            )
            if row is None or (user_id and row.get("user_id") != user_id):
                return {"alarm_id": clean_aid, "devid": clean_dev, "acked": False, "status": "idle", "ack_reason": reason, "acked_at": None}
            if row.get("status") != "nagging":
                return {
                    "alarm_id": clean_aid,
                    "devid": clean_dev,
                    "acked": False,
                    "status": str(row.get("status") or "idle"),
                    "ack_reason": str(row.get("ack_reason") or reason),
                    "acked_at": row.get("acked_at"),
                }
            self.runtime.db.execute(
                """
                UPDATE alarm_nag_state
                SET status = 'acked', acked_at = ?, ack_reason = ?, next_nag_at = NULL, updated_at = ?
                WHERE alarm_id = ? AND devid = ? AND status = 'nagging'
                """,
                (now_s, reason, now_s, clean_aid, clean_dev),
            )
        self._clear_device_nag_state(clean_dev, alarm_id=clean_aid)
        self._end_actor_nag_if_idle(clean_dev)
        self._publish_nag_change(clean_dev)
        self._emit({"kind": "alarm_scheduler", "outcome": "nag_acked", "alarm_id": clean_aid, "devid": clean_dev, "ack_reason": reason})
        return {"alarm_id": clean_aid, "devid": clean_dev, "acked": True, "status": "acked", "ack_reason": reason, "acked_at": now_s}

    def ack_active_nags_for_device(self, devid: str, *, reason: str = "asr_speech", now_dt: datetime | None = None) -> int:
        clean_dev = (devid or "").strip()
        if not clean_dev:
            return 0
        now_s = utc_now_iso(_coerce_utc(now_dt or self._now_fn()))
        with self.runtime.db.transaction():
            cnt = self.runtime.db.execute(
                """
                UPDATE alarm_nag_state
                SET status = 'acked', acked_at = ?, ack_reason = ?, next_nag_at = NULL, updated_at = ?
                WHERE devid = ? AND status = 'nagging'
                """,
                (now_s, reason, now_s, clean_dev),
            )
        self._clear_device_nag_state(clean_dev)
        self._end_actor_nag_if_idle(clean_dev)
        if cnt > 0:
            self._publish_nag_change(clean_dev)
            self._emit({"kind": "alarm_scheduler", "outcome": "nag_acked", "devid": clean_dev, "count": cnt, "ack_reason": reason})
        return int(cnt)

    def _publish_nag_change(self, devid: str) -> None:
        pub_fn = getattr(self.runtime, "publish_device_bus_snapshot", None)
        if callable(pub_fn):
            try:
                pub_fn(devid, source="alarm_nag")
            except Exception:
                pass

    def _clear_device_nag_state(self, devid: str, *, alarm_id: str | None = None) -> None:
        clean_dev = (devid or "").strip()
        with self._phase_lock:
            self._listen_windows.pop(clean_dev, None)
            self._nag_retry_counts.pop(clean_dev, None)
            if alarm_id is not None:
                self._pending_audio_nags.pop(alarm_id, None)
                if (tmr := self._followup_timers.pop(alarm_id, None)) is not None:
                    tmr.cancel()
            else:
                for aid in [k for k, v in self._pending_audio_nags.items() if v.get("devid") == clean_dev]:
                    self._pending_audio_nags.pop(aid, None)
                    if (tmr := self._followup_timers.pop(aid, None)) is not None:
                        tmr.cancel()

    def reset_nag_retry_budget(self, devid: str) -> None:
        """Reset per-device consecutive nag_retry counter (called on new attempt or ack)."""
        if clean_dev := (devid or "").strip():
            with self._phase_lock:
                self._nag_retry_counts.pop(clean_dev, None)

    def consume_nag_retry_budget(self, devid: str, *, max_retries: int = 2) -> tuple[bool, int]:
        """Attempt to consume one nag_retry slot; returns (allowed, count_used)."""
        clean_dev = (devid or "").strip()
        if not clean_dev or max_retries <= 0 or not self.has_active_nags(clean_dev):
            return False, 0
        with self._phase_lock:
            used = int(self._nag_retry_counts.get(clean_dev, 0))
            if used >= max_retries:
                return False, used
            used += 1
            self._nag_retry_counts[clean_dev] = used
            return True, used

    def extend_listen_window(self, devid: str, *, duration_s: float | None = None) -> None:
        """Extend active QuerySession listen window so nag_retry isn't preempted by short nag_interval_s."""
        clean_dev = (devid or "").strip()
        if not clean_dev or not self.has_active_nags(clean_dev):
            return
        now_utc = _coerce_utc(self._now_fn())
        ext_s = float(duration_s) if duration_s is not None else (self._listen_window_s + self._tts_synth_headroom_s)
        listen_until = now_utc + timedelta(seconds=max(1.0, ext_s))
        with self._phase_lock:
            cur = self._listen_windows.get(clean_dev)
            if cur is None or listen_until > cur[1]:
                self._listen_windows[clean_dev] = (now_utc, listen_until, "nag_listening")
        actor = getattr(self.runtime, "playback_actor", None)
        if actor is not None and callable(getattr(actor, "set_nag_phase", None)):
            try:
                actor.set_nag_phase(clean_dev, "nag_listening", listen_until_ts=listen_until.timestamp())
            except Exception:
                pass
        with self.runtime.db.transaction():
            self.runtime.db.execute(
                """
                UPDATE alarm_nag_state
                SET next_nag_at = ?, updated_at = ?
                WHERE devid = ? AND status = 'nagging' AND (next_nag_at IS NULL OR next_nag_at < ?)
                """,
                (utc_now_iso(listen_until), utc_now_iso(now_utc), clean_dev, utc_now_iso(listen_until)),
            )

    def _end_actor_nag_if_idle(self, devid: str) -> None:
        actor = getattr(self.runtime, "playback_actor", None)
        if actor is not None and not self.has_active_nags(devid):
            try:
                actor.interrupt_end(devid, "alarm_nag", source="alarm_nag")
            except Exception:
                pass

    def _estimate_playback_s(self, al: dict[str, Any]) -> float:
        explicit = al.get("nag_playback_s") or al.get("duration_s")
        if explicit is not None and not isinstance(explicit, bool):
            try:
                if float(explicit) > 0:
                    return max(1.0, float(explicit))
            except (TypeError, ValueError):
                pass
        rtype = str(al.get("ringtone_type") or "default").strip().lower()
        if rtype == "youtube":
            return self._default_audio_playback_s
        return (
            max(2.0, min(20.0, len(build_nag_prompt_text(al)) * 0.25))
            + OPEN_MIC_TRAILING_SILENCE_S
            + self._tts_synth_headroom_s
        )

    def _is_listen_window_active(self, devid: str, now_utc: datetime) -> bool:
        if not self.has_active_nags(devid):
            self._clear_device_nag_state(devid)
            return False
        with self._phase_lock:
            win = self._listen_windows.get(devid)
            if win is not None and win[0] <= now_utc < win[1]:
                return True
        actor = getattr(self.runtime, "playback_actor", None)
        if actor is not None and callable(getattr(actor, "is_nag_listen_active", None)):
            try:
                return bool(actor.is_nag_listen_active(devid, now_ts=now_utc.timestamp()))
            except Exception:
                pass
        return False

    def on_alarm_audio_eof(self, alarm_id: str, info: Mapping[str, Any] | None = None) -> bool:
        """DD-8a two-step follow-up: on audio nag stream EOF, push a QuerySession open-mic TTS prompt."""
        clean_aid = (alarm_id or "").strip()
        if not clean_aid:
            return False
        with self._phase_lock:
            pending = self._pending_audio_nags.get(clean_aid)
            if not pending or pending.get("followup_sent") or pending.get("followup_scheduled"):
                return False
            devid = str(pending["devid"])
            expected_epoch = int(pending["epoch_id"])
            if info and info.get("epoch_id") is not None and int(info["epoch_id"]) != expected_epoch:
                return False
            actor = getattr(self.runtime, "playback_actor", None)
            if actor is not None and not actor.is_epoch_current(devid, expected_epoch):
                self._pending_audio_nags.pop(clean_aid, None)
                return False
            row = self.runtime.db.fetchone("SELECT status FROM alarm_nag_state WHERE alarm_id = ?", (clean_aid,))
            if row is None or row.get("status") != "nagging":
                self._pending_audio_nags.pop(clean_aid, None)
                return False
            pending["followup_scheduled"] = True
            al = dict(pending["alarm"])

        def _fire_followup() -> bool:
            with self._phase_lock:
                self._followup_timers.pop(clean_aid, None)
                cur_p = self._pending_audio_nags.get(clean_aid)
                if not cur_p or cur_p.get("followup_sent"):
                    return False
                if actor is not None and not actor.is_epoch_current(devid, expected_epoch):
                    self._pending_audio_nags.pop(clean_aid, None)
                    return False
                row_now = self.runtime.db.fetchone("SELECT status, next_nag_at FROM alarm_nag_state WHERE alarm_id = ?", (clean_aid,))
                if row_now is None or row_now.get("status") != "nagging":
                    self._pending_audio_nags.pop(clean_aid, None)
                    return False
                broker = getattr(self.runtime, "mqtt_broker", None)
                if not _is_broker_push_ready(broker, devid):
                    cur_p["followup_scheduled"] = False
                    return False
                cur_p["followup_sent"] = True
            prompt_txt = build_audio_nag_followup_text(al)
            try:
                push_tts_to_speaker(broker, devid, prompt_txt, open_mic=True, source_kind="alarm_nag")
            except Exception as exc:
                self._emit({"kind": "alarm_scheduler", "outcome": "nag_followup_failed", "alarm_id": clean_aid, "devid": devid, "detail": str(exc)})
                return False
            now_utc = _coerce_utc(self._now_fn())
            ftts_s = (
                max(2.0, min(15.0, len(prompt_txt) * 0.25))
                + OPEN_MIC_TRAILING_SILENCE_S
                + self._tts_synth_headroom_s
            )
            listen_until = now_utc + timedelta(seconds=ftts_s + self._listen_window_s)
            with self._phase_lock:
                self._listen_windows[devid] = (now_utc, listen_until, "nag_listening")
                self._nag_retry_counts.pop(devid, None)
            if actor is not None and callable(getattr(actor, "set_nag_phase", None)):
                actor.set_nag_phase(devid, "nag_listening", listen_until_ts=listen_until.timestamp())
            cur_next = parse_utc_iso(row_now.get("next_nag_at"))
            if cur_next is None or listen_until > cur_next:
                with self.runtime.db.transaction():
                    self.runtime.db.execute(
                        "UPDATE alarm_nag_state SET next_nag_at = ?, updated_at = ? WHERE alarm_id = ? AND status = 'nagging'",
                        (utc_now_iso(listen_until), utc_now_iso(now_utc), clean_aid),
                    )
            self._emit({"kind": "alarm_scheduler", "outcome": "nag_followup_open_mic", "alarm_id": clean_aid, "devid": devid, "epoch_id": expected_epoch})
            return True

        if self._audio_followup_delay_s <= 0:
            return _fire_followup()
        tmr = threading.Timer(self._audio_followup_delay_s, _fire_followup)
        tmr.daemon = True
        with self._phase_lock:
            if (old := self._followup_timers.pop(clean_aid, None)) is not None:
                old.cancel()
            self._followup_timers[clean_aid] = tmr
        tmr.start()
        return True

    def _dispatch_push(self, al: dict[str, Any], *, now_utc: datetime | None = None) -> None:
        devid = al["devid"]
        eff_now = _coerce_utc(now_utc or self._now_fn())
        broker = getattr(self.runtime, "mqtt_broker", None)
        actor = getattr(self.runtime, "playback_actor", None)
        if actor is not None:
            try:
                actor.interrupt_start(devid, "alarm_nag", source="alarm_nag")
            except Exception:
                pass
        epoch_id = actor.current_epoch_id(devid) if actor is not None else 0
        playback_s = self._estimate_playback_s(al)
        listen_until = eff_now + timedelta(seconds=playback_s + self._listen_window_s)
        rtype = str(al.get("ringtone_type") or "default").strip().lower()
        phase = "nag_playing" if rtype == "youtube" else "nag_listening"
        with self._phase_lock:
            self._listen_windows[devid] = (eff_now, listen_until, phase)
            self._nag_retry_counts.pop(devid, None)
        if actor is not None and callable(getattr(actor, "set_nag_phase", None)):
            actor.set_nag_phase(devid, phase, listen_until_ts=listen_until.timestamp())
        if rtype == "youtube":
            with self._phase_lock:
                if (old := self._followup_timers.pop(al["alarm_id"], None)) is not None:
                    old.cancel()
                self._pending_audio_nags[al["alarm_id"]] = {
                    "alarm": dict(al), "devid": devid, "epoch_id": epoch_id,
                    "followup_sent": False, "followup_scheduled": False,
                }
            pub_base = _resolve_alarm_public_base(self.runtime)
            audio_url = f"{pub_base}/ainirobot/alarm/{al['alarm_id']}.m4a"
            title = str(al.get("ringtone_title") or al.get("label") or "鬧鐘提醒").strip()
            push_audio_to_speaker(broker, devid, audio_url, title=title, open_mic=False, epoch_id=epoch_id)
            return
        push_tts_to_speaker(broker, devid, build_nag_prompt_text(al), open_mic=True, source_kind="alarm_nag")

    def tick(self, now_dt: datetime | None = None) -> dict[str, int]:
        """Evaluate all enabled nag alarms once and dispatch due open-mic pushes."""
        if not self._tick_lock.acquire(blocking=False):
            return {"dispatched": 0, "suppressed_dnd": 0, "capped": 0, "skipped_offline": 0, "deferred_listen_window": 0}
        try:
            now_utc = _coerce_utc(now_dt or self._now_fn())
            now_iso = utc_now_iso(now_utc)
            tpe_now = now_utc.astimezone(_TAIPEI_TZ)
            cur_hhmm = tpe_now.strftime("%H:%M")
            cur_min = tpe_now.strftime("%Y-%m-%d %H:%M")
            alarms = self.runtime.box_controls.list_all_enabled_nag_alarms()
            state_rows = self.runtime.db.fetchall("SELECT * FROM alarm_nag_state")
            states = {str(r["alarm_id"]): r for r in state_rows}
            counts = {"dispatched": 0, "suppressed_dnd": 0, "capped": 0, "skipped_offline": 0, "deferred_listen_window": 0}
            dnd_cache: dict[str, dict[str, Any]] = {}
            broker = getattr(self.runtime, "mqtt_broker", None)

            for al in alarms:
                aid, devid, uid = al["alarm_id"], al["devid"], al["user_id"]
                interval_s = max(15, min(300, int(al.get("nag_interval_s") or 60)))
                max_att = max(1, min(30, int(al.get("nag_max_attempts") or 10)))
                override_dnd = bool(al.get("override_dnd", False))
                st = states.get(aid)
                is_active = bool(st and st.get("status") == "nagging")

                if is_active:
                    assert st is not None
                    next_at = parse_utc_iso(st.get("next_nag_at"))
                    if next_at is not None and now_utc < next_at:
                        continue
                    attempts = int(st.get("attempt_count") or 0)
                    started_at = str(st.get("started_at") or now_iso)
                    fired_min = str(st.get("last_fired_minute") or cur_min)
                else:
                    if al["time_hhmm"] != cur_hhmm or not _repeat_matches(str(al.get("repeat_mask") or ""), tpe_now.isoweekday()):
                        continue
                    if st and st.get("last_fired_minute") == cur_min:
                        continue
                    attempts = 0
                    started_at = now_iso
                    fired_min = cur_min

                if devid not in dnd_cache:
                    pol = self.runtime.settings.resolve_effective(devid, ensure_device_row=False)
                    dnd_cache[devid] = dict(getattr(pol, "dnd_config", {}) or {})
                if not override_dnd and is_in_dnd_window(dnd_cache[devid], tpe_now):
                    self._upsert_state(al, "suppressed_dnd", last_fired_minute=fired_min, started_at=started_at, next_nag_at=None, attempt_count=attempts, updated_at=now_iso)
                    self._publish_nag_change(devid)
                    counts["suppressed_dnd"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_suppressed_dnd", "alarm_id": aid, "devid": devid})
                    continue

                if is_active and attempts >= max_att:
                    self._upsert_state(al, "capped", last_fired_minute=fired_min, started_at=started_at, next_nag_at=None, attempt_count=attempts, updated_at=now_iso)
                    self._clear_device_nag_state(devid, alarm_id=aid)
                    self._end_actor_nag_if_idle(devid)
                    self._publish_nag_change(devid)
                    counts["capped"] += 1
                    continue

                if self._is_listen_window_active(devid, now_utc):
                    counts["deferred_listen_window"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "NAG_LISTEN_WINDOW_ACTIVE", "alarm_id": aid, "devid": devid})
                    continue

                new_att = attempts + 1
                playback_s = self._estimate_playback_s(al)
                eff_cooldown_s = max(float(interval_s), playback_s + self._listen_window_s)
                next_at_s = utc_now_iso(now_utc + timedelta(seconds=eff_cooldown_s))
                if not _is_broker_push_ready(broker, devid):
                    self._upsert_state(al, "nagging", last_fired_minute=fired_min, started_at=started_at, next_nag_at=utc_now_iso(now_utc + timedelta(seconds=interval_s)), attempt_count=new_att, updated_at=now_iso)
                    self._publish_nag_change(devid)
                    counts["skipped_offline"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_skipped_offline", "alarm_id": aid, "devid": devid, "attempt_count": new_att})
                    continue

                try:
                    self._dispatch_push(al, now_utc=now_utc)
                    counts["dispatched"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_dispatched", "alarm_id": aid, "devid": devid, "attempt_count": new_att, "ringtone_type": al.get("ringtone_type")})
                except Exception as exc:
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_push_failed", "alarm_id": aid, "devid": devid, "detail": str(exc)})
                self._upsert_state(al, "nagging", last_fired_minute=fired_min, started_at=started_at, next_nag_at=next_at_s, attempt_count=new_att, updated_at=now_iso)
                self._publish_nag_change(devid)
            return counts
        finally:
            self._tick_lock.release()


__all__ = ["AlarmNagScheduler", "build_audio_nag_followup_text", "build_nag_prompt_text", "is_in_dnd_window"]
