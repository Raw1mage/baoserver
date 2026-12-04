"""Per-box SQLite alarms and countdown timers repository (Layer 4 / v7)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
import uuid

from baoserver.portal.db import (
    PortalDatabase,
    PortalNotFoundError,
    PortalValidationError,
    utc_now,
    utc_now_iso,
)

_HHMM_RX = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_REPEAT_RX = re.compile(r"^(?:|daily|weekdays|weekends|[1-7](?:,[1-7]){0,6})$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")


def _clean_time_hhmm(raw: str) -> str:
    val = str(raw or "").strip()
    if not _HHMM_RX.match(val):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "time_hhmm must be HH:MM (00:00..23:59)")
    return val


def _clean_repeat_mask(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if not _REPEAT_RX.match(val):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "repeat_mask must be '', 'daily', 'weekdays', 'weekends', or comma-separated 1..7",
        )
    return val


def _clean_label(raw: Any) -> str:
    return _CONTROL_CHARS_RX.sub("", str(raw or "")).strip()[:64]


def _serialize_alarm(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "alarm_id": row["alarm_id"],
        "user_id": row["user_id"],
        "devid": row["devid"],
        "time_hhmm": row["time_hhmm"],
        "repeat_mask": row.get("repeat_mask") or "",
        "label": row.get("label") or "",
        "enabled": bool(int(row.get("enabled", 1))),
        "synced_at": row.get("synced_at"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _serialize_timer(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "timer_id": row["timer_id"],
        "user_id": row["user_id"],
        "devid": row["devid"],
        "duration_sec": int(row["duration_sec"]),
        "fire_at": row["fire_at"],
        "label": row.get("label") or "",
        "status": row["status"],
        "created_at": row["created_at"],
    }


class BoxControlsStore:
    """Tenant-isolated CRUD store for per-device box_alarms and box_timers."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn

    def _now(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def list_alarms(self, *, user_id: str, devid: str) -> list[dict[str, Any]]:
        self.db.assert_device_owner(devid, user_id)
        rows = self.db.fetchall(
            """
            SELECT * FROM box_alarms
            WHERE user_id = ? AND devid = ?
            ORDER BY time_hhmm ASC, created_at ASC
            """,
            (user_id, devid),
        )
        return [_serialize_alarm(r) for r in rows]

    def list_alarms_for_device(self, devid: str) -> list[dict[str, Any]]:
        """List enabled alarms for the device's current active owner (for BizSpeaker/alarm_list)."""
        dev = self.db.fetchone("SELECT owner_user_id FROM devices WHERE devid = ?", (devid,))
        owner_uid = str((dev or {}).get("owner_user_id") or "").strip()
        if not owner_uid:
            return []
        rows = self.db.fetchall(
            """
            SELECT * FROM box_alarms
            WHERE user_id = ? AND devid = ? AND enabled = 1
            ORDER BY time_hhmm ASC, created_at ASC
            """,
            (owner_uid, devid),
        )
        return [_serialize_alarm(r) for r in rows]

    def create_alarm(
        self,
        *,
        user_id: str,
        devid: str,
        time_hhmm: str,
        repeat_mask: str = "",
        label: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        hhmm = _clean_time_hhmm(time_hhmm)
        rep = _clean_repeat_mask(repeat_mask)
        lbl = _clean_label(label)
        if not isinstance(enabled, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "enabled must be a boolean")
        alarm_id = str(uuid.uuid4())
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO box_alarms (
                    alarm_id, user_id, devid, time_hhmm, repeat_mask, label,
                    enabled, synced_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (alarm_id, user_id, devid, hhmm, rep, lbl, 1 if enabled else 0, now_s, now_s),
            )
            row = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ?", (alarm_id,))
        assert row is not None
        self._emit({"kind": "portal.box.alarm_created", "user_id": user_id, "devid": devid, "alarm_id": alarm_id})
        return _serialize_alarm(row)

    def update_alarm(
        self,
        *,
        user_id: str,
        devid: str,
        alarm_id: str,
        time_hhmm: str | None = None,
        repeat_mask: str | None = None,
        label: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        clean_aid = (alarm_id or "").strip()
        with self.db.transaction():
            row = self.db.fetchone(
                "SELECT * FROM box_alarms WHERE alarm_id = ? AND user_id = ? AND devid = ?",
                (clean_aid, user_id, devid),
            )
            if row is None:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "alarm not found")
            new_time = row["time_hhmm"] if time_hhmm is None else _clean_time_hhmm(time_hhmm)
            new_rep = row["repeat_mask"] if repeat_mask is None else _clean_repeat_mask(repeat_mask)
            new_lbl = row["label"] if label is None else _clean_label(label)
            if enabled is not None and not isinstance(enabled, bool):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "enabled must be a boolean")
            new_en = int(row["enabled"]) if enabled is None else (1 if enabled else 0)
            now_s = utc_now_iso(self._now())
            self.db.execute(
                """
                UPDATE box_alarms
                SET time_hhmm = ?, repeat_mask = ?, label = ?, enabled = ?, updated_at = ?
                WHERE alarm_id = ? AND user_id = ? AND devid = ?
                """,
                (new_time, new_rep, new_lbl, new_en, now_s, clean_aid, user_id, devid),
            )
            updated = self.db.fetchone("SELECT * FROM box_alarms WHERE alarm_id = ?", (clean_aid,))
        assert updated is not None
        return _serialize_alarm(updated)

    def mark_alarm_synced(self, *, user_id: str, devid: str, alarm_id: str) -> None:
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                "UPDATE box_alarms SET synced_at = ? WHERE alarm_id = ? AND user_id = ? AND devid = ?",
                (now_s, (alarm_id or "").strip(), user_id, devid),
            )

    def delete_alarm(self, *, user_id: str, devid: str, alarm_id: str) -> bool:
        self.db.assert_device_owner(devid, user_id)
        clean_aid = (alarm_id or "").strip()
        with self.db.transaction():
            cnt = self.db.execute(
                "DELETE FROM box_alarms WHERE alarm_id = ? AND user_id = ? AND devid = ?",
                (clean_aid, user_id, devid),
            )
        if cnt <= 0:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "alarm not found")
        self._emit({"kind": "portal.box.alarm_deleted", "user_id": user_id, "devid": devid, "alarm_id": clean_aid})
        return True

    def list_timers(self, *, user_id: str, devid: str) -> list[dict[str, Any]]:
        self.db.assert_device_owner(devid, user_id)
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self.db.execute(
                """
                UPDATE box_timers
                SET status = 'fired'
                WHERE user_id = ? AND devid = ? AND status = 'armed' AND fire_at <= ?
                """,
                (user_id, devid, now_s),
            )
            rows = self.db.fetchall(
                """
                SELECT * FROM box_timers
                WHERE user_id = ? AND devid = ?
                ORDER BY created_at DESC
                """,
                (user_id, devid),
            )
        return [_serialize_timer(r) for r in rows]

    def create_timer(
        self,
        *,
        user_id: str,
        devid: str,
        duration_sec: int,
        label: str = "",
    ) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        if isinstance(duration_sec, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be an integer")
        try:
            dur = int(duration_sec)
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be an integer") from exc
        if dur < 1 or dur > 86400:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be 1..86400")
        lbl = _clean_label(label)
        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        fire_s = utc_now_iso(now_dt + timedelta(seconds=dur))
        timer_id = str(uuid.uuid4())
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO box_timers (
                    timer_id, user_id, devid, duration_sec, fire_at, label, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'armed', ?)
                """,
                (timer_id, user_id, devid, dur, fire_s, lbl, now_s),
            )
            row = self.db.fetchone("SELECT * FROM box_timers WHERE timer_id = ?", (timer_id,))
        assert row is not None
        self._emit({"kind": "portal.box.timer_created", "user_id": user_id, "devid": devid, "timer_id": timer_id})
        return _serialize_timer(row)

    def cancel_timer(self, *, user_id: str, devid: str, timer_id: str) -> dict[str, Any]:
        self.db.assert_device_owner(devid, user_id)
        clean_tid = (timer_id or "").strip()
        with self.db.transaction():
            cnt = self.db.execute(
                """
                UPDATE box_timers
                SET status = 'cancelled'
                WHERE timer_id = ? AND user_id = ? AND devid = ?
                """,
                (clean_tid, user_id, devid),
            )
            row = self.db.fetchone("SELECT * FROM box_timers WHERE timer_id = ?", (clean_tid,))
        if cnt <= 0 or row is None:
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "timer not found")
        self._emit({"kind": "portal.box.timer_cancelled", "user_id": user_id, "devid": devid, "timer_id": clean_tid})
        return _serialize_timer(row)
