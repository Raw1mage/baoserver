"""Portal authentication, scrypt password hashing, and sliding-window rate limiting (A1)."""
from __future__ import annotations

import base64
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Any, Callable
import uuid

from baoserver.portal.db import (
    PortalAuthError,
    PortalDatabase,
    PortalForbiddenError,
    PortalRateLimitError,
    PortalValidationError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)

USERNAME_RX = re.compile(r"^[a-z0-9_.-]{3,64}$")
SCRYPT_LN = 14  # N = 2**14 = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256

# Precomputed dummy digest parameters to keep unknown-username login latency uniform.
_DUMMY_SALT = b"baoserver-dummy-salt-16b"[:16]


def _b64enc(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii").rstrip("=")


def _b64dec(text: str) -> bytes:
    pad = (-len(text)) % 4
    return base64.b64decode((text + ("=" * pad)).encode("ascii"), validate=True)


def validate_username(username: str) -> str:
    """Normalize and validate login username against allow-list."""
    norm = (username or "").strip().lower()
    if not USERNAME_RX.match(norm):
        raise PortalValidationError(
            "PORTAL_INVALID_USERNAME",
            "username must be 3..64 chars matching [a-z0-9_.-]",
        )
    return norm


def validate_password_strength(password: str) -> str:
    """Enforce password length bounds while allowing arbitrary Unicode/special characters."""
    if not isinstance(password, str):
        raise PortalValidationError("PORTAL_WEAK_PASSWORD", "password must be a string")
    if len(password) < MIN_PASSWORD_LEN:
        raise PortalValidationError(
            "PORTAL_WEAK_PASSWORD",
            f"password must be at least {MIN_PASSWORD_LEN} characters",
        )
    if len(password) > MAX_PASSWORD_LEN:
        raise PortalValidationError(
            "PORTAL_WEAK_PASSWORD",
            f"password must not exceed {MAX_PASSWORD_LEN} characters",
        )
    # TODO(security): Optional offline/HIBP leaked-password screening can be added in Phase 2 public deployment.
    return password


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Hash a validated password using stdlib scrypt and per-user CSPRNG salt."""
    validate_password_strength(password)
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    if len(raw_salt) < 16:
        raise ValueError("password salt must be at least 16 bytes")
    n = 1 << SCRYPT_LN
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=n,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f"$scrypt$ln={SCRYPT_LN},r={SCRYPT_R},p={SCRYPT_P}${_b64enc(raw_salt)}${_b64enc(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored PHC scrypt hash in constant time."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    if not password or len(password) > MAX_PASSWORD_LEN:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 5 or parts[0] != "" or parts[1] != "scrypt":
        return False
    try:
        param_map: dict[str, int] = {}
        for item in parts[2].split(","):
            k, _, v = item.partition("=")
            param_map[k] = int(v)
        ln = param_map["ln"]
        r = param_map["r"]
        p = param_map["p"]
        if not (10 <= ln <= 20 and 1 <= r <= 32 and 1 <= p <= 8):
            return False
        raw_salt = _b64dec(parts[3])
        expected = _b64dec(parts[4])
        if len(raw_salt) < 8 or not expected:
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=raw_salt,
            n=1 << ln,
            r=r,
            p=p,
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_s: float = 300.0,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_s = max(1.0, float(window_s))
        self._now_fn = now_fn or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _prune_locked(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self.window_s
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check(self, key: str) -> None:
        """Raise PortalRateLimitError if key reached max_attempts within window_s."""
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return
            self._prune_locked(bucket, now)
            if not bucket:
                self._buckets.pop(key, None)
                return
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, int(bucket[0] + self.window_s - now) + 1)
                raise PortalRateLimitError(
                    "PORTAL_RATE_LIMITED",
                    "too many failed attempts; please wait before retrying",
                    retry_after=retry_after,
                )

    def consume(self, key: str, *, error_code: str = "PORTAL_RATE_LIMITED") -> None:
        """Record an event and raise PortalRateLimitError if already over threshold."""
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets[key]
            self._prune_locked(bucket, now)
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, int(bucket[0] + self.window_s - now) + 1)
                raise PortalRateLimitError(
                    error_code,
                    "rate limit exceeded",
                    retry_after=retry_after,
                )
            bucket.append(now)

    def record_failure(self, key: str) -> None:
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets[key]
            self._prune_locked(bucket, now)
            bucket.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


@dataclass(frozen=True)
class UserRecord:
    user_id: str
    username: str
    role: str
    host_quota_entitled: bool
    created_at: str


def _scrub_remote(remote_ip: str) -> str:
    ip = (remote_ip or "").strip()
    if "." in ip:
        parts = ip.split(".")
        if len(parts) == 4:
            return ".".join(parts[:3]) + ".0/24"
    if ":" in ip:
        return ip.split(":")[0] + "::/64"
    return "unknown"


def _username_hash(username: str) -> str:
    return hashlib.sha256((username or "").encode("utf-8")).hexdigest()[:12]


class AuthService:
    """User account lifecycle, credential verification, and login rate limiting."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        login_limiter: SlidingWindowRateLimiter | None = None,
        ip_limiter: SlidingWindowRateLimiter | None = None,
        register_limiter: SlidingWindowRateLimiter | None = None,
        now_fn: Callable[[], datetime] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self.login_limiter = login_limiter or SlidingWindowRateLimiter(max_attempts=5, window_s=300.0)
        self.ip_limiter = ip_limiter or SlidingWindowRateLimiter(max_attempts=20, window_s=300.0)
        self.register_limiter = register_limiter or SlidingWindowRateLimiter(max_attempts=10, window_s=300.0)
        self._now_fn = now_fn or utc_now
        self._log_fn = log_fn
        # TODO(security): Integrate OAuth2/OIDC and optional MFA in Phase 2 public deployment (design DD-7/DD-8).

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

    def user_count(self) -> int:
        val = self.db.scalar("SELECT COUNT(*) FROM users WHERE disabled_at IS NULL", default=0)
        return int(val or 0)

    def create_user(
        self,
        username: str,
        password: str,
        *,
        role: str = "owner",
        host_quota_entitled: bool = False,
    ) -> UserRecord:
        norm_user = validate_username(username)
        norm_role = (role or "owner").strip().lower()
        if norm_role not in ("owner", "member"):
            raise PortalValidationError("PORTAL_INVALID_ROLE", "role must be owner or member")
        pw_hash = hash_password(password)
        user_id = str(uuid.uuid4())
        now = utc_now_iso()
        with self.db.transaction():
            existing = self.db.fetchone(
                "SELECT user_id FROM users WHERE username = ?",
                (norm_user,),
            )
            if existing is not None:
                raise PortalValidationError("PORTAL_USERNAME_EXISTS", "username already exists")
            self.db.execute(
                """
                INSERT INTO users (user_id, username, password_hash, role, host_quota_entitled, created_at, disabled_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (user_id, norm_user, pw_hash, norm_role, 1 if host_quota_entitled else 0, now),
            )
        return UserRecord(
            user_id=user_id,
            username=norm_user,
            role=norm_role,
            host_quota_entitled=bool(host_quota_entitled),
            created_at=now,
        )

    def reset_password(self, username: str, new_password: str) -> UserRecord:
        norm_user = validate_username(username)
        pw_hash = hash_password(new_password)
        now = utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone(
                """
                SELECT user_id, username, role, host_quota_entitled, created_at, disabled_at
                FROM users
                WHERE username = ?
                """,
                (norm_user,),
            )
            if row is None or row.get("disabled_at") is not None:
                raise PortalAuthError("PORTAL_USER_NOT_FOUND", "active user not found")
            self.db.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = ?",
                (pw_hash, row["user_id"]),
            )
            self.db.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, row["user_id"]),
            )
        return UserRecord(
            user_id=row["user_id"],
            username=row["username"],
            role=row["role"],
            host_quota_entitled=bool(row["host_quota_entitled"]),
            created_at=row["created_at"],
        )

    def deactivate_user(self, username: str) -> None:
        norm_user = validate_username(username)
        now = utc_now_iso()
        with self.db.transaction():
            row = self.db.fetchone("SELECT user_id FROM users WHERE username = ?", (norm_user,))
            if row is None:
                raise PortalAuthError("PORTAL_USER_NOT_FOUND", "user not found")
            self.db.execute("UPDATE users SET disabled_at = ? WHERE user_id = ?", (now, row["user_id"]))
            self.db.execute(
                "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, row["user_id"]),
            )

    def login(self, username: str, password: str, *, remote_ip: str = "127.0.0.1") -> UserRecord:
        norm_user = (username or "").strip().lower()
        clean_ip = (remote_ip or "127.0.0.1").strip()
        pair_key = f"{clean_ip}:{norm_user}"
        ip_key = f"ip:{clean_ip}"
        subnet = _scrub_remote(clean_ip)
        u_hash = _username_hash(norm_user)

        try:
            self.ip_limiter.check(ip_key)
            self.login_limiter.check(pair_key)
        except PortalRateLimitError as exc:
            self._emit(
                {
                    "kind": "portal.auth.login_failed",
                    "username_hash": u_hash,
                    "remote_subnet": subnet,
                    "reason": "rate_limited",
                }
            )
            raise exc

        row = None
        if USERNAME_RX.match(norm_user):
            row = self.db.fetchone(
                """
                SELECT user_id, username, password_hash, role, host_quota_entitled, created_at, disabled_at
                FROM users
                WHERE username = ?
                """,
                (norm_user,),
            )

        if row is None or row.get("disabled_at") is not None:
            # Equalize timing side-channel when user is unknown or disabled.
            hashlib.scrypt(
                (password or "").encode("utf-8")[:MAX_PASSWORD_LEN],
                salt=_DUMMY_SALT,
                n=1 << SCRYPT_LN,
                r=SCRYPT_R,
                p=SCRYPT_P,
                dklen=SCRYPT_DKLEN,
            )
            self.login_limiter.record_failure(pair_key)
            self.ip_limiter.record_failure(ip_key)
            self._emit(
                {
                    "kind": "portal.auth.login_failed",
                    "username_hash": u_hash,
                    "remote_subnet": subnet,
                    "reason": "unknown_or_disabled",
                }
            )
            raise PortalAuthError("PORTAL_AUTH_INVALID", "invalid username or password")

        if not verify_password(password, row["password_hash"]):
            self.login_limiter.record_failure(pair_key)
            self.ip_limiter.record_failure(ip_key)
            self._emit(
                {
                    "kind": "portal.auth.login_failed",
                    "username_hash": u_hash,
                    "remote_subnet": subnet,
                    "reason": "bad_password",
                }
            )
            raise PortalAuthError("PORTAL_AUTH_INVALID", "invalid username or password")

        self.login_limiter.reset(pair_key)
        self._emit(
            {
                "kind": "portal.auth.login_ok",
                "username_hash": u_hash,
                "user_id": row["user_id"],
                "remote_subnet": subnet,
            }
        )
        return UserRecord(
            user_id=row["user_id"],
            username=row["username"],
            role=row["role"],
            host_quota_entitled=bool(row["host_quota_entitled"]),
            created_at=row["created_at"],
        )

    def get_user_by_id(self, user_id: str) -> UserRecord | None:
        clean_id = (user_id or "").strip()
        if not clean_id:
            return None
        row = self.db.fetchone(
            """
            SELECT user_id, username, role, host_quota_entitled, created_at, disabled_at
            FROM users
            WHERE user_id = ? AND disabled_at IS NULL
            """,
            (clean_id,),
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

    def get_user_by_username(self, username: str) -> UserRecord | None:
        norm_user = validate_username(username)
        row = self.db.fetchone(
            """
            SELECT user_id, username, role, host_quota_entitled, created_at, disabled_at
            FROM users
            WHERE username = ? AND disabled_at IS NULL
            """,
            (norm_user,),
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

    @staticmethod
    def _hash_invite_code(raw_code: str) -> str:
        clean = (raw_code or "").strip().upper()
        return hashlib.sha256(clean.encode("utf-8")).hexdigest()

    def _require_active_owner(self, actor_user_id: str) -> dict[str, Any]:
        clean_id = (actor_user_id or "").strip()
        row = self.db.fetchone(
            "SELECT user_id, username, role, disabled_at FROM users WHERE user_id = ?",
            (clean_id,),
        )
        if row is None or row.get("disabled_at") is not None:
            raise PortalAuthError("PORTAL_USER_NOT_FOUND", "active user not found")
        if row.get("role") != "owner":
            raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for invite management")
        return row

    def create_invite(
        self,
        *,
        created_by_user_id: str,
        ttl_s: int = 7 * 86400,
        role: str = "member",
    ) -> dict[str, Any]:
        """Generate a single-use invite code (owner-only, member role locked by DD-8.3)."""
        self._require_active_owner(created_by_user_id)
        norm_role = (role or "member").strip().lower()
        if norm_role != "member":
            raise PortalValidationError("PORTAL_INVALID_ROLE", "invite codes may only grant member role")
        eff_ttl = int(ttl_s)
        if eff_ttl < 60 or eff_ttl > 30 * 86400:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "invite ttl_s must be within 60..2592000")

        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        expires_s = utc_now_iso(now_dt + timedelta(seconds=eff_ttl))
        raw_code = f"BAO-{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}"
        code_hash = self._hash_invite_code(raw_code)
        invite_id = str(uuid.uuid4())

        with self.db.transaction():
            self.db.execute(
                """
                INSERT INTO invite_codes (
                    id, code_hash, created_by_user_id, role, expires_at, used_by_user_id, used_at, created_at
                )
                VALUES (?, ?, ?, 'member', ?, NULL, NULL, ?)
                """,
                (invite_id, code_hash, created_by_user_id, expires_s, now_s),
            )
        self._emit(
            {
                "kind": "portal.invite.created",
                "invite_id": invite_id,
                "created_by_user_id": created_by_user_id,
                "expires_at": expires_s,
            }
        )
        return {
            "invite_id": invite_id,
            "code": raw_code,
            "role": "member",
            "expires_at": expires_s,
            "created_at": now_s,
        }

    def list_invites(self, *, actor_user_id: str) -> list[dict[str, Any]]:
        """List invite metadata (owner-only RBAC; never exposes raw codes or hashes)."""
        self._require_active_owner(actor_user_id)
        now_dt = self._now()
        rows = self.db.fetchall(
            """
            SELECT i.id, i.role, i.expires_at, i.used_by_user_id, i.used_at, i.created_at,
                   u.username AS used_by_username
            FROM invite_codes i
            LEFT JOIN users u ON u.user_id = i.used_by_user_id
            WHERE i.created_by_user_id = ?
            ORDER BY i.created_at DESC
            LIMIT 100
            """,
            (actor_user_id,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            exp_dt = parse_utc_iso(r.get("expires_at"))
            if r.get("used_at"):
                status = "used"
            elif exp_dt is None or exp_dt <= now_dt:
                status = "expired"
            else:
                status = "active"
            out.append(
                {
                    "invite_id": r["id"],
                    "role": r["role"],
                    "status": status,
                    "expires_at": r["expires_at"],
                    "used_at": r.get("used_at"),
                    "used_by_username": r.get("used_by_username"),
                    "created_at": r["created_at"],
                }
            )
        return out

    def register_with_invite(
        self,
        *,
        invite_code: str,
        username: str,
        password: str,
        remote_ip: str = "127.0.0.1",
    ) -> UserRecord:
        """Consume a single-use invite atomically and register a member user (host_quota_entitled=0)."""
        clean_ip = (remote_ip or "127.0.0.1").strip()
        self.register_limiter.consume(f"reg_ip:{clean_ip}")
        clean_code = (invite_code or "").strip().upper()
        if not clean_code or len(clean_code) > 128:
            raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")
        norm_user = validate_username(username)
        pw_hash = hash_password(password)
        code_hash = self._hash_invite_code(clean_code)
        now_dt = self._now()
        now_s = utc_now_iso(now_dt)
        user_id = str(uuid.uuid4())

        with self.db.transaction():
            inv = self.db.fetchone(
                """
                SELECT id, role, expires_at, used_at
                FROM invite_codes
                WHERE code_hash = ?
                """,
                (code_hash,),
            )
            if inv is None or inv.get("used_at") is not None or inv.get("role") != "member":
                raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")
            exp_dt = parse_utc_iso(inv.get("expires_at"))
            if exp_dt is None or exp_dt <= now_dt:
                raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")

            existing = self.db.fetchone("SELECT user_id FROM users WHERE username = ?", (norm_user,))
            if existing is not None:
                raise PortalValidationError("PORTAL_USERNAME_EXISTS", "username already exists")

            self.db.execute(
                """
                INSERT INTO users (user_id, username, password_hash, role, host_quota_entitled, created_at, disabled_at)
                VALUES (?, ?, ?, 'member', 0, ?, NULL)
                """,
                (user_id, norm_user, pw_hash, now_s),
            )
            burned = self.db.execute(
                """
                UPDATE invite_codes
                SET used_by_user_id = ?, used_at = ?
                WHERE id = ? AND used_at IS NULL
                """,
                (user_id, now_s, inv["id"]),
            )
            if burned != 1:
                raise PortalValidationError("PORTAL_INVITE_INVALID", "invite code is invalid, expired, or already used")

        self._emit(
            {
                "kind": "portal.auth.register_ok",
                "user_id": user_id,
                "role": "member",
                "host_quota_entitled": False,
                "remote_subnet": _scrub_remote(clean_ip),
            }
        )
        return UserRecord(
            user_id=user_id,
            username=norm_user,
            role="member",
            host_quota_entitled=False,
            created_at=now_s,
        )
