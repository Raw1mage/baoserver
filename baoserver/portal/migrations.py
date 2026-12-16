"""Portal database idempotent schema migrations v7..v10 & runner (acyclic; zero db module imports)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any, Callable

from baoserver.portal.db_schema import (
    MIGRATION_V1_STATEMENTS,
    apply_v2_migration,
    apply_v3_migration,
    apply_v4_migration,
    apply_v5_migration,
    apply_v6_migration,
    table_columns,
)

_DEFAULT_ZERO_AI_CONTROLS_JSON = (
    '{"volume":true,"clock":true,"bluetooth":true,"playback":true,"sleep_timer":true,"alarms_timers":true}'
)
_DEFAULT_DND_CONFIG_JSON = '{"enabled":false,"start_hhmm":"23:00","end_hhmm":"07:00"}'
_V7_CREDENTIAL_KINDS = frozenset({"cmsgw_relay", "gcp_vertex", "gemini_ai_studio", "openai", "openai_compat"})
_V14_CREDENTIAL_KINDS = _V7_CREDENTIAL_KINDS | frozenset({"vertex_oauth"})


def _default_utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def apply_v7_migration(db: Any, *, utc_now_iso_fn: Callable[[], str]) -> None:
    """Apply idempotent v7 multi-tenant vault, device_settings, alarm/timer, and mqtt_devices schema."""
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS user_credentials (
            slot_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            provider_kind TEXT NOT NULL CHECK(provider_kind IN ('cmsgw_relay','gcp_vertex','gemini_ai_studio','openai','openai_compat')),
            label TEXT NOT NULL,
            account_mode TEXT NOT NULL DEFAULT 'pinned' CHECK(account_mode IN ('pinned','gemini_cli_pool','n/a')),
            base_url TEXT NOT NULL DEFAULT '',
            default_model TEXT NOT NULL DEFAULT '',
            key_masked TEXT NOT NULL,
            nonce_b64 TEXT NOT NULL,
            ciphertext_b64 TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, label)
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_user_creds_user ON user_credentials(user_id)")

    legacy_cols = table_columns(db, "provider_credentials")
    if legacy_cols and {"id", "user_id", "provider_id", "nonce_b64", "ciphertext_b64"}.issubset(legacy_cols):
        rows = db.fetchall(
            """
            SELECT id, user_id, provider_id,
                   COALESCE(base_url, '') AS base_url,
                   COALESCE(key_masked, '') AS key_masked,
                   nonce_b64, ciphertext_b64,
                   COALESCE(created_at, '') AS created_at,
                   COALESCE(updated_at, '') AS updated_at,
                   COALESCE(label, '') AS label,
                   COALESCE(default_model, '') AS default_model
            FROM provider_credentials
            ORDER BY updated_at DESC, id ASC
            """
        )
        used_labels: set[tuple[str, str]] = {
            (str(r["user_id"]), str(r["label"]))
            for r in db.fetchall("SELECT user_id, label FROM user_credentials")
        }
        now_fallback = utc_now_iso_fn()
        for row in rows:
            slot_id, uid = str(row["id"]), str(row["user_id"])
            pkind = str(row["provider_id"] or "").strip().lower()
            if pkind not in _V7_CREDENTIAL_KINDS:
                continue
            if db.fetchone("SELECT slot_id FROM user_credentials WHERE slot_id = ?", (slot_id,)) is not None:
                continue
            base_label = str(row.get("label") or "").strip() or pkind
            cand_label = f"{base_label}-{slot_id[:8]}" if (uid, base_label) in used_labels else base_label
            suffix = 2
            while (uid, cand_label) in used_labels:
                cand_label = f"{base_label}-{slot_id[:6]}-{suffix}"
                suffix += 1
            used_labels.add((uid, cand_label))
            acc_mode = "pinned" if pkind == "cmsgw_relay" else "n/a"
            created_at = str(row.get("created_at") or "").strip() or now_fallback
            updated_at = str(row.get("updated_at") or "").strip() or created_at
            db.execute(
                """
                INSERT INTO user_credentials (
                    slot_id, user_id, provider_kind, label, account_mode,
                    base_url, default_model, key_masked, nonce_b64, ciphertext_b64,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slot_id, uid, pkind, cand_label, acc_mode,
                    str(row.get("base_url") or ""), str(row.get("default_model") or ""),
                    str(row.get("key_masked") or ""), str(row["nonce_b64"]), str(row["ciphertext_b64"]),
                    created_at, updated_at,
                ),
            )

    ds_cols = table_columns(db, "device_settings")
    if ds_cols:
        alters = (
            ("llm_slot_id", "TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL"),
            ("tts_slot_id", "TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL"),
            ("max_history_turns", "INTEGER NOT NULL DEFAULT 10"),
            ("locale", "TEXT NOT NULL DEFAULT 'zh-TW'"),
            ("clock_24h", "INTEGER NOT NULL DEFAULT 1"),
            ("zero_ai_controls_json", f"TEXT NOT NULL DEFAULT '{_DEFAULT_ZERO_AI_CONTROLS_JSON}'"),
            ("dnd_config_json", f"TEXT NOT NULL DEFAULT '{_DEFAULT_DND_CONFIG_JSON}'"),
        )
        for col, spec in alters:
            if col not in ds_cols:
                db.execute(f"ALTER TABLE device_settings ADD COLUMN {col} {spec}")

        db.execute(
            """
            UPDATE device_settings
            SET llm_slot_id = (
                SELECT uc.slot_id FROM devices d
                JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = device_settings.llm_provider
                WHERE d.devid = device_settings.devid ORDER BY uc.updated_at DESC LIMIT 1
            )
            WHERE llm_slot_id IS NULL AND llm_provider IN ('gemini_ai_studio', 'openai', 'openai_compat')
            """
        )
        db.execute(
            """
            UPDATE device_settings
            SET tts_slot_id = (
                    SELECT uc.slot_id FROM devices d
                    JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = 'gemini_ai_studio'
                    WHERE d.devid = device_settings.devid ORDER BY uc.updated_at DESC LIMIT 1
                ),
                tts_provider = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM devices d
                        JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = 'gemini_ai_studio'
                        WHERE d.devid = device_settings.devid
                    ) THEN 'slot' ELSE 'sherpa_local'
                END
            WHERE tts_provider = 'gemini_ai_studio' AND tts_slot_id IS NULL
            """
        )
        db.execute(
            "UPDATE device_settings SET tts_provider = 'sherpa_local' "
            "WHERE tts_slot_id IS NULL AND tts_provider IN ('auto', 'vertex_gemini', 'vertex_cmsgw', '')"
        )

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS box_alarms (
            alarm_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            devid TEXT NOT NULL REFERENCES devices(devid) ON DELETE CASCADE,
            time_hhmm TEXT NOT NULL,
            repeat_mask TEXT NOT NULL DEFAULT '',
            label TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            synced_at TEXT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_box_alarms_owner_dev ON box_alarms(user_id, devid)")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS box_timers (
            timer_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            devid TEXT NOT NULL REFERENCES devices(devid) ON DELETE CASCADE,
            duration_sec INTEGER NOT NULL,
            fire_at TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'armed' CHECK(status IN ('armed','fired','cancelled')),
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_box_timers_owner_dev ON box_timers(user_id, devid, status)")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS mqtt_devices (
            devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
            product_key TEXT NOT NULL,
            device_name TEXT NOT NULL,
            device_secret TEXT NOT NULL,
            iot_id TEXT NOT NULL,
            sub_topic TEXT NOT NULL,
            last_connected_at TEXT NULL,
            last_seen_at TEXT NULL,
            online INTEGER NOT NULL DEFAULT 0,
            UNIQUE(product_key, device_name)
        )
        """
    )


def apply_v8_migration(db: Any) -> None:
    """Apply idempotent v8 mqtt_devices.last_subscribed_at schema and backfill connected devices."""
    m_cols = table_columns(db, "mqtt_devices")
    if m_cols and "last_subscribed_at" not in m_cols:
        db.execute("ALTER TABLE mqtt_devices ADD COLUMN last_subscribed_at TEXT NULL")
    if table_columns(db, "mqtt_devices"):
        db.execute(
            """
            UPDATE mqtt_devices SET last_subscribed_at = last_connected_at
            WHERE last_connected_at IS NOT NULL AND TRIM(last_connected_at) != '' AND last_subscribed_at IS NULL
            """
        )


def apply_v9_migration(db: Any) -> None:
    """Apply idempotent v9 box_alarms ringtone columns and default silent YouTube start."""
    a_cols = table_columns(db, "box_alarms")
    if a_cols:
        for col, default in (("ringtone_type", "'default'"), ("ringtone_source", "''"), ("ringtone_title", "''")):
            if col not in a_cols:
                db.execute(f"ALTER TABLE box_alarms ADD COLUMN {col} TEXT NOT NULL DEFAULT {default}")
    y_cols = table_columns(db, "ytlite_settings")
    if y_cols and "overrides_json" in y_cols:
        row = db.fetchone("SELECT overrides_json FROM ytlite_settings WHERE settings_key = 'default'")
        if row is not None and row.get("overrides_json"):
            try:
                parsed = json.loads(str(row["overrides_json"]))
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("announce_track_title") is True:
                parsed["announce_track_title"] = False
                db.execute(
                    "UPDATE ytlite_settings SET overrides_json = ? WHERE settings_key = 'default'",
                    (json.dumps(parsed, ensure_ascii=False),),
                )


def apply_v10_migration(db: Any) -> None:
    """Apply idempotent v10 Playback Studio schema (`media_playlists`, items, playback state, play history)."""
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS media_playlists (
            playlist_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            alias TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, name)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_playlists_user ON media_playlists(user_id, pinned DESC, updated_at DESC)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS media_playlist_items (
            item_id TEXT PRIMARY KEY,
            playlist_id TEXT NOT NULL REFERENCES media_playlists(playlist_id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            video_id TEXT NOT NULL,
            title TEXT NOT NULL,
            channel_title TEXT NOT NULL DEFAULT '',
            duration_sec INTEGER NOT NULL DEFAULT 0,
            thumb_url TEXT NOT NULL DEFAULT '',
            added_at TEXT NOT NULL,
            UNIQUE(playlist_id, position)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_playlist_items_pos ON media_playlist_items(playlist_id, position ASC)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS device_playback_state (
            devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
            user_id TEXT NULL REFERENCES users(user_id) ON DELETE SET NULL,
            playlist_id TEXT NULL REFERENCES media_playlists(playlist_id) ON DELETE SET NULL,
            current_index INTEGER NOT NULL DEFAULT 0,
            play_mode TEXT NOT NULL DEFAULT 'sequential' CHECK(play_mode IN ('sequential','repeat_all','repeat_one','shuffle')),
            play_state TEXT NOT NULL DEFAULT 'stopped' CHECK(play_state IN ('playing','paused','stopped')),
            shuffle_order_json TEXT NOT NULL DEFAULT '[]',
            implicit_queue_json TEXT NOT NULL DEFAULT '[]',
            current_video_id TEXT NOT NULL DEFAULT '',
            current_title TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS media_play_history (
            history_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            devid TEXT NOT NULL DEFAULT '',
            video_id TEXT NOT NULL,
            title TEXT NOT NULL,
            channel_title TEXT NOT NULL DEFAULT '',
            duration_sec INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'speaker' CHECK(source IN ('speaker','browser','voice','alarm')),
            played_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_play_history_user ON media_play_history(user_id, played_at DESC)"
    )


def apply_v11_migration(db: Any) -> None:
    """Apply idempotent v11 MCP Agent Onboarding schema (`portal_agents`, credentials, bindings, voice leases, reauth)."""
    sess_cols = table_columns(db, "sessions")
    if sess_cols and "reauth_at" not in sess_cols:
        db.execute("ALTER TABLE sessions ADD COLUMN reauth_at TEXT NULL")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS portal_agents (
            agent_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, display_name)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_portal_agents_user ON portal_agents(user_id, status)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_credentials (
            cred_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES portal_agents(agent_id) ON DELETE CASCADE,
            token_prefix TEXT NOT NULL,
            token_hmac_sha256 TEXT NOT NULL UNIQUE,
            last_used_at TEXT NULL,
            revoked_at TEXT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_creds_agent ON agent_credentials(agent_id, revoked_at)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_device_bindings (
            binding_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL REFERENCES portal_agents(agent_id) ON DELETE CASCADE,
            devid TEXT NOT NULL REFERENCES devices(devid) ON DELETE CASCADE,
            device_locked INTEGER NOT NULL DEFAULT 1,
            scopes_json TEXT NOT NULL DEFAULT '["read","control","media","alarms","voice_takeover"]',
            created_at TEXT NOT NULL,
            UNIQUE(agent_id, devid)
        )
        """
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_bindings_devid ON agent_device_bindings(devid)"
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_voice_leases (
            devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
            agent_id TEXT NOT NULL REFERENCES portal_agents(agent_id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            session_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disconnected')),
            last_heartbeat_at TEXT NOT NULL,
            expires_at TEXT NOT NULL
        )
        """
    )


def apply_v12_migration(db: Any) -> None:
    """Apply idempotent v12 dual-mode alarm columns on box_alarms and alarm_nag_state table."""
    cols = table_columns(db, "box_alarms")
    if cols:
        for col, spec in (
            ("alarm_mode", "TEXT NOT NULL DEFAULT 'announce' CHECK(alarm_mode IN ('announce','nag'))"),
            ("nag_interval_s", "INTEGER NOT NULL DEFAULT 60"),
            ("nag_max_attempts", "INTEGER NOT NULL DEFAULT 10"),
            ("override_dnd", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in cols:
                db.execute(f"ALTER TABLE box_alarms ADD COLUMN {col} {spec}")
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS alarm_nag_state (
            alarm_id TEXT PRIMARY KEY REFERENCES box_alarms(alarm_id) ON DELETE CASCADE,
            devid TEXT NOT NULL,
            user_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'idle' CHECK(status IN ('idle','nagging','acked','capped','suppressed_dnd')),
            last_fired_minute TEXT NOT NULL DEFAULT '',
            started_at TEXT NULL,
            next_nag_at TEXT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            acked_at TEXT NULL,
            ack_reason TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_alarm_nag_state_dev_status ON alarm_nag_state(devid, status, next_nag_at)")


def apply_v13_migration(db: Any) -> None:
    """Apply idempotent v13 SSOT playback state columns on device_playback_state."""
    cols = table_columns(db, "device_playback_state")
    if not cols:
        return
    media_added = "media_state" not in cols
    for col, spec in (
        ("media_state", "TEXT NOT NULL DEFAULT 'idle' CHECK(media_state IN ('idle','playing','paused','stopped','interrupted','error'))"),
        ("state_seq", "INTEGER NOT NULL DEFAULT 0"),
        ("epoch_id", "INTEGER NOT NULL DEFAULT 0"),
        ("interrupt_state", "TEXT NOT NULL DEFAULT 'none' CHECK(interrupt_state IN ('none','wakeup','alarm_local','alarm_nag','tts_broadcast','mcp_voice'))"),
        ("interrupted_by", "TEXT NULL"),
        ("resume_eligible", "INTEGER NOT NULL DEFAULT 0"),
        ("last_intent_id", "TEXT NULL"),
        ("last_source", "TEXT NULL"),
        ("last_speaker_report_at", "REAL NULL"),
        ("error_code", "TEXT NULL"),
    ):
        if col not in cols:
            db.execute(f"ALTER TABLE device_playback_state ADD COLUMN {col} {spec}")
    if media_added:
        db.execute(
            "UPDATE device_playback_state SET media_state = play_state WHERE play_state IN ('playing','paused','stopped')"
        )


def apply_v14_migration(db: Any) -> None:
    """Rebuild user_credentials CHECK constraint to allow vertex_oauth and create oauth_states."""
    if table_columns(db, "user_credentials"):
        kinds_sql = ",".join(f"'{k}'" for k in sorted(_V14_CREDENTIAL_KINDS))
        db.execute("DROP TABLE IF EXISTS user_credentials_new")
        db.execute(
            f"""
            CREATE TABLE user_credentials_new (
                slot_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                provider_kind TEXT NOT NULL CHECK(provider_kind IN ({kinds_sql})),
                label TEXT NOT NULL,
                account_mode TEXT NOT NULL DEFAULT 'pinned' CHECK(account_mode IN ('pinned','gemini_cli_pool','n/a')),
                base_url TEXT NOT NULL DEFAULT '',
                default_model TEXT NOT NULL DEFAULT '',
                key_masked TEXT NOT NULL,
                nonce_b64 TEXT NOT NULL,
                ciphertext_b64 TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, label)
            )
            """
        )
        db.execute(
            """
            INSERT INTO user_credentials_new (
                slot_id, user_id, provider_kind, label, account_mode,
                base_url, default_model, key_masked, nonce_b64, ciphertext_b64,
                created_at, updated_at
            )
            SELECT
                slot_id, user_id, provider_kind, label, account_mode,
                base_url, default_model, key_masked, nonce_b64, ciphertext_b64,
                created_at, updated_at
            FROM user_credentials
            """
        )
        db.execute("DROP TABLE user_credentials")
        db.execute("ALTER TABLE user_credentials_new RENAME TO user_credentials")
        db.execute("CREATE INDEX IF NOT EXISTS idx_user_creds_user ON user_credentials(user_id)")

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            provider_kind TEXT NOT NULL DEFAULT 'vertex_oauth',
            slot_id TEXT NOT NULL DEFAULT '',
            pkce_verifier TEXT NOT NULL,
            project_id TEXT NOT NULL,
            gcp_location TEXT NOT NULL DEFAULT 'us-central1',
            label TEXT NOT NULL DEFAULT '',
            return_to TEXT NOT NULL DEFAULT '/portal/settings?section=ai',
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT NULL
        )
        """
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_states_user_exp ON oauth_states(user_id, expires_at)")
    fk_errors = db.fetchall("PRAGMA foreign_key_check")
    if fk_errors:
        raise RuntimeError(f"v14 migration foreign_key_check failed: {fk_errors}")


