"""Server-side nagging alarm scheduler with Taipei DND guard and dual-track ack state."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import threading
from typing import Any, Callable
from zoneinfo import ZoneInfo

from baoserver.edge.mqtt_push import push_audio_to_speaker, push_tts_to_speaker
from baoserver.portal.db import parse_utc_iso, utc_now, utc_now_iso
from baoserver.portal.mqtt_routes import _is_broker_push_ready, _resolve_alarm_public_base

_TAIPEI_TZ = ZoneInfo("Asia/Taipei")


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
    """Build concise prompt text for TTS/default nag alerts, guaranteed free of '确认'."""
    rtype = str(alarm.get("ringtone_type") or "default").strip().lower()
    if rtype == "tts":
        raw = str(alarm.get("ringtone_source") or "").strip()
    else:
        lbl = str(alarm.get("label") or "").strip()
        raw = f"{lbl}，時間到了，請回應。" if lbl else "時間到了，請回應。"
    clean = (raw or "時間到了，請回應。").replace("确认", "確認")
    return clean[:200]


class AlarmNagScheduler:
    """Background tick scheduler + SQLite state machine for recurring nag alarms."""

    def __init__(
        self,
        runtime: Any,
        *,
        tick_interval_s: float = 2.0,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.runtime = runtime
        self._tick_interval_s = max(0.2, float(tick_interval_s))
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn
        self._stop_event = threading.Event()
        self._tick_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="alarm-nag-scheduler", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop_event.set()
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
        if cnt > 0:
            self._emit({"kind": "alarm_scheduler", "outcome": "nag_acked", "devid": clean_dev, "count": cnt, "ack_reason": reason})
        return int(cnt)

    def _dispatch_push(self, al: dict[str, Any]) -> None:
        devid = al["devid"]
        broker = getattr(self.runtime, "mqtt_broker", None)
        rtype = str(al.get("ringtone_type") or "default").strip().lower()
        if rtype == "youtube":
            pub_base = _resolve_alarm_public_base(self.runtime)
            audio_url = f"{pub_base}/ainirobot/alarm/{al['alarm_id']}.m4a"
            title = str(al.get("ringtone_title") or al.get("label") or "鬧鐘提醒").strip()
            push_audio_to_speaker(broker, devid, audio_url, title=title, open_mic=True)
            return
        push_tts_to_speaker(broker, devid, build_nag_prompt_text(al), open_mic=True)

    def tick(self, now_dt: datetime | None = None) -> dict[str, int]:
        """Evaluate all enabled nag alarms once and dispatch due open-mic pushes."""
        if not self._tick_lock.acquire(blocking=False):
            return {"dispatched": 0, "suppressed_dnd": 0, "capped": 0, "skipped_offline": 0}
        try:
            now_utc = _coerce_utc(now_dt or self._now_fn())
            now_iso = utc_now_iso(now_utc)
            tpe_now = now_utc.astimezone(_TAIPEI_TZ)
            cur_hhmm = tpe_now.strftime("%H:%M")
            cur_min = tpe_now.strftime("%Y-%m-%d %H:%M")
            alarms = self.runtime.box_controls.list_all_enabled_nag_alarms()
            state_rows = self.runtime.db.fetchall("SELECT * FROM alarm_nag_state")
            states = {str(r["alarm_id"]): r for r in state_rows}
            counts = {"dispatched": 0, "suppressed_dnd": 0, "capped": 0, "skipped_offline": 0}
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
                    counts["suppressed_dnd"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_suppressed_dnd", "alarm_id": aid, "devid": devid})
                    continue

                if is_active and attempts >= max_att:
                    self._upsert_state(al, "capped", last_fired_minute=fired_min, started_at=started_at, next_nag_at=None, attempt_count=attempts, updated_at=now_iso)
                    counts["capped"] += 1
                    continue

                new_att = attempts + 1
                next_at_s = utc_now_iso(now_utc + timedelta(seconds=interval_s))
                if not _is_broker_push_ready(broker, devid):
                    self._upsert_state(al, "nagging", last_fired_minute=fired_min, started_at=started_at, next_nag_at=next_at_s, attempt_count=new_att, updated_at=now_iso)
                    counts["skipped_offline"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_skipped_offline", "alarm_id": aid, "devid": devid, "attempt_count": new_att})
                    continue

                try:
                    self._dispatch_push(al)
                    counts["dispatched"] += 1
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_dispatched", "alarm_id": aid, "devid": devid, "attempt_count": new_att, "ringtone_type": al.get("ringtone_type")})
                except Exception as exc:
                    self._emit({"kind": "alarm_scheduler", "outcome": "nag_push_failed", "alarm_id": aid, "devid": devid, "detail": str(exc)})
                self._upsert_state(al, "nagging", last_fired_minute=fired_min, started_at=started_at, next_nag_at=next_at_s, attempt_count=new_att, updated_at=now_iso)
            return counts
        finally:
            self._tick_lock.release()


__all__ = ["AlarmNagScheduler", "build_nag_prompt_text", "is_in_dnd_window"]
