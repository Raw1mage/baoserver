"""Unit tests for SQLite v7 migration idempotency and schema extensions (T3)."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest

from baoserver.portal.crypto import ByokCrypto
from baoserver.portal.db import (
    PortalDatabase,
    _MIGRATION_V1_STATEMENTS,
    _apply_v2_migration,
    _apply_v3_migration,
    _apply_v4_migration,
    _apply_v5_migration,
    _apply_v6_migration,
    run_migrations,
)


class V7MigrationTest(unittest.TestCase):
    def test_v6_to_v7_migration_idempotent_and_preserves_provider_credentials(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "v6upgrade.db")
            db = PortalDatabase(db_path, auto_migrate=False)
            try:
                with db.transaction():
                    db.execute(
                        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                    )
                    for stmt in _MIGRATION_V1_STATEMENTS:
                        db.execute(stmt)
                    _apply_v2_migration(db)
                    _apply_v3_migration(db)
                    _apply_v4_migration(db)
                    _apply_v5_migration(db)
                    _apply_v6_migration(db)
                    for v in (1, 2, 3, 4, 5, 6):
                        db.execute("INSERT INTO schema_migrations VALUES (?, '2026-12-03T00:00:00Z')", (v,))

                    db.execute(
                        "INSERT INTO users (user_id, username, password_hash, role, host_quota_entitled, ytlite_entitled, created_at) "
                        "VALUES ('u-raw', 'raw', 'h', 'owner', 1, 1, '2026-12-03T00:00:00Z')"
                    )
                    db.execute(
                        "INSERT INTO devices (devid, owner_user_id, nickname, bound_at) "
                        "VALUES ('000000000000001', 'u-raw', 'Living Room', '2026-12-03T00:00:00Z')"
                    )
                    crypto = ByokCrypto(b"\x11" * 32)
                    nonce_b64, ct_b64 = crypto.encrypt_secret(user_id="u-raw", provider_id="gemini_ai_studio", plaintext="AIzaSyTestKeyValue1234")
                    db.execute(
                        """
                        INSERT INTO provider_credentials (
                            id, user_id, provider_id, base_url, key_masked, nonce_b64, ciphertext_b64, created_at, updated_at, label, default_model
                        )
                        VALUES ('cred-1', 'u-raw', 'gemini_ai_studio', '', 'AIza...1234', ?, ?, '2026-12-03T00:00:00Z', '2026-12-03T00:00:00Z', '', 'gemini-2.5-flash')
                        """,
                        (nonce_b64, ct_b64),
                    )
                    db.execute(
                        """
                        INSERT INTO device_settings (
                            devid, tts_provider, tts_voice, tts_speed, llm_provider, llm_model, system_prompt, default_county, save_history, updated_at
                        )
                        VALUES ('000000000000001', 'vertex_gemini', 'Kore', 1.1, 'gemini_ai_studio', 'gemini-2.5-flash', '', '臺北市', 1, '2026-12-03T00:00:00Z')
                        """
                    )

                self.assertEqual(run_migrations(db), 15)
                self.assertEqual(run_migrations(db), 15)
                vers = [r["version"] for r in db.fetchall("SELECT version FROM schema_migrations ORDER BY version")]
                self.assertEqual(vers, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])

                uc = db.fetchone("SELECT * FROM user_credentials WHERE slot_id = 'cred-1'")
                self.assertIsNotNone(uc)
                self.assertEqual(uc["user_id"], "u-raw")
                self.assertEqual(uc["provider_kind"], "gemini_ai_studio")
                self.assertEqual(uc["label"], "gemini_ai_studio")
                self.assertEqual(uc["account_mode"], "n/a")
                self.assertEqual(uc["default_model"], "gemini-2.5-flash")

                ds = db.fetchone("SELECT * FROM device_settings WHERE devid = '000000000000001'")
                self.assertEqual(ds["llm_slot_id"], "cred-1")
                self.assertEqual(ds["tts_provider"], "sherpa_local")
                self.assertIsNone(ds["tts_slot_id"])
                self.assertEqual(ds["max_history_turns"], 10)
                self.assertEqual(ds["locale"], "zh-TW")
                self.assertEqual(ds["clock_24h"], 1)
                zctl = json.loads(ds["zero_ai_controls_json"])
                self.assertTrue(all(zctl[k] is True for k in ("volume", "clock", "bluetooth", "playback", "sleep_timer", "alarms_timers")))
                dnd = json.loads(ds["dnd_config_json"])
                self.assertEqual(dnd, {"enabled": False, "start_hhmm": "23:00", "end_hhmm": "07:00"})

                tables = {r["name"] for r in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")}
                for req in ("user_credentials", "box_alarms", "box_timers", "mqtt_devices"):
                    self.assertIn(req, tables)
            finally:
                db.close()

    def test_v7_to_v8_mqtt_devices_backfills_only_connected_devices(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "portal-v7.db")
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
                    INSERT INTO schema_migrations VALUES (1,'t'),(2,'t'),(3,'t'),(4,'t'),(5,'t'),(6,'t'),(7,'t');
                    CREATE TABLE devices (devid TEXT PRIMARY KEY, owner_user_id TEXT NULL, nickname TEXT NOT NULL DEFAULT '', legacy_mode INTEGER NOT NULL DEFAULT 0, bound_at TEXT NOT NULL DEFAULT '');
                    INSERT INTO devices VALUES ('dev-conn', NULL, '', 0, ''), ('dev-fresh', NULL, '', 0, '');
                    CREATE TABLE mqtt_devices (
                        devid TEXT PRIMARY KEY REFERENCES devices(devid) ON DELETE CASCADE,
                        product_key TEXT NOT NULL, device_name TEXT NOT NULL, device_secret TEXT NOT NULL,
                        iot_id TEXT NOT NULL, sub_topic TEXT NOT NULL,
                        last_connected_at TEXT NULL, last_seen_at TEXT NULL, online INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO mqtt_devices VALUES ('dev-conn','pk','dev-conn','sec','iot1','/pk/dev-conn/data','2026-12-04T10:00:00Z','2026-12-04T10:00:00Z',1);
                    INSERT INTO mqtt_devices VALUES ('dev-fresh','pk','dev-fresh','sec2','iot2','/pk/dev-fresh/data',NULL,NULL,0);
                    """
                )
                conn.commit()
            finally:
                conn.close()

            db = PortalDatabase(db_path)
            try:
                self.assertEqual(run_migrations(db), 15)
                r_conn = db.fetchone("SELECT last_subscribed_at FROM mqtt_devices WHERE devid = 'dev-conn'")
                r_fresh = db.fetchone("SELECT last_subscribed_at FROM mqtt_devices WHERE devid = 'dev-fresh'")
                self.assertEqual(r_conn["last_subscribed_at"], "2026-12-04T10:00:00Z")
                self.assertIsNone(r_fresh["last_subscribed_at"])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
