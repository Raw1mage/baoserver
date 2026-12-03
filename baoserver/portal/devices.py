"""Multi-tenant hardware speaker registry (A2): replaces global DEVICE_ID='bao-01'."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import UserRecord
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalError,
    PortalValidationError,
    utc_now_iso,
)

DEVICE_ID_RX = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def clean_devid(raw: Any) -> str | None:
    """Validate and normalize a hardware speaker device ID."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or not DEVICE_ID_RX.match(s):
        return None
    return s


@dataclass(frozen=True)
class DeviceRecord:
    devid: str
    owner_user_id: str | None
    nickname: str
    legacy_mode: bool
    last_seen_at: str | None
    last_turn_at: str | None
    companion_online: bool
    bound_at: str | None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "DeviceRecord":
        return cls(
            devid=row["devid"],
            owner_user_id=row.get("owner_user_id"),
            nickname=row.get("nickname") or "",
            legacy_mode=bool(row.get("legacy_mode")),
            last_seen_at=row.get("last_seen_at"),
            last_turn_at=row.get("last_turn_at"),
            companion_online=bool(row.get("companion_online")),
            bound_at=row.get("bound_at"),
        )


class DeviceRegistry:
    """Multi-tenant 1-user -> N-speakers registry keyed by hardware devid."""

    def __init__(
        self,
        db: PortalDatabase,
        cfg: BaoConfig,
        *,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
        self._log_fn = log_fn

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

    def _find_legacy_owner_id(self) -> str | None:
        row = self.db.fetchone(
            """
            SELECT user_id
            FROM users
            WHERE disabled_at IS NULL AND role = 'owner'
            ORDER BY created_at ASC
            LIMIT 1
            """
        )
        return row["user_id"] if row else None

    def owner_count(self) -> int:
        val = self.db.scalar(
            "SELECT COUNT(*) FROM users WHERE disabled_at IS NULL AND role = 'owner'",
            default=0,
        )
        return int(val or 0)

    def resolve(self, devid: str) -> DeviceRecord | None:
        """Look up a registered hardware speaker by devid."""
        cleaned = clean_devid(devid)
        if not cleaned:
            return None
        row = self.db.fetchone(
            """
            SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
            FROM devices
            WHERE devid = ?
            """,
            (cleaned,),
        )
        return DeviceRecord.from_row(row) if row is not None else None

    def list_user_devices(self, user_id: str) -> list[DeviceRecord]:
        """Return all speakers owned strictly by user_id (1 user -> N speakers)."""
        rows = self.db.fetchall(
            """
            SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
            FROM devices
            WHERE owner_user_id = ?
            ORDER BY COALESCE(bound_at, '') ASC, devid ASC
            """,
            (user_id,),
        )
        return [DeviceRecord.from_row(r) for r in rows]

    def get_owner(self, devid: str) -> UserRecord | None:
        """Return active owning UserRecord for devid, or None if unbound/disabled."""
        cleaned = clean_devid(devid)
        if not cleaned:
            return None
        row = self.db.fetchone(
            """
            SELECT u.user_id, u.username, u.role, u.host_quota_entitled, u.created_at, u.disabled_at
            FROM devices d
            JOIN users u ON u.user_id = d.owner_user_id
            WHERE d.devid = ? AND u.disabled_at IS NULL
            """,
            (cleaned,),
        )
        if row is None:
            return None
        return UserRecord(
            user_id=row["user_id"],
            username=row["username"],
            role=row["role"],
            host_quota_entitled=bool(row["host_quota_entitled"]),
            created_at=row["created_at"],
        )

    def register_or_touch(
        self,
        devid: str,
        *,
        owner_user_id: str | None = None,
        legacy_single_device: bool | None = None,
        touch_turn: bool = False,
    ) -> DeviceRecord:
        """Ensure device (+ telemetry row) exists; auto-bind ONLY when legacy_single_device is True."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        legacy_mode = (
            self.cfg.portal.legacy_single_device
            if legacy_single_device is None
            else bool(legacy_single_device)
        )
        now_s = utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
            eff_owner = owner_user_id
            if eff_owner is None and legacy_mode:
                eff_owner = self._find_legacy_owner_id()

            if row is None:
                self.db.execute(
                    """
                    INSERT INTO devices (
                        devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, bound_at
                    )
                    VALUES (?, ?, '', ?, ?, ?, ?)
                    """,
                    (
                        cleaned,
                        eff_owner,
                        1 if (legacy_mode and eff_owner is not None) else 0,
                        now_s,
                        now_s if touch_turn else None,
                        now_s if eff_owner is not None else None,
                    ),
                )
            elif row.get("owner_user_id") is None and eff_owner is not None and legacy_mode:
                self.db.execute(
                    """
                    UPDATE devices
                    SET owner_user_id = ?, legacy_mode = 1, bound_at = COALESCE(bound_at, ?),
                        last_seen_at = ?, last_turn_at = COALESCE(?, last_turn_at)
                    WHERE devid = ? AND owner_user_id IS NULL
                    """,
                    (eff_owner, now_s, now_s, now_s if touch_turn else None, cleaned),
                )
            else:
                self.db.execute(
                    """
                    UPDATE devices
                    SET last_seen_at = ?, last_turn_at = COALESCE(?, last_turn_at)
                    WHERE devid = ?
                    """,
                    (now_s, now_s if touch_turn else None, cleaned),
                )

            self.db.execute(
                """
                INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
                VALUES (?, ?, 0, 0, '[]', ?)
                """,
                (cleaned, now_s, now_s),
            )
            final_row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
        assert final_row is not None
        return DeviceRecord.from_row(final_row)

    def bind_device(self, devid: str, *, user_id: str) -> DeviceRecord:
        """Bind an unbound device exclusively to user_id inside BEGIN IMMEDIATE."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        now_s = utc_now_iso()
        with self.db.transaction():
            self.db.execute(
                """
                INSERT OR IGNORE INTO devices (devid, owner_user_id, nickname, legacy_mode, last_seen_at)
                VALUES (?, NULL, '', 0, ?)
                """,
                (cleaned, now_s),
            )
            self.db.execute(
                """
                INSERT OR IGNORE INTO device_telemetry (devid, last_seen_at, total_turns, error_count, latencies_json, updated_at)
                VALUES (?, ?, 0, 0, '[]', ?)
                """,
                (cleaned, now_s, now_s),
            )
            updated = self.db.execute(
                """
                UPDATE devices
                SET owner_user_id = ?, legacy_mode = 0, bound_at = ?
                WHERE devid = ? AND owner_user_id IS NULL
                """,
                (user_id, now_s, cleaned),
            )
            if updated != 1:
                raise PortalConflictError("PAIR_DEVICE_ALREADY_OWNED", "device is already owned by another account")
            row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
        assert row is not None
        return DeviceRecord.from_row(row)

    def unbind_device(self, devid: str, *, actor_user_id: str) -> DeviceRecord:
        """Unbind a speaker owned by actor_user_id so it can be re-paired."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        with self.db.transaction():
            try:
                self.db.assert_device_owner(cleaned, actor_user_id)
            except PortalError as exc:
                if exc.code == "PORTAL_TENANT_FORBIDDEN":
                    self._emit_idor(actor_user_id, cleaned, "/api/portal/devices/{devid}/unbind")
                raise
            self.db.execute(
                """
                UPDATE devices
                SET owner_user_id = NULL, legacy_mode = 0, bound_at = NULL
                WHERE devid = ? AND owner_user_id = ?
                """,
                (cleaned, actor_user_id),
            )
            row = self.db.fetchone(
                """
                SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at, last_turn_at, companion_online, bound_at
                FROM devices
                WHERE devid = ?
                """,
                (cleaned,),
            )
        if self._log_fn is not None:
            try:
                self._log_fn(
                    {
                        "kind": "portal.device.unbound",
                        "devid": cleaned,
                        "actor_user_id": actor_user_id,
                    }
                )
            except Exception:
                pass
        assert row is not None
        return DeviceRecord.from_row(row)