def apply_v15_migration(db: Any) -> None:
    """Apply idempotent v15 devices control state columns (last_volume, mic_muted)."""
    d_cols = table_columns(db, "devices")
    if d_cols:
        if "last_volume" not in d_cols:
            db.execute("ALTER TABLE devices ADD COLUMN last_volume INTEGER NULL")
        if "mic_muted" not in d_cols:
            db.execute("ALTER TABLE devices ADD COLUMN mic_muted INTEGER NOT NULL DEFAULT 0")


def _apply_v1_migration(db: Any) -> None:
    for stmt in MIGRATION_V1_STATEMENTS:
        db.execute(stmt)


def run_migrations(db: Any, *, utc_now_iso_fn: Callable[[], str] | None = None) -> int:
    """Apply idempotent schema migrations v1..v15 and restrict DB file mode to 0640."""
    now_fn = utc_now_iso_fn or _default_utc_now_iso
    steps: tuple[tuple[int, Callable[[Any], None]], ...] = (
        (1, _apply_v1_migration),
        (2, apply_v2_migration),
        (3, apply_v3_migration),
        (4, apply_v4_migration),
        (5, apply_v5_migration),
        (6, apply_v6_migration),
        (7, lambda d: apply_v7_migration(d, utc_now_iso_fn=now_fn)),
        (8, apply_v8_migration),
        (9, apply_v9_migration),
        (10, apply_v10_migration),
        (11, apply_v11_migration),
        (12, apply_v12_migration),
        (13, apply_v13_migration),
    )
    with db.transaction():
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        cur_ver = int(db.scalar("SELECT COALESCE(MAX(version), 0) FROM schema_migrations", default=0) or 0)
        for ver, step_fn in steps:
            if cur_ver < ver:
                step_fn(db)
                db.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (ver, now_fn()))
                cur_ver = ver
    if cur_ver < 14:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("PRAGMA legacy_alter_table = ON")
        try:
            with db.transaction():
                apply_v14_migration(db)
                db.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (14, now_fn()))
                cur_ver = 14
        finally:
            db.execute("PRAGMA legacy_alter_table = OFF")
            db.execute("PRAGMA foreign_keys = ON")
    if cur_ver < 15:
        with db.transaction():
            apply_v15_migration(db)
            db.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (15, now_fn()))
            cur_ver = 15
    if not db.is_memory and os.path.isfile(db.db_path):
        try:
            os.chmod(db.db_path, 0o640)
        except OSError:
            pass
    return cur_ver


__all__ = [
    "apply_v10_migration",
    "apply_v11_migration",
    "apply_v12_migration",
    "apply_v13_migration",
    "apply_v14_migration",
    "apply_v15_migration",
    "apply_v7_migration",
    "apply_v8_migration",
    "apply_v9_migration",
    "run_migrations",
    "table_columns",
]
