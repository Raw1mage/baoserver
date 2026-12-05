"""Portal authentication, user lifecycle, invite codes, and owner governance (A52)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any, Callable
import uuid

from baoserver.portal.auth_hash import (  # noqa: F401
    MAX_PASSWORD_LEN,
    MIN_PASSWORD_LEN,
    SCRYPT_DKLEN,
    SCRYPT_LN,
    SCRYPT_P,
    SCRYPT_R,
    SlidingWindowRateLimiter,
    USERNAME_RX,
    _DUMMY_SALT,
    _b64dec,
    _b64enc,
    equalize_unknown_login_timing,
    hash_password,
    scrub_remote as _scrub_remote,
    username_hash as _username_hash,
    validate_password_strength,
    validate_username,
    verify_password,
)
from baoserver.portal.db import (
    PortalAuthError,
    PortalConflictError,
    PortalDatabase,
    PortalForbiddenError,
    PortalNotFoundError,
    PortalRateLimitError,
    PortalValidationError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)


@dataclass(frozen=True)
class UserRecord:
    user_id: str
    username: str
    role: str
    created_at: str
    ytlite_entitled: bool = True


def _row_to_user(row: dict[str, Any]) -> UserRecord:
    return UserRecord(
        user_id=row["user_id"],
        username=row["username"],
        role=row["role"],
        created_at=row["created_at"],
        ytlite_entitled=bool(row.get("ytlite_entitled", 1)),
    )


class AuthService:
    """User account lifecycle, credential verification, and login rate limiting."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        default_ytlite_entitled: bool = True,
        login_limiter: SlidingWindowRateLimiter | None = None,
        ip_limiter: SlidingWindowRateLimiter | None = None,
        register_limiter: SlidingWindowRateLimiter | None = None,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.default_ytlite_entitled = bool(default_ytlite_entitled)
        self.login_limiter = login_limiter or SlidingWindowRateLimiter(max_attempts=5, window_s=300.0)
        self.ip_limiter = ip_limiter or SlidingWindowRateLimiter(max_attempts=20, window_s=300.0)
        self.register_limiter = register_limiter or SlidingWindowRateLimiter(max_attempts=10, window_s=300.0)
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn

    def _now(self) -> datetime:
        dt = self._now_fn()
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
            except Exception:
                pass

    def user_count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM users WHERE disabled_at IS NULL", default=0) or 0)

    def create_user(
        self,
        username: str,
        password: str,
        *,
        role: str = "owner",
        host_quota_entitled: bool = False,
        ytlite_entitled: bool | None = None,
    ) -> UserRecord:
        del host_quota_entitled
        norm_user = validate_username(username)
        norm_role = (role or "owner").strip().lower()
        if norm_role not in ("owner", "member"):
            raise PortalValidationError("PORTAL_INVALID_ROLE", "role must be owner or member")
        yt_entitled = self.default_ytlite_entitled if ytlite_entitled is None else bool(ytlite_entitled)
        pw_hash, user_id, now = hash_password(password), str(uuid.uuid4()), utc_now_iso()
        with self.db.transaction():
            if self.db.fetchone("SELECT user_id FROM users WHERE username = ?", (norm_user,)) is not None:
                raise PortalValidationError("PORTAL_USERNAME_EXISTS", "username already exists")
            self.db.execute(
                """
                INSERT INTO users (
                    user_id, username, password_hash, role, host_quota_entitled, ytlite_entitled, created_at, disabled_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, NULL)
                """,
                (user_id, norm_user, pw_hash, norm_role, 1 if yt_entitled else 0, now),
            )
        return UserRecord(user_id=user_id, username=norm_user, role=norm_role, created_at=now, ytlite_entitled=yt_entitled)

    def reset_password(self, username: str, new_password: str) -> UserRecord:
        norm_user = validate_username(username)
        pw_hash, now = hash_password(new_password), utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone(
                "SELECT user_id, username, role, ytlite_entitled, created_at, disabled_at FROM users WHERE username = ?",
                (norm_user,),
            )
            if row is None or row.get("disabled_at") is not None:
                raise PortalAuthError("PORTAL_USER_NOT_FOUND", "active user not found")
            self.db.execute("UPDATE users SET password_hash = ? WHERE user_id = ?", (pw_hash, row["user_id"]))
            self.db.execute("UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now, row["user_id"]))
        return _row_to_user(row)

    def deactivate_user(self, username: str) -> None:
        norm_user, now = validate_username(username), utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone("SELECT user_id FROM users WHERE username = ?", (norm_user,))
            if row is None:
                raise PortalAuthError("PORTAL_USER_NOT_FOUND", "user not found")
            self.db.execute("UPDATE users SET disabled_at = ? WHERE user_id = ?", (now, row["user_id"]))
            self.db.execute("UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now, row["user_id"]))
            self.db.execute(
                "UPDATE portal_agents SET status = 'disabled', updated_at = ? WHERE user_id = ?",
                (now, row["user_id"]),
            )
            self.db.execute(
                """
                UPDATE agent_credentials SET revoked_at = ?
                WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM portal_agents WHERE user_id = ?)
                """,
                (now, row["user_id"]),
            )
            self.db.execute("DELETE FROM agent_voice_leases WHERE user_id = ?", (row["user_id"],))

    def login(self, username: str, password: str, *, remote_ip: str = "127.0.0.1") -> UserRecord:
        norm_user = (username or "").strip().lower()
        clean_ip = (remote_ip or "127.0.0.1").strip()
        pair_key, ip_key = f"{clean_ip}:{norm_user}", f"ip:{clean_ip}"
        subnet, u_hash = _scrub_remote(clean_ip), _username_hash(norm_user)
        try:
            self.ip_limiter.check(ip_key)
            self.login_limiter.check(pair_key)
        except PortalRateLimitError:
            self._emit({"kind": "portal.auth.login_failed", "username_hash": u_hash, "remote_subnet": subnet, "reason": "rate_limited"})
            raise

        row = (
            self.db.fetchone(
                "SELECT user_id, username, password_hash, role, ytlite_entitled, created_at, disabled_at FROM users WHERE username = ?",
                (norm_user,),
            )
            if USERNAME_RX.match(norm_user)
            else None
        )
        if row is None or row.get("disabled_at") is not None:
            equalize_unknown_login_timing(password)
            self.login_limiter.record_failure(pair_key)
            self.ip_limiter.record_failure(ip_key)
            self._emit({"kind": "portal.auth.login_failed", "username_hash": u_hash, "remote_subnet": subnet, "reason": "unknown_or_disabled"})
            raise PortalAuthError("PORTAL_AUTH_INVALID", "invalid username or password")

        if not verify_password(password, row["password_hash"]):
            self.login_limiter.record_failure(pair_key)
            self.ip_limiter.record_failure(ip_key)
            self._emit({"kind": "portal.auth.login_failed", "username_hash": u_hash, "remote_subnet": subnet, "reason": "bad_password"})
            raise PortalAuthError("PORTAL_AUTH_INVALID", "invalid username or password")

        self.login_limiter.reset(pair_key)
        self._emit({"kind": "portal.auth.login_ok", "username_hash": u_hash, "user_id": row["user_id"], "remote_subnet": subnet})
        return _row_to_user(row)

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        clean_id = (user_id or "").strip()
        if not clean_id:
            return None
        row = self.db.fetchone(
            "SELECT user_id, username, role, ytlite_entitled, created_at, disabled_at FROM users WHERE user_id = ? AND disabled_at IS NULL",
            (clean_id,),
        )
        return _row_to_user(row) if row is not None else None

    def get_user_by_username(self, username: str) -> UserRecord | None:
        norm_user = validate_username(username)
        row = self.db.fetchone(
            "SELECT user_id, username, role, ytlite_entitled, created_at, disabled_at FROM users WHERE username = ? AND disabled_at IS NULL",
            (norm_user,),
        )
        return _row_to_user(row) if row is not None else None

    @staticmethod
    def _hash_invite_code(raw_code: str) -> str:
        return hashlib.sha256((raw_code or "").strip().upper().encode("utf-8")).hexdigest()

    def _require_active_owner(self, actor_user_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT user_id, username, role, disabled_at FROM users WHERE user_id = ?", ((actor_user_id or "").strip(),))
        if row is None or row.get("disabled_at") is not None:
            raise PortalAuthError("PORTAL_USER_NOT_FOUND", "active user not found")
        if row.get("role") != "owner":
            raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for invite management")
        return row

    def create_invite(self, *, created_by_user_id: str, ttl_s: int = 7 * 86400, role: str = "member") -> dict[str, Any]:
        """Generate a single-use invite code (owner-only, member role locked by DD-8.3)."""
        self._require_active_owner(created_by_user_id)
        if (role or "member").strip().lower() != "member":
            raise PortalValidationError("PORTAL_INVALID_ROLE", "invite codes may only grant member role")
        eff_ttl = int(ttl_s)
        if eff_ttl < 60 or eff_ttl > 30 * 86400:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "invite ttl_s must be within 60..2592000")

        now_dt = self._now()
        now_s, expires_s = utc_now_iso(now_dt), utc_now_iso(now_dt + timedelta(seconds=eff_ttl))
        raw_code = f"BAO-{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}"
        code_hash, invite_id = self._hash_invite_code(raw_code), str(uuid.uuid4())
        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO invite_codes (
                    id, code_hash, created_by_user_id, role, expires_at, used_by_user_id, used_at, created_at
                ) VALUES (?, ?, ?, 'member', ?, NULL, NULL, ?)
                """,
                (invite_id, code_hash, created_by_user_id, expires_s, now_s),
            )
        self._emit({"kind": "portal.invite.created", "invite_id": invite_id, "created_by_user_id": created_by_user_id, "expires_at": expires_s})
        return {"invite_id": invite_id, "code": raw_code, "role": "member", "expires_at": expires_s, "created_at": now_s}

    def list_invites(self, *, actor_user_id: str) -> list[dict[str, Any]]:
        """List invite metadata (owner-only RBAC; never exposes raw codes or hashes)."""
        self._require_active_owner(actor_user_id)
        now_dt = self._now()
        rows = self.db.fetchall(
            """
            SELECT i.id, i.role, i.expires_at, i.used_by_user_id, i.used_at, i.created_at,
                   u.username AS used_by_username
            FROM invite_codes i LEFT JOIN users u ON u.user_id = i.used_by_user_id
            WHERE i.created_by_user_id = ? ORDER BY i.created_at DESC LIMIT 100
            """,
            (actor_user_id,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            exp_dt = parse_utc_iso(r.get("expires_at"))
            status = "used" if r.get("used_at") else ("expired" if (exp_dt is None or exp_dt <= now_dt) else "active")
            out.append({
                "invite_id": r["id"], "role": r["role"], "status": status, "expires_at": r["expires_at"],
                "used_at": r.get("used_at"), "used_by_username": r.get("used_by_username"), "created_at": r["created_at"],
            })
        return out

    def register_with_invite(
        self, *, invite_code: str, username: str, password: str, remote_ip: str = "127.0.0.1"
    ) -> UserRecord:
        """Consume a single-use invite atomically and register a member user."""
        clean_ip = (remote_ip or "127.0.0.1").strip()
        self.register_limiter.consume(f"reg_ip:{clean_ip}")
        clean_code = (invite_code or "").strip().upper()
        if not clean_code or len(clean_code) > 128:
            raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")
        norm_user, pw_hash, code_hash = validate_username(username), hash_password(password), self._hash_invite_code(clean_code)
        now_dt = self._now()
        now_s, user_id = utc_now_iso(now_dt), str(uuid.uuid4())
        with self.db.transaction():
            inv = self.db.fetchone("SELECT id, role, expires_at, used_at FROM invite_codes WHERE code_hash = ?", (code_hash,))
            exp_dt = parse_utc_iso(inv.get("expires_at")) if inv is not None else None
            if inv is None or inv.get("used_at") is not None or inv.get("role") != "member" or exp_dt is None or exp_dt <= now_dt:
                raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")
            if self.db.fetchone("SELECT user_id FROM users WHERE username = ?", (norm_user,)) is not None:
                raise PortalValidationError("PORTAL_USERNAME_EXISTS", "username already exists")
            self.db.execute(
                """
                INSERT INTO users (
                    user_id, username, password_hash, role, host_quota_entitled, ytlite_entitled, created_at, disabled_at
                ) VALUES (?, ?, ?, 'member', 0, ?, ?, NULL)
                """,
                (user_id, norm_user, pw_hash, 1 if self.default_ytlite_entitled else 0, now_s),
            )
            burned = self.db.execute(
                "UPDATE invite_codes SET used_by_user_id = ?, used_at = ? WHERE id = ? AND used_at IS NULL",
                (user_id, now_s, inv["id"]),
            )
            if burned != 1:
                raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")
        self._emit({
            "kind": "portal.auth.register_ok", "user_id": user_id, "role": "member",
            "ytlite_entitled": self.default_ytlite_entitled, "remote_subnet": _scrub_remote(clean_ip),
        })
        return UserRecord(user_id=user_id, username=norm_user, role="member", created_at=now_s, ytlite_entitled=self.default_ytlite_entitled)

    @staticmethod
    def _serialize_admin_user_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "user_id": row["user_id"], "username": row["username"], "role": row["role"],
            "ytlite_entitled": bool(row.get("ytlite_entitled", 1)), "disabled": row.get("disabled_at") is not None,
            "disabled_at": row.get("disabled_at"), "created_at": row["created_at"],
            "device_count": int(row.get("device_count") or 0),
        }

    def list_users(self, *, actor_user_id: str) -> list[dict[str, Any]]:
        """List all portal users with ytlite_entitled and active device counts (owner-only)."""
        self._require_active_owner(actor_user_id)
        rows = self.db.fetchall(
            """
            SELECT u.user_id, u.username, u.role, u.ytlite_entitled, u.created_at, u.disabled_at,
                   (SELECT COUNT(*) FROM devices d WHERE d.owner_user_id = u.user_id) AS device_count
            FROM users u ORDER BY CASE WHEN u.role = 'owner' THEN 0 ELSE 1 END, u.created_at ASC
            """
        )
        return [self._serialize_admin_user_row(r) for r in rows]

    def update_user_entitlements(
        self, *, actor_user_id: str, target_user_id: str, ytlite_entitled: bool | None = None, disabled: bool | None = None
    ) -> dict[str, Any]:
        """Update ytlite_entitled or disable/enable account with atomic session revocation."""
        self._require_active_owner(actor_user_id)
        clean_target = (target_user_id or "").strip()
        if not clean_target:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "target user_id required")
        for flag_name, flag_val in (("ytlite_entitled", ytlite_entitled), ("disabled", disabled)):
            if flag_val is not None and not isinstance(flag_val, bool):
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"{flag_name} must be a boolean")

        now_s, revoked_sessions = utc_now_iso(self._now()), 0
        with self.db.transaction():
            target = self.db.fetchone(
                "SELECT user_id, username, role, ytlite_entitled, created_at, disabled_at FROM users WHERE user_id = ?",
                (clean_target,),
            )
            if target is None:
                raise PortalNotFoundError("PORTAL_USER_NOT_FOUND", "user not found")
            if target["role"] == "owner" and disabled is True and target.get("disabled_at") is None:
                other_owners = int(
                    self.db.scalar("SELECT COUNT(*) FROM users WHERE role = 'owner' AND disabled_at IS NULL AND user_id != ?", (clean_target,), default=0) or 0
                )
                if other_owners <= 0:
                    raise PortalConflictError("PORTAL_LAST_OWNER_PROTECTED", "cannot disable the last remaining active owner")

            sets: list[str] = []
            params: list[Any] = []
            if ytlite_entitled is not None:
                sets.append("ytlite_entitled = ?")
                params.append(1 if ytlite_entitled else 0)
            if disabled is True:
                sets.append("disabled_at = ?")
                params.append(now_s)
            elif disabled is False:
                sets.append("disabled_at = NULL")
            if sets:
                params.append(clean_target)
                self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE user_id = ?", tuple(params))
            if disabled is True:
                revoked_sessions = self.db.execute("DELETE FROM sessions WHERE user_id = ?", (clean_target,))
                self.db.execute(
                    "UPDATE portal_agents SET status = 'disabled', updated_at = ? WHERE user_id = ?",
                    (now_s, clean_target),
                )
                self.db.execute(
                    """
                    UPDATE agent_credentials SET revoked_at = ?
                    WHERE revoked_at IS NULL AND agent_id IN (SELECT agent_id FROM portal_agents WHERE user_id = ?)
                    """,
                    (now_s, clean_target),
                )
                self.db.execute("DELETE FROM agent_voice_leases WHERE user_id = ?", (clean_target,))
            updated_row = self.db.fetchone(
                """
                SELECT u.user_id, u.username, u.role, u.ytlite_entitled, u.created_at, u.disabled_at,
                       (SELECT COUNT(*) FROM devices d WHERE d.owner_user_id = u.user_id) AS device_count
                FROM users u WHERE u.user_id = ?
                """,
                (clean_target,),
            )
        assert updated_row is not None
        out = self._serialize_admin_user_row(updated_row)
        self._emit({
            "kind": "portal.users.entitlement_updated", "actor_user_id": actor_user_id, "target_user_id": clean_target,
            "ytlite_entitled": out["ytlite_entitled"], "disabled": out["disabled"], "revoked_sessions": revoked_sessions,
        })
        return out

    def disable_user(self, *, actor_user_id: str, target_user_id: str) -> dict[str, Any]:
        """Disable target user and atomically delete active sessions while enforcing last-owner guard."""
        return self.update_user_entitlements(actor_user_id=actor_user_id, target_user_id=target_user_id, disabled=True)

    def verify_user_password(self, user_id: str, password: str) -> bool:
        """Constant-time password check for step-up re-authentication on an active user."""
        clean_id = (user_id or "").strip()
        if not clean_id or not password:
            return False
        row = self.db.fetchone(
            "SELECT password_hash, disabled_at FROM users WHERE user_id = ?",
            (clean_id,),
        )
        if row is None or row.get("disabled_at") is not None:
            return False
        return verify_password(password, row["password_hash"])
