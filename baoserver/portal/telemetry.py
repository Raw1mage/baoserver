"""Per-device telemetry tracking and dashboard snapshots (A4)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from typing import Any, Callable

from baoserver.portal.db import (
    PortalDatabase,
    PortalError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)
from baoserver.portal.devices import is_transfer_window_active

DEFAULT_ONLINE_WINDOW_S = 300.0
MAX_LATENCY_SAMPLES = 200


def _percentile(sorted_vals: list[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    if len(sorted_vals) == 1:
        return int(sorted_vals[0])
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return int(sorted_vals[lo])
    frac = rank - lo
    return int(round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac))


@dataclass(frozen=True)
class DeviceDashboardSnapshot:
    devid: str
    nickname: str
    online: bool
    companion_online: bool
    last_seen_at: str | None
    last_turn_at: str | None
    total_turns: int
    error_count: int
    last_error: str | None
    p50_ms: int
    p95_ms: int
    transfer_allowed_until: str | None = None
    transfer_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "devid": self.devid,
            "nickname": self.nickname,
            "online": self.online,
            "companion_online": self.companion_online,
            "last_seen_at": self.last_seen_at,
            "last_turn_at": self.last_turn_at,
            "total_turns": self.total_turns,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "transfer_allowed_until": self.transfer_allowed_until,
            "transfer_active": self.transfer_active,
        }


class DeviceTelemetry:
    """Aggregates per-device online status, last_turn_at, errors, and P50/P95 latency."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        online_window_s: float = DEFAULT_ONLINE_WINDOW_S,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.online_window_s = max(10.0, float(online_window_s))
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn

    def _now(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _emit_idor(self, user_id: str, devid: str, route: str) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.security.idor_blocked",
                        "user_id": user_id,
                        "target_devid": devid,
                        "route": route,
                    }
                )
            except Exception:
                pass

    def _ensure_rows_locked(self, devid: str, now_s: str) -> None:
        self.db.execute(
            """
            INSERT OR IGNORE INTO devices (devid, owner_user_id, nickname, legacy_mode, last_seen_at)
            VALUES (?, NULL, '', 0, ?)
            """,
            (devid, now_s),
        )
        self.db.execute(
            """
            INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
            VALUES (?, ?, 0, 0, '[]', ?)
            """,
            (devid, now_s, now_s),
        )

    def record_heartbeat(self, *, devid: str) -> None:
        """Update last_seen_at for device status without incrementing turn totals."""
        clean_devid = (devid or "").strip()
        if not clean_devid:
            return
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self._ensure_rows_locked(clean_devid, now_s)
            self.db.execute(
                "UPDATE devices SET last_seen_at = ? WHERE devid = ?",
                (now_s, clean_devid),
            )
            self.db.execute(
                "UPDATE device_telemetry SET last_seen_at = ?, updated_at = ? WHERE devid = ?",
                (now_s, now_s, clean_devid),
            )

    def record_turn_event(
        self,
        *,
        devid: str,
        total_ms: int = 0,
        is_error: bool = False,
        error_code: str | None = None,
    ) -> None:
        """Update per-device turn/error counts and rolling P50/P95 latency samples."""
        clean_devid = (devid or "").strip()
        if not clean_devid:
            return
        now_s = utc_now_iso(self._now())
        sample_ms = max(0, int(total_ms))
        with self.db.transaction():
            self._ensure_rows_locked(clean_devid, now_s)
            tel = self.db.fetchone(
                "SELECT total_turns, error_count, last_error, latencies_json FROM device_telemetry WHERE devid = ?",
                (clean_devid,),
            )
            try:
                latencies = json.loads((tel or {}).get("latencies_json") or "[]")
                if not isinstance(latencies, list):
                    latencies = []
            except Exception:
                latencies = []
            latencies = [max(0, int(x)) for x in latencies[-(MAX_LATENCY_SAMPLES - 1) :]]
            latencies.append(sample_ms)

            new_turns = int((tel or {}).get("total_turns") or 0) + 1
            new_errors = int((tel or {}).get("error_count") or 0) + (1 if is_error else 0)
            last_err = (str(error_code)[:120] if error_code else None) if is_error else (tel or {}).get("last_error")

            self.db.execute(
                "UPDATE devices SET last_seen_at = ?, last_turn_at = ? WHERE devid = ?",
                (now_s, now_s, clean_devid),
            )
            self.db.execute(
                """
                UPDATE device_telemetry
                SET last_seen_at = ?, last_turn_at = ?, total_turns = ?,
                    error_count = ?, last_error = ?, latencies_json = ?, updated_at = ?
                WHERE devid = ?
                """,
                (
                    now_s,
                    now_s,
                    new_turns,
                    new_errors,
                    last_err,
                    json.dumps(latencies),
                    now_s,
                    clean_devid,
                ),
            )

    def _row_to_snapshot(self, dev_row: dict[str, Any], tel_row: dict[str, Any] | None) -> DeviceDashboardSnapshot:
        now_dt = self._now()
        last_seen = dev_row.get("last_seen_at") or (tel_row or {}).get("last_seen_at")
        last_turn = dev_row.get("last_turn_at") or (tel_row or {}).get("last_turn_at")
        companion_online = bool(dev_row.get("companion_online"))
        online = companion_online
        seen_dt = parse_utc_iso(last_seen)
        if seen_dt is not None and (now_dt - seen_dt).total_seconds() <= self.online_window_s:
            online = True

        try:
            raw_lat = json.loads((tel_row or {}).get("latencies_json") or "[]")
            samples = sorted(max(0, int(x)) for x in raw_lat) if isinstance(raw_lat, list) else []
        except Exception:
            samples = []

        transfer_active = is_transfer_window_active(dev_row, now_dt)
        transfer_until = dev_row.get("transfer_allowed_until") if transfer_active else None

        return DeviceDashboardSnapshot(
            devid=dev_row["devid"],
            nickname=dev_row.get("nickname") or "",
            online=online,
            companion_online=companion_online,
            last_seen_at=last_seen,
            last_turn_at=last_turn,
            total_turns=int((tel_row or {}).get("total_turns") or 0),
            error_count=int((tel_row or {}).get("error_count") or 0),
            last_error=(tel_row or {}).get("last_error"),
            p50_ms=_percentile(samples, 50.0),
            p95_ms=_percentile(samples, 95.0),
            transfer_allowed_until=transfer_until,
            transfer_active=transfer_active,
        )

    def get_device_dashboard(self, *, user_id: str, devid: str) -> DeviceDashboardSnapshot:
        try:
            dev_row = self.db.assert_device_owner(devid, user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit_idor(user_id, devid, "/api/portal/devices/{devid}/status")
            raise
        tel_row = self.db.fetchone(
            """
            SELECT devid, last_seen_at, last_turn_at, total_turns, error_count, last_error, latencies_json
            FROM device_telemetry
            WHERE devid = ?
            """,
            (devid,),
        )
        return self._row_to_snapshot(dev_row, tel_row)

    def list_devices_dashboard(self, *, user_id: str) -> list[DeviceDashboardSnapshot]:
        rows = self.db.fetchall(
            """
            SELECT d.devid, d.owner_user_id, d.nickname, d.legacy_mode,
                   d.last_seen_at, d.last_turn_at, d.companion_online,
                   d.transfer_allowed_until, d.transfer_authorized_by,
                   t.total_turns, t.error_count, t.last_error, t.latencies_json
            FROM devices d
            LEFT JOIN device_telemetry t ON t.devid = d.devid
            WHERE d.owner_user_id = ?
            ORDER BY d.devid ASC
            """,
            (user_id,),
        )
        return [self._row_to_snapshot(r, r) for r in rows]


def get_device_dashboard(db: PortalDatabase, *, user_id: str, devid: str) -> dict[str, Any]:
    """Convenience export returning serialized dashboard dict for user_id/devid."""
    return DeviceTelemetry(db).get_device_dashboard(user_id=user_id, devid=devid).to_dict()
