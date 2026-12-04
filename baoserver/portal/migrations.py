"""Portal database v7 migration helper (split cleanly from db.py to keep LOC modular)."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from baoserver.portal.db import PortalDatabase

_DEFAULT_ZERO_AI_CONTROLS_JSON = (
    '{"volume":true,"clock":true,"bluetooth":true,"playback":true,"sleep_timer":true,"alarms_timers":true}'
)
_DEFAULT_DND_CONFIG_JSON = '{"enabled":false,"start_hhmm":"23:00","end_hhmm":"07:00"}'
_V7_CREDENTIAL_KINDS = frozenset({"cmsgw_relay", "gcp_vertex", "gemini_ai_studio", "openai", "openai_compat"})


def table_columns(db: PortalDatabase, table_name: str) -> set[str]:
    """Return existing column names for a SQLite table."""
    rows = db.fetchall(f"PRAGMA table_info({table_name})")
    return {str(r["name"]) for r in rows if r.get("name")}


def apply_v8_migration(db: PortalDatabase) -> None:
    """Apply idempotent v8 mqtt_devices.last_subscribed_at schema and backfill connected devices."""
    m_cols = table_columns(db, "mqtt_devices")
    if m_cols and "last_subscribed_at" not in m_cols:
        db.execute("ALTER TABLE mqtt_devices ADD COLUMN last_subscribed_at TEXT NULL")
    if table_columns(db, "mqtt_devices"):
        db.execute(
            """
            UPDATE mqtt_devices
            SET last_subscribed_at = last_connected_at
            WHERE last_connected_at IS NOT NULL
              AND TRIM(last_connected_at) != ''
              AND last_subscribed_at IS NULL
            """
        )


def apply_v7_migration(db: PortalDatabase, *, utc_now_iso_fn) -> None:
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

    # Losslessly copy existing v2..v6 provider_credentials rows into user_credentials.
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
            slot_id = str(row["id"])
            uid = str(row["user_id"])
            pkind = str(row["provider_id"] or "").strip().lower()
            if pkind not in _V7_CREDENTIAL_KINDS:
                continue
            already = db.fetchone("SELECT slot_id FROM user_credentials WHERE slot_id = ?", (slot_id,))
            if already is not None:
                continue
            base_label = str(row.get("label") or "").strip() or pkind
            cand_label = base_label
            if (uid, cand_label) in used_labels:
                cand_label = f"{base_label}-{slot_id[:8]}"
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
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slot_id,
                    uid,
                    pkind,
                    cand_label,
                    acc_mode,
                    str(row.get("base_url") or ""),
                    str(row.get("default_model") or ""),
                    str(row.get("key_masked") or ""),
                    str(row["nonce_b64"]),
                    str(row["ciphertext_b64"]),
                    created_at,
                    updated_at,
                ),
            )

    ds_cols = table_columns(db, "device_settings")
    if ds_cols:
        if "llm_slot_id" not in ds_cols:
            db.execute(
                "ALTER TABLE device_settings ADD COLUMN llm_slot_id TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL"
            )
        if "tts_slot_id" not in ds_cols:
            db.execute(
                "ALTER TABLE device_settings ADD COLUMN tts_slot_id TEXT NULL REFERENCES user_credentials(slot_id) ON DELETE SET NULL"
            )
        if "max_history_turns" not in ds_cols:
            db.execute("ALTER TABLE device_settings ADD COLUMN max_history_turns INTEGER NOT NULL DEFAULT 10")
        if "locale" not in ds_cols:
            db.execute("ALTER TABLE device_settings ADD COLUMN locale TEXT NOT NULL DEFAULT 'zh-TW'")
        if "clock_24h" not in ds_cols:
            db.execute("ALTER TABLE device_settings ADD COLUMN clock_24h INTEGER NOT NULL DEFAULT 1")
        if "zero_ai_controls_json" not in ds_cols:
            db.execute(
                f"ALTER TABLE device_settings ADD COLUMN zero_ai_controls_json TEXT NOT NULL DEFAULT '{_DEFAULT_ZERO_AI_CONTROLS_JSON}'"
            )
        if "dnd_config_json" not in ds_cols:
            db.execute(
                f"ALTER TABLE device_settings ADD COLUMN dnd_config_json TEXT NOT NULL DEFAULT '{_DEFAULT_DND_CONFIG_JSON}'"
            )

        # Link existing BYOK LLM boxes cleanly to matching migrated user_credentials slot when present.
        db.execute(
            """
            UPDATE device_settings
            SET llm_slot_id = (
                SELECT uc.slot_id
                FROM devices d
                JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = device_settings.llm_provider
                WHERE d.devid = device_settings.devid
                ORDER BY uc.updated_at DESC
                LIMIT 1
            )
            WHERE llm_slot_id IS NULL
              AND llm_provider IN ('gemini_ai_studio', 'openai', 'openai_compat')
            """
        )
        # Preserve existing gemini_ai_studio TTS selection when user has a migrated slot; otherwise default sherpa_local.
        db.execute(
            """
            UPDATE device_settings
            SET tts_slot_id = (
                    SELECT uc.slot_id
                    FROM devices d
                    JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = 'gemini_ai_studio'
                    WHERE d.devid = device_settings.devid
                    ORDER BY uc.updated_at DESC
                    LIMIT 1
                ),
                tts_provider = CASE
                    WHEN EXISTS (
                        SELECT 1
                        FROM devices d
                        JOIN user_credentials uc ON uc.user_id = d.owner_user_id AND uc.provider_kind = 'gemini_ai_studio'
                        WHERE d.devid = device_settings.devid
                    ) THEN 'slot'
                    ELSE 'sherpa_local'
                END
            WHERE tts_provider = 'gemini_ai_studio' AND tts_slot_id IS NULL
            """
        )
        db.execute(
            """
            UPDATE device_settings
            SET tts_provider = 'sherpa_local'
            WHERE tts_slot_id IS NULL AND tts_provider IN ('auto', 'vertex_gemini', 'vertex_cmsgw', '')
            """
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


def apply_v9_migration(db: PortalDatabase) -> None:
    """Apply idempotent v9 box_alarms ringtone columns and default silent YouTube start."""
    a_cols = table_columns(db, "box_alarms")
    if a_cols:
        if "ringtone_type" not in a_cols:
            db.execute("ALTER TABLE box_alarms ADD COLUMN ringtone_type TEXT NOT NULL DEFAULT 'default'")
        if "ringtone_source" not in a_cols:
            db.execute("ALTER TABLE box_alarms ADD COLUMN ringtone_source TEXT NOT NULL DEFAULT ''")
        if "ringtone_title" not in a_cols:
            db.execute("ALTER TABLE box_alarms ADD COLUMN ringtone_title TEXT NOT NULL DEFAULT ''")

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
