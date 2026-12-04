"""SQLite WAL connection manager, schema migrations, and PG-portable repository facade (A4)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import sqlite3
import threading
from typing import Any, Iterator, Sequence

from baoserver.portal.migrations import apply_v7_migration, apply_v8_migration, apply_v9_migration, table_columns as _table_columns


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
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class PortalError(RuntimeError):
    """Typed portal domain error carrying HTTP status and catalogue error code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 400,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = int(http_status)
        self.retry_after = retry_after

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class PortalDbError(PortalError):
    """Raised on database initialization, constraint, or I/O failures."""

    def __init__(self, code: str = "PORTAL_DB_ERROR", message: str = "database operation failed") -> None:
        super().__init__(code, message, http_status=500)


class PortalAuthError(PortalError):
    """Raised on invalid or expired credentials/session."""

    def __init__(self, code: str = "PORTAL_AUTH_INVALID", message: str = "authentication failed") -> None:
        super().__init__(code, message, http_status=401)


class PortalRateLimitError(PortalError):
    """Raised when login or API rate limits are exceeded."""

    def __init__(
        self,
        code: str = "PORTAL_RATE_LIMITED",
        message: str = "too many requests",
        *,
        retry_after: int = 60,
    ) -> None:
        super().__init__(code, message, http_status=429, retry_after=max(1, int(retry_after)))


class PortalCsrfError(PortalError):
    """Raised when X-CSRF-Token is missing or invalid."""

    def __init__(self, code: str = "PORTAL_CSRF_INVALID", message: str = "invalid CSRF token") -> None:
        super().__init__(code, message, http_status=403)


class PortalForbiddenError(PortalError):
    """Raised on cross-tenant IDOR or insufficient role permissions."""

    def __init__(self, code: str = "PORTAL_TENANT_FORBIDDEN", message: str = "access forbidden") -> None:
        super().__init__(code, message, http_status=403)


class PortalNotFoundError(PortalError):
    """Raised when a requested device or record does not exist."""

    def __init__(self, code: str = "PORTAL_NOT_FOUND", message: str = "resource not found") -> None:
        super().__init__(code, message, http_status=404)


class PortalValidationError(PortalError):
    """Raised when request input fails strict allow-list validation."""

    def __init__(self, code: str = "PORTAL_INVALID_INPUT", message: str = "invalid input") -> None:
        super().__init__(code, message, http_status=400)


class PortalConflictError(PortalError):
    """Raised when resource state conflicts (e.g. device already bound)."""

    def __init__(self, code: str = "PORTAL_CONFLICT", message: str = "resource conflict") -> None:
        super().__init__(code, message, http_status=409)


class PortalGoneError(PortalError):
    """Raised when an ephemeral challenge or token has expired."""

    def __init__(self, code: str = "PORTAL_GONE", message: str = "resource expired") -> None:
        super().__init__(code, message, http_status=410)


class PortalQuotaError(PortalError):
    """Raised when D-13 tenant quota / BYOK requirements fail closed."""

    def __init__(
        self,
        code: str = "QUOTA_BYOK_REQUIRED",
        message: str = "BYOK API credential required",
        *,
        http_status: int = 402,
    ) -> None:
        super().__init__(code, message, http_status=http_status)


