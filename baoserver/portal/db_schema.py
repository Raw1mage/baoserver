"""Shared SQLite schema helpers and v1..v6 DDL/migrations (zero imports from db/migrations)."""
from __future__ import annotations

from typing import Any

MIGRATION_V1_STATEMENTS: tuple[str, ...] = (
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


def table_columns(db: Any, table_name: str) -> set[str]:
    """Return existing column names for a SQLite table."""
    rows = db.fetchall(f"PRAGMA table_info({table_name})")
    return {str(r["name"]) for r in rows if r.get("name")}


def apply_v2_migration(db: Any) -> None:
    user_cols = table_columns(db, "users")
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

    pair_cols = table_columns(db, "pairing_codes")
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

    cred_cols = table_columns(db, "provider_credentials")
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
    db.execute("CREATE TABLE IF NOT EXISTS portal_meta (meta_key TEXT PRIMARY KEY, meta_value TEXT NOT NULL)")


def apply_v3_migration(db: Any) -> None:
    cred_cols = table_columns(db, "provider_credentials")
    if cred_cols:
        if "label" not in cred_cols:
            db.execute("ALTER TABLE provider_credentials ADD COLUMN label TEXT NOT NULL DEFAULT ''")
        if "default_model" not in cred_cols:
            db.execute("ALTER TABLE provider_credentials ADD COLUMN default_model TEXT NOT NULL DEFAULT ''")


def apply_v4_migration(db: Any) -> None:
    dev_cols = table_columns(db, "devices")
    if dev_cols:
        if "transfer_allowed_until" not in dev_cols:
            db.execute("ALTER TABLE devices ADD COLUMN transfer_allowed_until TEXT NULL")
        if "transfer_authorized_by" not in dev_cols:
            db.execute("ALTER TABLE devices ADD COLUMN transfer_authorized_by TEXT NULL")

    hist_cols = table_columns(db, "turn_history")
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
        db.execute("CREATE INDEX IF NOT EXISTS idx_turn_history_owner_dev ON turn_history(owner_user_id, devid, created_at DESC)")


def apply_v5_migration(db: Any) -> None:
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
    db.execute("CREATE INDEX IF NOT EXISTS idx_ytlite_audit_created ON ytlite_audit_log(created_at DESC)")


def apply_v6_migration(db: Any) -> None:
    cols = table_columns(db, "users")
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
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_media_channels_uid ON user_media_channels(user_id, pinned DESC, created_at DESC)")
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
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_media_topics_uid ON user_media_topics(user_id, pinned DESC, created_at DESC)")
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
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_media_blocks_uid ON user_media_blocks(user_id, created_at DESC)")


__all__ = [
    "MIGRATION_V1_STATEMENTS",
    "apply_v2_migration",
    "apply_v3_migration",
    "apply_v4_migration",
    "apply_v5_migration",
    "apply_v6_migration",
    "table_columns",
]
