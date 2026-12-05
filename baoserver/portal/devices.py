"""Multi-tenant hardware speaker registry (A2): replaces global DEVICE_ID='bao-01'."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable, Mapping

from baoserver.core.config import BaoConfig
from baoserver.portal.auth import UserRecord
from baoserver.portal.db import (
    PortalConflictError,
    PortalDatabase,
    PortalError,
    PortalValidationError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)

DEVICE_ID_RX = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
TRANSFER_WINDOW_MIN_S = 60
TRANSFER_WINDOW_DEFAULT_S = 600
TRANSFER_WINDOW_MAX_S = 900

_DEVICE_COLS = (
    "devid, owner_user_id, nickname, legacy_mode, last_seen_at, "
    "last_turn_at, companion_online, bound_at, transfer_allowed_until, transfer_authorized_by"
)


def is_transfer_window_active(row: Mapping[str, Any] | None, now_dt: datetime) -> bool:
    """Return True iff the owned device currently has an unexpired owner-authorized transfer window."""
    if not row:
        return False
    owner_id = row.get("owner_user_id")
    auth_by = row.get("transfer_authorized_by")
    if not owner_id or not auth_by or auth_by != owner_id:
        return False
    until_dt = parse_utc_iso(row.get("transfer_allowed_until"))
    return until_dt is not None and until_dt > now_dt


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
    transfer_allowed_until: str | None = None
    transfer_authorized_by: str | None = None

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
            transfer_allowed_until=row.get("transfer_allowed_until"),
            transfer_authorized_by=row.get("transfer_authorized_by"),
        )


class DeviceRegistry:
    """Multi-tenant 1-user -> N-speakers registry keyed by hardware devid."""

    def __init__(
        self,
        db: PortalDatabase,
        cfg: BaoConfig,
        *,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.cfg = cfg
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

    def _emit_idor(self, user_id: str, devid: str, route: str) -> None:
        self._emit(
            {
                "kind": "portal.security.idor_blocked",
                "user_id": user_id,
                "target_devid": devid,
                "route": route,
            }
        )

    def _assert_owner(self, devid: str, actor_user_id: str, route: str) -> dict[str, Any]:
        try:
            return self.db.assert_device_owner(devid, actor_user_id)
        except PortalError as exc:
            if exc.code == "PORTAL_TENANT_FORBIDDEN":
                self._emit_idor(actor_user_id, devid, route)
            raise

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
            f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
            (cleaned,),
        )
        return DeviceRecord.from_row(row) if row is not None else None

    def list_user_devices(self, user_id: str) -> list[DeviceRecord]:
        """Return all speakers owned strictly by user_id (1 user -> N speakers)."""
        rows = self.db.fetchall(
            f"""
            SELECT {_DEVICE_COLS}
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
            SELECT u.user_id, u.username, u.role, u.ytlite_entitled, u.created_at, u.disabled_at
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
            created_at=row["created_at"],
            ytlite_entitled=bool(row.get("ytlite_entitled", 1)),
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
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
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
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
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
                SET owner_user_id = ?, legacy_mode = 0, bound_at = ?,
                    transfer_allowed_until = NULL, transfer_authorized_by = NULL
                WHERE devid = ? AND owner_user_id IS NULL
                """,
                (user_id, now_s, cleaned),
            )
            if updated != 1:
                raise PortalConflictError("PAIR_DEVICE_ALREADY_OWNED", "device is already owned by another account")
            row = self.db.fetchone(
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
                (cleaned,),
            )
        assert row is not None
        return DeviceRecord.from_row(row)

    def open_transfer_window(
        self,
        devid: str,
        *,
        actor_user_id: str,
        ttl_s: int = TRANSFER_WINDOW_DEFAULT_S,
    ) -> DeviceRecord:
        """Open a time-limited in-place transfer window without unbinding the current owner."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        if isinstance(ttl_s, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "ttl_s must be an integer")
        try:
            eff_ttl = max(TRANSFER_WINDOW_MIN_S, min(TRANSFER_WINDOW_MAX_S, int(ttl_s)))
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "ttl_s must be an integer") from exc

        now_dt = self._now()
        until_s = utc_now_iso(now_dt + timedelta(seconds=eff_ttl))
        with self.db.transaction():
            self._assert_owner(cleaned, actor_user_id, "/api/portal/devices/{devid}/transfer-window")
            self.db.execute(
                """
                UPDATE devices
                SET transfer_allowed_until = ?, transfer_authorized_by = ?
                WHERE devid = ? AND owner_user_id = ?
                """,
                (until_s, actor_user_id, cleaned, actor_user_id),
            )
            row = self.db.fetchone(
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
                (cleaned,),
            )
        self._emit(
            {
                "kind": "portal.device.transfer_opened",
                "devid": cleaned,
                "actor_user_id": actor_user_id,
                "transfer_allowed_until": until_s,
                "ttl_s": eff_ttl,
            }
        )
        assert row is not None
        return DeviceRecord.from_row(row)

    def cancel_transfer_window(self, devid: str, *, actor_user_id: str) -> DeviceRecord:
        """Close the in-place transfer window and invalidate unconsumed pairing codes for devid."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self._assert_owner(cleaned, actor_user_id, "/api/portal/devices/{devid}/transfer-window")
            self.db.execute(
                """
                UPDATE devices
                SET transfer_allowed_until = NULL, transfer_authorized_by = NULL
                WHERE devid = ? AND owner_user_id = ?
                """,
                (cleaned, actor_user_id),
            )
            self.db.execute(
                """
                UPDATE pairing_codes
                SET claimed_at = ?
                WHERE devid = ? AND claimed_at IS NULL
                """,
                (now_s, cleaned),
            )
            row = self.db.fetchone(
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
                (cleaned,),
            )
        self._emit(
            {
                "kind": "portal.device.transfer_cancelled",
                "devid": cleaned,
                "actor_user_id": actor_user_id,
            }
        )
        assert row is not None
        return DeviceRecord.from_row(row)

    def unbind_device(self, devid: str, *, actor_user_id: str) -> DeviceRecord:
        """Unbind a speaker owned by actor_user_id so it can be re-paired."""
        cleaned = clean_devid(devid)
        if not cleaned:
            raise PortalValidationError("PORTAL_INVALID_DEVID", "invalid device id")
        now_s = utc_now_iso(self._now())
        with self.db.transaction():
            self._assert_owner(cleaned, actor_user_id, "/api/portal/devices/{devid}/unbind")
            self.db.execute(
                """
                UPDATE devices
                SET owner_user_id = NULL, legacy_mode = 0, bound_at = NULL,
                    transfer_allowed_until = NULL, transfer_authorized_by = NULL
                WHERE devid = ? AND owner_user_id = ?
                """,
                (cleaned, actor_user_id),
            )
            self.db.execute(
                """
                UPDATE pairing_codes
                SET claimed_at = ?
                WHERE devid = ? AND claimed_at IS NULL
                """,
                (now_s, cleaned),
            )
            self.db.execute(
                """
                UPDATE device_settings
                SET llm_slot_id = NULL, tts_slot_id = NULL, tts_provider = 'sherpa_local', updated_at = ?
                WHERE devid = ?
                """,
                (now_s, cleaned),
            )
            self.db.execute("DELETE FROM agent_voice_leases WHERE devid = ?", (cleaned,))
            self.db.execute(
                """
                UPDATE agent_credentials SET revoked_at = ?
                WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM agent_device_bindings WHERE devid = ?)
                """,
                (now_s, cleaned),
            )
            self.db.execute("DELETE FROM agent_device_bindings WHERE devid = ?", (cleaned,))
            row = self.db.fetchone(
                f"SELECT {_DEVICE_COLS} FROM devices WHERE devid = ?",
                (cleaned,),
            )
        self._emit(
            {
                "kind": "portal.device.unbound",
                "devid": cleaned,
                "actor_user_id": actor_user_id,
            }
        )
        assert row is not None
        return DeviceRecord.from_row(row)