_MIGRATION_V1_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'owner',
        host_quota_entitled INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        disabled_at TEXT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        csrf_token TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        created_ip TEXT NOT NULL DEFAULT '',
        revoked_at TEXT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at)",
    """
    CREATE TABLE IF NOT EXISTS devices (
        devid TEXT PRIMARY KEY,
        owner_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
        nickname TEXT NOT NULL DEFAULT '',
        companion_token_hash TEXT NULL,
        legacy_mode INTEGER NOT NULL DEFAULT 0,
        last_seen_at TEXT NULL,
        last_turn_at TEXT NULL,
        companion_online INTEGER NOT NULL DEFAULT 0,
        bound_at TEXT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_devices_owner_user_id ON devices(owner_user_id)",
    """
    CREATE TABLE IF NOT EXISTS pairing_codes (
        challenge_id TEXT PRIMARY KEY,
        devid TEXT NOT NULL,
        code_hmac TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        expires_at TEXT NOT NULL,
        consumed_at TEXT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pairing_codes_devid ON pairing_codes(devid)",
    """
    CREATE TABLE IF NOT EXISTS device_settings (
        devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
        tts_provider TEXT NOT NULL DEFAULT 'vertex_gemini',
        tts_voice TEXT NOT NULL DEFAULT 'Kore',
        tts_speed REAL NOT NULL DEFAULT 1.0,
        llm_provider TEXT NOT NULL DEFAULT 'vertex_gemini',
        llm_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
        system_prompt TEXT NOT NULL DEFAULT '',
        default_county TEXT NOT NULL DEFAULT '臺北市',
        save_history INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS provider_credentials (
        cred_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        provider_kind TEXT NOT NULL,
        label TEXT NOT NULL,
        base_url TEXT NOT NULL DEFAULT '',
        nonce_b64 TEXT NOT NULL,
        ciphertext_b64 TEXT NOT NULL,
        key_hint TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_provider_creds_user ON provider_credentials(user_id)",
    """
    CREATE TABLE IF NOT EXISTS turn_history (
        turn_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        devid TEXT NOT NULL,
        sid TEXT NOT NULL DEFAULT '',
        transcript TEXT NOT NULL,
        reply_text TEXT NOT NULL,
        domain TEXT NOT NULL DEFAULT '',
        intent TEXT NOT NULL DEFAULT '',
        tool_calls_json TEXT NOT NULL DEFAULT '[]',
        stt_ms INTEGER NOT NULL DEFAULT 0,
        llm_ms INTEGER NOT NULL DEFAULT 0,
        tts_ms INTEGER NOT NULL DEFAULT 0,
        total_ms INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_turn_history_tenant_dev ON turn_history(user_id, devid, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS alarms (
        alarm_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        devid TEXT NOT NULL,
        fire_at TEXT NOT NULL,
        label TEXT NOT NULL,
        rrule TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'armed'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS device_telemetry (
        devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
        last_seen_at TEXT NULL,
        last_turn_at TEXT NULL,
        total_turns INTEGER NOT NULL DEFAULT 0,
        error_count INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NULL,
        latencies_json TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL
    )
    """,
)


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
            conn = sqlite3.connect(
                self.db_path,
                timeout=5.0,
                isolation_level=None,
                check_same_thread=False,
            )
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
        # Parameter placeholder stays '?' on sqlite; Phase 3 PostgreSQL adapter swaps '?' -> '%s'.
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
        """Execute a single parameterized write statement and return rowcount."""
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                cur = conn.execute(adapted, tuple(params))
                return int(cur.rowcount)
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"query failed: {type(exc).__name__}") from exc

    def executemany(self, sql: str, seq_of_params: Sequence[Sequence[Any]]) -> int:
        """Execute a parameterized batch statement and return rowcount."""
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                cur = conn.executemany(adapted, seq_of_params)
                return int(cur.rowcount)
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"batch query failed: {type(exc).__name__}") from exc

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        """Fetch a single row as dict or None using parameterized SQL."""
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(adapted, tuple(params)).fetchone()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"select failed: {type(exc).__name__}") from exc
            return dict(row) if row is not None else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Fetch all matching rows as list of dicts using parameterized SQL."""
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                rows = conn.execute(adapted, tuple(params)).fetchall()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"select failed: {type(exc).__name__}") from exc
            return [dict(r) for r in rows]

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        """Fetch the first column of the first row or return default."""
        adapted = self._adapt_sql(sql)
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute(adapted, tuple(params)).fetchone()
            except sqlite3.Error as exc:
                raise PortalDbError("PORTAL_DB_ERROR", f"scalar failed: {type(exc).__name__}") from exc
            if row is None:
                return default
            return row[0]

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
            FROM devices
            WHERE devid = ?
            """,
            (clean_devid,),
        )
        if row is None:
            raise PortalNotFoundError("PORTAL_DEVICE_NOT_FOUND", "device not found")
        if not row.get("owner_user_id") or row["owner_user_id"] != user_id:
            raise PortalForbiddenError("PORTAL_TENANT_FORBIDDEN", "forbidden: device owned by another user")
        return row

    def close(self) -> None:
        """Close all opened SQLite connections cleanly."""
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


def _table_columns(db: PortalDatabase, table_name: str) -> set[str]:
    rows = db.fetchall(f"PRAGMA table_info({table_name})")
    return {str(r["name"]) for r in rows if r.get("name")}


def _apply_v2_migration(db: PortalDatabase) -> None:
    user_cols = _table_columns(db, "users")
    if user_cols and "host_quota_entitled" not in user_cols:
        db.execute("ALTER TABLE users ADD COLUMN host_quota_entitled INTEGER NOT NULL DEFAULT 0")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS invite_codes (
            id TEXT PRIMARY KEY,
            code_hash TEXT UNIQUE NOT NULL,
            created_by_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'member',
            expires_at TEXT NOT NULL,
            used_by_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
            used_at TEXT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_invite_codes_hash ON invite_codes(code_hash)")

    pair_cols = _table_columns(db, "pairing_codes")
    if pair_cols and "code_hash" not in pair_cols:
        db.execute("DROP TABLE IF EXISTS pairing_codes")
        pair_cols = set()
    if not pair_cols:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS pairing_codes (
                id TEXT PRIMARY KEY,
                devid TEXT NOT NULL,
                code_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 5,
                claimed_by_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
                claimed_at TEXT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
    db.execute("CREATE INDEX IF NOT EXISTS idx_pairing_codes_devid ON pairing_codes(devid)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_pairing_codes_hash ON pairing_codes(code_hash)")

    cred_cols = _table_columns(db, "provider_credentials")
    if cred_cols and "provider_id" not in cred_cols:
        db.execute("DROP TABLE IF EXISTS provider_credentials")
        cred_cols = set()
    if not cred_cols:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_credentials (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                provider_id TEXT NOT NULL,
                base_url TEXT NOT NULL DEFAULT '',
                key_masked TEXT NOT NULL,
                nonce_b64 TEXT NOT NULL,
                ciphertext_b64 TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, provider_id)
            )
            """
        )
    db.execute("CREATE INDEX IF NOT EXISTS idx_provider_creds_user ON provider_credentials(user_id)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS portal_meta (
            meta_key TEXT PRIMARY KEY,
            meta_value TEXT NOT NULL
        )
        """
    )


def _apply_v3_migration(db: PortalDatabase) -> None:
    cred_cols = _table_columns(db, "provider_credentials")
    if cred_cols:
        if "label" not in cred_cols:
            db.execute("ALTER TABLE provider_credentials ADD COLUMN label TEXT NOT NULL DEFAULT ''")
        if "default_model" not in cred_cols:
            db.execute("ALTER TABLE provider_credentials ADD COLUMN default_model TEXT NOT NULL DEFAULT ''")


def _apply_v4_migration(db: PortalDatabase) -> None:
    dev_cols = _table_columns(db, "devices")
    if dev_cols:
        if "transfer_allowed_until" not in dev_cols:
            db.execute("ALTER TABLE devices ADD COLUMN transfer_allowed_until TEXT NULL")
        if "transfer_authorized_by" not in dev_cols:
            db.execute("ALTER TABLE devices ADD COLUMN transfer_authorized_by TEXT NULL")

    hist_cols = _table_columns(db, "turn_history")
    if hist_cols:
        if "owner_user_id" not in hist_cols:
            db.execute("ALTER TABLE turn_history ADD COLUMN owner_user_id TEXT NULL")
        db.execute(
            """
            UPDATE turn_history
            SET owner_user_id = COALESCE(
                NULLIF(owner_user_id, ''),
                NULLIF(user_id, ''),
                (SELECT d.owner_user_id FROM devices d WHERE d.devid = turn_history.devid)
            )
            WHERE owner_user_id IS NULL OR owner_user_id = ''
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_turn_history_owner_dev ON turn_history(owner_user_id, devid, created_at DESC)"
        )


def _apply_v5_migration(db: PortalDatabase) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS ytlite_settings (
            settings_key TEXT PRIMARY KEY,
            overrides_json TEXT NOT NULL DEFAULT '{}',
            token_mode TEXT NOT NULL DEFAULT 'file',
            token_masked TEXT NOT NULL DEFAULT '',
            nonce_b64 TEXT NOT NULL DEFAULT '',
            ciphertext_b64 TEXT NOT NULL DEFAULT '',
            updated_by_user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS ytlite_audit_log (
            audit_id TEXT PRIMARY KEY,
            actor_user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            action TEXT NOT NULL,
            summary_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ytlite_audit_created ON ytlite_audit_log(created_at DESC)"
    )


def _apply_v6_migration(db: PortalDatabase) -> None:
    cols = _table_columns(db, "users")
    if "ytlite_entitled" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN ytlite_entitled INTEGER NOT NULL DEFAULT 1")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_media_channels (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            channel_id TEXT NOT NULL,
            channel_handle TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            alias TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, channel_id)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_media_channels_uid ON user_media_channels(user_id, pinned DESC, created_at DESC)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_media_topics (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            topic_name TEXT NOT NULL,
            query_text TEXT NOT NULL,
            skip_live INTEGER NOT NULL DEFAULT 1,
            min_duration_s INTEGER NOT NULL DEFAULT 0,
            max_duration_s INTEGER NOT NULL DEFAULT 0,
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, topic_name)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_media_topics_uid ON user_media_topics(user_id, pinned DESC, created_at DESC)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_media_blocks (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            block_type TEXT NOT NULL CHECK(block_type IN ('channel','keyword')),
            pattern TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(user_id, block_type, pattern)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_media_blocks_uid ON user_media_blocks(user_id, created_at DESC)"
    )


def _apply_v7_migration(db: PortalDatabase) -> None:
    apply_v7_migration(db, utc_now_iso_fn=utc_now_iso)


def run_migrations(db: PortalDatabase) -> int:
    """Apply idempotent schema migrations and restrict DB file mode to 0640."""
    with db.transaction():
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        cur_ver = int(db.scalar("SELECT COALESCE(MAX(version), 0) FROM schema_migrations", default=0) or 0)
        if cur_ver < 1:
            for stmt in _MIGRATION_V1_STATEMENTS:
                db.execute(stmt)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (1, utc_now_iso()),
            )
            cur_ver = 1
        if cur_ver < 2:
            _apply_v2_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (2, utc_now_iso()),
            )
            cur_ver = 2
        if cur_ver < 3:
            _apply_v3_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (3, utc_now_iso()),
            )
            cur_ver = 3
        if cur_ver < 4:
            _apply_v4_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (4, utc_now_iso()),
            )
            cur_ver = 4
        if cur_ver < 5:
            _apply_v5_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (5, utc_now_iso()),
            )
            cur_ver = 5
        if cur_ver < 6:
            _apply_v6_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (6, utc_now_iso()),
            )
            cur_ver = 6
        if cur_ver < 7:
            _apply_v7_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (7, utc_now_iso()),
            )
            cur_ver = 7
        if cur_ver < 8:
            apply_v8_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (8, utc_now_iso()),
            )
            cur_ver = 8
        if cur_ver < 9:
            apply_v9_migration(db)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (9, utc_now_iso()),
            )
            cur_ver = 9
    if not db.is_memory and os.path.isfile(db.db_path):
        try:
            os.chmod(db.db_path, 0o640)
        except OSError:
            pass
    return cur_ver
