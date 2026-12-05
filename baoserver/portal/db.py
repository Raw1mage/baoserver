"""SQLite WAL connection manager, typed errors, and migration facade (A51)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import sqlite3
import threading
from typing import Any, Iterator, Sequence

from baoserver.portal.db_schema import (  # noqa: F401
    MIGRATION_V1_STATEMENTS as _MIGRATION_V1_STATEMENTS,
    apply_v2_migration as _apply_v2_migration,
    apply_v3_migration as _apply_v3_migration,
    apply_v4_migration as _apply_v4_migration,
    apply_v5_migration as _apply_v5_migration,
    apply_v6_migration as _apply_v6_migration,
    table_columns as _table_columns,
)
from baoserver.portal.migrations import (
    apply_v10_migration,
    apply_v7_migration,
    apply_v8_migration,
    apply_v9_migration,
    run_migrations as _run_migrations_impl,
)


def utc_now() -> datetime:
    """Return timezone-aware UTC datetime truncated to whole seconds."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def utc_now_iso(dt: datetime | None = None) -> str:
    """Format a UTC datetime as ISO-8601 Z string."""
    target = dt or utc_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 Z or offset string into a UTC-aware datetime."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class PortalError(RuntimeError):
    """Typed portal domain error carrying HTTP status and catalogue error code."""

    def __init__(self, code: str, message: str, *, http_status: int = 400, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.http_status, self.retry_after = code, message, int(http_status), retry_after

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class PortalDbError(PortalError):
    def __init__(self, code: str = "PORTAL_DB_ERROR", message: str = "database operation failed") -> None:
        super().__init__(code, message, http_status=500)


class PortalAuthError(PortalError):
    def __init__(self, code: str = "PORTAL_AUTH_INVALID", message: str = "authentication failed") -> None:
        super().__init__(code, message, http_status=401)


class PortalRateLimitError(PortalError):
    def __init__(self, code: str = "PORTAL_RATE_LIMITED", message: str = "too many requests", *, retry_after: int = 60) -> None:
        super().__init__(code, message, http_status=429, retry_after=max(1, int(retry_after)))


class PortalCsrfError(PortalError):
    def __init__(self, code: str = "PORTAL_CSRF_INVALID", message: str = "invalid CSRF token") -> None:
        super().__init__(code, message, http_status=403)


class PortalForbiddenError(PortalError):
    def __init__(self, code: str = "PORTAL_TENANT_FORBIDDEN", message: str = "access forbidden") -> None:
        super().__init__(code, message, http_status=403)


class PortalNotFoundError(PortalError):
    def __init__(self, code: str = "PORTAL_NOT_FOUND", message: str = "resource not found") -> None:
        super().__init__(code, message, http_status=404)


class PortalValidationError(PortalError):
    def __init__(self, code: str = "PORTAL_INVALID_INPUT", message: str = "invalid input") -> None:
        super().__init__(code, message, http_status=400)


class PortalConflictError(PortalError):
    def __init__(self, code: str = "PORTAL_CONFLICT", message: str = "resource conflict") -> None:
        super().__init__(code, message, http_status=409)


class PortalGoneError(PortalError):
    def __init__(self, code: str = "PORTAL_GONE", message: str = "resource expired") -> None:
        super().__init__(code, message, http_status=410)


class PortalQuotaError(PortalError):
    def __init__(
        self, code: str = "QUOTA_BYOK_REQUIRED", message: str = "BYOK API credential required", *, http_status: int = 402
    ) -> None:
        super().__init__(code, message, http_status=http_status)


def run_migrations(db: "PortalDatabase") -> int:
    """Execute idempotent schema migrations v1..v10 on `db`."""
    return _run_migrations_impl(db, utc_now_iso_fn=utc_now_iso)


class PortalDatabase:
    """Thread-safe SQLite WAL repository facade with parameterized PostgreSQL-portable SQL."""

    def __init__(self, db_path: str, *, dialect: str = "sqlite", auto_migrate: bool = True) -> None:
        raw_path = (db_path or "").strip()
        if not raw_path:
            raise PortalDbError("PORTAL_DB_ERROR", "portal db_path must not be empty")
        self.dialect = dialect.lower()
        if self.dialect != "sqlite":
            raise PortalDbError("PORTAL_DB_ERROR", f"unsupported database dialect: {dialect!r}")
        self.is_memory = raw_path == ":memory:"
        self.db_path = raw_path if self.is_memory else os.path.abspath(os.path.expanduser(raw_path))
        self._lock = threading.RLock()
        self._local = threading.local()
        self._all_conns: list[sqlite3.Connection] = []
        self._shared_mem_conn: sqlite3.Connection | None = None
        self._tx_depth = 0
        self._tx_thread_id: int | None = None
        if not self.is_memory:
            parent = os.path.dirname(self.db_path)
            if parent:
                os.makedirs(parent, mode=0o750, exist_ok=True)
        if auto_migrate:
            run_migrations(self)

    def _open_conn(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            if not self.is_memory:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = NORMAL")
            return conn
        except sqlite3.Error as exc:
            raise PortalDbError("PORTAL_DB_ERROR", f"failed opening sqlite db: {exc}") from exc

    def _conn(self) -> sqlite3.Connection:
        if self.is_memory:
            if self._shared_mem_conn is None:
                self._shared_mem_conn = self._open_conn()
                self._all_conns.append(self._shared_mem_conn)
            return self._shared_mem_conn
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open_conn()
            self._local.conn = conn
            with self._lock:
                self._all_conns.append(conn)
        return conn

    def _adapt_sql(self, sql: str) -> str:
        return sql

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute statements atomically inside an exclusive BEGIN IMMEDIATE transaction."""
        tid = threading.get_ident()
        with self._lock:
            conn = self._conn()
            is_outer = self._tx_depth == 0
            if not is_outer and self._tx_thread_id != tid:
                raise PortalDbError("PORTAL_DB_ERROR", "concurrent transaction lock violation")
            if is_outer:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                except sqlite3.Error as exc:
                    raise PortalDbError("PORTAL_DB_ERROR", f"failed starting transaction: {exc}") from exc
                self._tx_thread_id = tid
            self._tx_depth += 1
            try:
                yield conn
            except Exception:
                self._tx_depth -= 1
                if is_outer:
                    self._tx_thread_id = None
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            else:
                self._tx_depth -= 1
                if is_outer:
                    self._tx_thread_id = None
                    try:
                        conn.execute("COMMIT")
                    except sqlite3.Error as exc:
                        raise PortalDbError("PORTAL_DB_ERROR", f"commit failed: {exc}") from exc

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                return int(conn.execute(adapted, tuple(params)).rowcount)
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"query failed: {type(exc).__name__}") from exc

    def executemany(self, sql: str, seq_of_params: Sequence[Sequence[Any]]) -> int:
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                return int(conn.executemany(adapted, seq_of_params).rowcount)
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"batch query failed: {type(exc).__name__}") from exc

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(adapted, tuple(params)).fetchone()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"select failed: {type(exc).__name__}") from exc
            return dict(row) if row is not None else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                rows = conn.execute(adapted, tuple(params)).fetchall()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"select failed: {type(exc).__name__}") from exc
            return [dict(r) for r in rows]

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(adapted, tuple(params)).fetchone()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"scalar failed: {type(exc).__name__}") from exc
            return default if row is None else row[0]

    def assert_device_owner(self, devid: str, user_id: str) -> dict[str, Any]:
        """Verify `devid` exists and belongs strictly to `user_id` (zero-IDOR guard)."""
        clean_devid = (devid or "").strip()
        if not clean_devid:
            raise PortalNotFoundError("PORTAL_DEVICE_NOT_FOUND", "device id is empty")
        row = self.fetchone(
            """
            SELECT devid, owner_user_id, nickname, legacy_mode, last_seen_at,
                   last_turn_at, companion_online, bound_at,
                   transfer_allowed_until, transfer_authorized_by
            FROM devices WHERE devid = ?
            """,
            (clean_devid,),
        )
        if row is None:
            raise PortalNotFoundError("PORTAL_DEVICE_NOT_FOUND", "device not found")
        if not row.get("owner_user_id") or row["owner_user_id"] != user_id:
            raise PortalForbiddenError("PORTAL_TENANT_FORBIDDEN", "forbidden: device owned by another user")
        return row

    def close(self) -> None:
        with self._lock:
            for conn in self._all_conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._all_conns.clear()
            self._shared_mem_conn = None
            if hasattr(self._local, "conn"):
                self._local.conn = None


__all__ = [
    "PortalAuthError", "PortalConflictError", "PortalCsrfError", "PortalDatabase",
    "PortalDbError", "PortalError", "PortalForbiddenError", "PortalGoneError",
    "PortalNotFoundError", "PortalQuotaError", "PortalRateLimitError", "PortalValidationError",
    "apply_v10_migration", "apply_v7_migration", "apply_v8_migration", "apply_v9_migration",
    "parse_utc_iso", "run_migrations", "utc_now", "utc_now_iso",
]
