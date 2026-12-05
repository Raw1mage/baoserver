"""Server-backed opaque browser sessions, hardened cookies, and CSRF validation (A1)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any, Callable, Mapping, Sequence

from baoserver.portal.db import (
    PortalAuthError,
    PortalCsrfError,
    PortalDatabase,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)
from baoserver.portal.proxy import resolve_client_context

SESSION_COOKIE_SECURE = "__Host-bao_sid"
SESSION_COOKIE_DEV = "bao_sid"
PRE_CSRF_COOKIE_SECURE = "__Host-bao_pre_csrf"
PRE_CSRF_COOKIE_DEV = "bao_pre_csrf"
_PRE_CSRF_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


@dataclass(frozen=True)
class SessionContext:
    session_id_hash: str
    user_id: str
    username: str
    role: str
    csrf_token: str
    expires_at: str
    ytlite_entitled: bool = True
    reauth_at: str | None = None


def hash_session_token(raw_token: str) -> str:
    """Derive DB lookup hash from a raw 256-bit opaque cookie token."""
    return hashlib.sha256(raw_token.encode("ascii")).hexdigest()


def parse_cookies(headers: Mapping[str, str]) -> dict[str, str]:
    """Parse HTTP Cookie header cleanly into name -> value dict."""
    raw = ""
    for k, v in headers.items():
        if k.lower() == "cookie":
            raw = str(v or "")
            break
    if not raw:
        return {}
    out: dict[str, str] = {}
    for part in raw.split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        name, _, val = piece.partition("=")
        n = name.strip()
        v = val.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        if n:
            out[n] = v
    return out


def _get_header(headers: Mapping[str, str], target: str) -> str:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return str(v or "").strip()
    return ""


def request_is_https(
    headers: Mapping[str, str],
    *,
    is_tls_conn: bool = False,
    remote_ip: str = "127.0.0.1",
    trusted_proxy_ips: Sequence[str] | None = ("192.168.50.89",),
) -> bool:
    return resolve_client_context(
        headers,
        remote_ip=remote_ip,
        is_tls_conn=is_tls_conn,
        trusted_proxy_ips=trusted_proxy_ips,
    ).is_https


def _format_clear_cookies(names: tuple[str, str], *, secure: bool) -> list[str]:
    out: list[str] = []
    for name in names:
        if name.startswith("__Host-") and not secure:
            continue
        attrs = [
            f"{name}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            "Max-Age=0",
            "Expires=Thu, 01 Jan 1970 00:00:00 GMT",
        ]
        if name.startswith("__Host-") or secure:
            attrs.append("Secure")
        out.append("; ".join(attrs))
    return out


def format_session_cookie(
    raw_token: str,
    *,
    ttl_s: int,
    secure: bool,
) -> str:
    """Format hardened HttpOnly+SameSite=Lax session cookie header value."""
    name = SESSION_COOKIE_SECURE if secure else SESSION_COOKIE_DEV
    attrs = [
        f"{name}={raw_token}",
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        f"Max-Age={max(1, int(ttl_s))}",
    ]
    if secure:
        attrs.append("Secure")
    return "; ".join(attrs)


def format_clear_session_cookies(*, secure: bool) -> list[str]:
    """Return Set-Cookie values expiring both hardened and dev cookie names cleanly."""
    return _format_clear_cookies((SESSION_COOKIE_SECURE, SESSION_COOKIE_DEV), secure=secure)


def format_pre_csrf_cookie(token: str, *, secure: bool) -> str:
    name = PRE_CSRF_COOKIE_SECURE if secure else PRE_CSRF_COOKIE_DEV
    attrs = [
        f"{name}={token}",
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        "Max-Age=900",
    ]
    if secure:
        attrs.append("Secure")
    return "; ".join(attrs)


def format_clear_pre_csrf_cookies(*, secure: bool) -> list[str]:
    """Return Set-Cookie values expiring pre-login CSRF cookies cleanly."""
    return _format_clear_cookies((PRE_CSRF_COOKIE_SECURE, PRE_CSRF_COOKIE_DEV), secure=secure)


def resolve_pre_csrf_token(headers: Mapping[str, str], *, secure: bool) -> str:
    """Reuse valid same-security pre-login CSRF cookie token to prevent tab/prefetch races, or issue a new one."""
    cookies = parse_cookies(headers)
    name = PRE_CSRF_COOKIE_SECURE if secure else PRE_CSRF_COOKIE_DEV
    existing = cookies.get(name, "")
    if existing and _PRE_CSRF_TOKEN_RE.match(existing):
        return existing
    return secrets.token_urlsafe(24)


class SessionStore:
    """SQLite-backed opaque token session manager."""

    def __init__(
        self,
        db: PortalDatabase,
        *,
        ttl_s: int = 7 * 86400,
        idle_s: int = 86400,
        allow_insecure_http_dev: bool = False,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.db = db
        self.ttl_s = max(60, int(ttl_s))
        self.idle_s = max(60, int(idle_s))
        self.allow_insecure_http_dev = bool(allow_insecure_http_dev)
        self._now_fn = now_fn or utc_now

    def _now(self) -> datetime:
        dt = self._now_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def create_session(self, user_id: str, *, created_ip: str = "127.0.0.1") -> tuple[str, SessionContext]:
        now_dt = self._now()
        exp_dt = now_dt + timedelta(seconds=self.ttl_s)
        now_s = utc_now_iso(now_dt)
        exp_s = utc_now_iso(exp_dt)
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_session_token(raw_token)
        csrf_token = secrets.token_urlsafe(32)
        clean_ip = (created_ip or "").strip()[:64]

        with self.db.transaction():
            user = self.db.fetchone(
                """
                SELECT user_id, username, role, ytlite_entitled, disabled_at
                FROM users
                WHERE user_id = ?
                """,
                (user_id,),
            )
            if user is None or user.get("disabled_at") is not None:
                raise PortalAuthError("PORTAL_AUTH_INVALID", "cannot create session for unknown or disabled user")
            self.db.execute(
                """
                INSERT INTO sessions (session_id_hash, user_id, csrf_token, expires_at, last_seen_at, created_ip, revoked_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL)
                """,
                (token_hash, user_id, csrf_token, exp_s, now_s, clean_ip),
            )
        ctx = SessionContext(
            session_id_hash=token_hash,
            user_id=user["user_id"],
            username=user["username"],
            role=user["role"],
            csrf_token=csrf_token,
            expires_at=exp_s,
            ytlite_entitled=bool(user.get("ytlite_entitled", 1)),
        )
        return raw_token, ctx

    def validate_session(self, raw_token: str) -> SessionContext | None:
        if not raw_token or len(raw_token) < 20 or len(raw_token) > 256:
            return None
        token_hash = hash_session_token(raw_token)
        row = self.db.fetchone(
            """
            SELECT s.session_id_hash, s.user_id, s.csrf_token, s.expires_at, s.last_seen_at, s.revoked_at,
                   s.reauth_at, u.username, u.role, u.ytlite_entitled, u.disabled_at
            FROM sessions s
            JOIN users u ON u.user_id = s.user_id
            WHERE s.session_id_hash = ?
            """,
            (token_hash,),
        )
        if row is None or row.get("revoked_at") is not None or row.get("disabled_at") is not None:
            return None
        now_dt = self._now()
        exp_dt = parse_utc_iso(row.get("expires_at"))
        last_dt = parse_utc_iso(row.get("last_seen_at"))
        if exp_dt is None or exp_dt <= now_dt:
            self.revoke_session(token_hash)
            return None
        if last_dt is not None and (last_dt + timedelta(seconds=self.idle_s)) <= now_dt:
            self.revoke_session(token_hash)
            return None
        if last_dt is None or (now_dt - last_dt).total_seconds() >= 60.0:
            self.db.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE session_id_hash = ? AND revoked_at IS NULL",
                (utc_now_iso(now_dt), token_hash),
            )
        return SessionContext(
            session_id_hash=row["session_id_hash"],
            user_id=row["user_id"],
            username=row["username"],
            role=row["role"],
            csrf_token=row["csrf_token"],
            expires_at=row["expires_at"],
            ytlite_entitled=bool(row.get("ytlite_entitled", 1)),
            reauth_at=row.get("reauth_at"),
        )

    def stamp_reauth(self, session_id_hash: str) -> str:
        """Stamp step-up re-authentication UTC timestamp on an active session."""
        now_s = utc_now_iso(self._now())
        self.db.execute(
            "UPDATE sessions SET reauth_at = ? WHERE session_id_hash = ? AND revoked_at IS NULL",
            (now_s, session_id_hash),
        )
        return now_s

    def reauth_remaining_s(self, ctx: SessionContext, *, window_s: int = 300) -> int:
        """Return remaining seconds inside the step-up reauth window (0 if stale/absent)."""
        row = self.db.fetchone(
            "SELECT reauth_at FROM sessions WHERE session_id_hash = ? AND revoked_at IS NULL",
            (ctx.session_id_hash,),
        )
        raw = (row.get("reauth_at") if row is not None else ctx.reauth_at) or ""
        reauth_dt = parse_utc_iso(raw)
        if reauth_dt is None:
            return 0
        elapsed = (self._now() - reauth_dt).total_seconds()
        if elapsed < 0 or elapsed > float(window_s):
            return 0
        return max(0, int(float(window_s) - elapsed))

    def revoke_session(self, session_id_hash: str) -> int:
        now_s = utc_now_iso(self._now())
        return self.db.execute(
            "UPDATE sessions SET revoked_at = ? WHERE session_id_hash = ? AND revoked_at IS NULL",
            (now_s, session_id_hash),
        )

    def revoke_user_sessions(self, user_id: str) -> int:
        now_s = utc_now_iso(self._now())
        return self.db.execute(
            "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (now_s, user_id),
        )

    def extract_session_token(self, headers: Mapping[str, str]) -> str | None:
        cookies = parse_cookies(headers)
        if SESSION_COOKIE_SECURE in cookies and cookies[SESSION_COOKIE_SECURE]:
            return cookies[SESSION_COOKIE_SECURE]
        if self.allow_insecure_http_dev and SESSION_COOKIE_DEV in cookies and cookies[SESSION_COOKIE_DEV]:
            return cookies[SESSION_COOKIE_DEV]
        return None


def require_session(store: SessionStore, headers: Mapping[str, str]) -> SessionContext:
    """Validate browser session cookie and fail closed with PortalAuthError if missing/expired."""
    raw = store.extract_session_token(headers)
    if not raw:
        raise PortalAuthError("PORTAL_AUTH_REQUIRED", "authentication required")
    ctx = store.validate_session(raw)
    if ctx is None:
        raise PortalAuthError("PORTAL_AUTH_REQUIRED", "session expired or invalid")
    return ctx


def verify_csrf(
    session_ctx: SessionContext,
    headers: Mapping[str, str],
    *,
    log_fn: Callable[[dict[str, Any]], None] | None = None,
    route: str = "",
) -> None:
    """Validate session-bound X-CSRF-Token header in constant time."""
    supplied = _get_header(headers, "X-CSRF-Token")
    if not supplied or not hmac.compare_digest(supplied, session_ctx.csrf_token):
        if log_fn is not None:
            try:
                log_fn(
                    {
                        "kind": "portal.security.csrf_rejected",
                        "user_id": session_ctx.user_id,
                        "route": route,
                    }
                )
            except Exception:
                pass
        raise PortalCsrfError("PORTAL_CSRF_INVALID", "missing or invalid X-CSRF-Token")


def verify_pre_login_csrf(
    headers: Mapping[str, str],
    *,
    allow_insecure_http_dev: bool = False,
) -> None:
    """Verify pre-login CSRF cookie when browser cookies are present on /api/portal/auth/login."""
    cookies = parse_cookies(headers)
    expected = cookies.get(PRE_CSRF_COOKIE_SECURE) or (
        cookies.get(PRE_CSRF_COOKIE_DEV) if allow_insecure_http_dev else None
    )
    if not expected:
        return
    supplied = _get_header(headers, "X-CSRF-Token")
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise PortalCsrfError("PORTAL_CSRF_INVALID", "missing or invalid login X-CSRF-Token")
