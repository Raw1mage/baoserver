"""Unit tests for baoserver.core.config (task 0.2)."""
from __future__ import annotations

import os
import tempfile
import unittest

from baoserver.core.config import (
    BaoConfig,
    ConfigError,
    SecretPermissionError,
    extract_legacy_host_slot,
    load_config,
    parse_host_port,
)


class ConfigLoaderTest(unittest.TestCase):
    def test_example_toml_loads(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        ex = os.path.join(repo_root, "baoserver", "config", "example.toml")
        cfg = load_config(ex, require_config=True)
        self.assertEqual(cfg.listen.mode, "mux")
        self.assertEqual(cfg.listen.mux, "0.0.0.0:8120")
        self.assertEqual(
            cfg.listen.direct,
            ["0.0.0.0:443", "0.0.0.0:80", "0.0.0.0:8888", "0.0.0.0:8003"],
        )
        self.assertEqual(cfg.health.port, 8121)
        self.assertEqual(cfg.stt.provider, "sensevoice_local")
        self.assertEqual(cfg.tts.provider, "sherpa_vits")
        self.assertAlmostEqual(cfg.tts.speed, 1.25)
        self.assertTrue(cfg.strict_multi_tenant)
        self.assertEqual(cfg.gcp.project, "")
        self.assertEqual(cfg.gcp.sa_file, "")
        self.assertEqual(cfg.gcp.location, "us-central1")
        self.assertEqual(cfg.cmsgw.client_id, "")
        self.assertEqual(cfg.cmsgw.ed25519_key_file, "")
        self.assertEqual(cfg.cmsgw.pinned_account_id, "")
        self.assertEqual(cfg.tts.project, "")
        self.assertEqual(cfg.tts.gcp_sa_file, "")
        self.assertFalse(cfg.mqtt_broker.enabled)
        self.assertEqual(cfg.mqtt_broker.port, 1883)
        self.assertEqual(cfg.mqtt_broker.product_key, "a1baoserver")
        self.assertTrue(cfg.tts.header_per_chunk)
        self.assertEqual(cfg.tts.chunk_max_chars, 60)
        self.assertEqual(cfg.tts.first_chunk_max_chars, 60)
        self.assertEqual(cfg.tts.single_chunk_max_chars, 35)
        self.assertEqual(BaoConfig().tts.first_chunk_max_chars, 28)
        self.assertTrue(os.path.basename(cfg.agent.rules_file) == "rules.json")
        self.assertEqual(cfg.agent.adapter, "rules")
        self.assertEqual(cfg.agent.echo_prefix, "")
        self.assertEqual(cfg.agent.turn_ttl_s, 600.0)
        self.assertEqual(cfg.agent.turn_max_entries, 1024)
        self.assertEqual(cfg.device.final_time_out_ms, 12000)
        self.assertEqual(cfg.device.send_margin_ms, 1200)
        self.assertEqual(cfg.device.late_ttl_s, 600.0)
        self.assertEqual(cfg.weather.api_key_file, "/etc/baoserver/weather.key")
        self.assertEqual(cfg.llm_direct.api, "vertex")
        self.assertEqual(cfg.llm_direct.model, "gemini-3-flash-preview")
        self.assertEqual(cfg.llm_direct.location, "global")
        self.assertEqual(cfg.llm_direct.thinking_level, "minimal")

    def test_missing_required_config_raises(self):
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/baoserver-missing.toml", require_config=True)

    def test_secrets_env_permission_guard(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = os.path.join(td, "secrets.env")
            with open(env_path, "w", encoding="utf-8") as f:
                f.write("CMSAI_HOOK_TOKEN=test-token\n")
            os.chmod(env_path, 0o644)

            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[listen]\nmode = "mux"\n')

            with self.assertRaises(SecretPermissionError):
                load_config(toml_path, require_config=True)

            os.chmod(env_path, 0o600)
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.secrets.get("CMSAI_HOOK_TOKEN"), "test-token")

    def test_secret_key_file_permission_guard(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = os.path.join(td, "leaf.key")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write("not-a-real-key\n")
            os.chmod(key_path, 0o644)

            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[tls]\nkey_file = "leaf.key"\n')

            with self.assertRaises(SecretPermissionError):
                load_config(toml_path, require_config=True)

            os.chmod(key_path, 0o600)
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.secret_files.get("tls.key_file"), key_path)

    def test_gcp_sa_file_permission_guard(self):
        with tempfile.TemporaryDirectory() as td:
            sa_path = os.path.join(td, "gcp-sa.json")
            with open(sa_path, "w", encoding="utf-8") as f:
                f.write("{}\n")
            os.chmod(sa_path, 0o644)

            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[gcp]\nsa_file = "gcp-sa.json"\n[tts]\nprovider = "vertex_gemini"\n')

            with self.assertRaises(SecretPermissionError):
                load_config(toml_path, require_config=True)

            os.chmod(sa_path, 0o600)
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.secret_files.get("gcp.sa_file"), sa_path)
            self.assertEqual(cfg.tts.provider, "vertex_gemini")

    def test_cmsgw_ed25519_key_file_permission_guard(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = os.path.join(td, "cmsgw-ed25519.key")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write("not-a-real-ed25519-key\n")
            os.chmod(key_path, 0o644)

            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[cmsgw]\n'
                    'base_url = "http://cmsgw.local:1080"\n'
                    'auth_mode = "ed25519"\n'
                    'ed25519_key_file = "cmsgw-ed25519.key"\n'
                )

            with self.assertRaises(SecretPermissionError):
                load_config(toml_path, require_config=True)

            os.chmod(key_path, 0o600)
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.secret_files.get("cmsgw.ed25519_key_file"), key_path)
            self.assertEqual(cfg.cmsgw.auth_mode, "ed25519")

    def test_empty_weather_api_key_file_clears_default(self):
        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write('[weather]\napi_key_file = ""\n')
            cfg = load_config(toml_path, require_config=True)
            self.assertEqual(cfg.weather.api_key_file, "")

    def test_parse_host_port(self):
        self.assertEqual(parse_host_port("0.0.0.0:8120"), ("0.0.0.0", 8120))
        self.assertEqual(parse_host_port("443"), ("0.0.0.0", 443))
        self.assertEqual(parse_host_port("[::]:8003"), ("::", 8003))
        with self.assertRaises(ConfigError):
            parse_host_port("0.0.0.0:99999")

    def test_tv1_strict_multi_tenant_rejects_host_tenant_keys_and_extracts_legacy_slot(self):
        with tempfile.TemporaryDirectory() as td:
            toml_path = os.path.join(td, "legacy.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[portal]\nstrict_multi_tenant = true\n'
                    '[cmsgw]\nbase_url = "https://gw.example"\npinned_account_id = "acc-1"\n'
                    '[gcp]\nproject = "proj-1"\n'
                )
            with self.assertRaises(ConfigError) as ctx:
                load_config(toml_path, require_config=True)
            self.assertIn("HOST_TENANT_KEY_FORBIDDEN", str(ctx.exception))

            legacy = extract_legacy_host_slot(toml_path)
            self.assertEqual(legacy["cmsgw"]["pinned_account_id"], "acc-1")
            self.assertEqual(legacy["gcp"]["project"], "proj-1")

    def test_mqtt_broker_and_tts_local_runtime_config(self):
        with tempfile.TemporaryDirectory() as td:
            cert_path = os.path.join(td, "mqtt.pem")
            key_path = os.path.join(td, "mqtt.key")
            with open(cert_path, "w", encoding="utf-8") as f:
                f.write("CERT\n")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write("KEY\n")
            os.chmod(key_path, 0o600)
            toml_path = os.path.join(td, "baoserver.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    '[mqtt_broker]\n'
                    'enabled = true\n'
                    'port = 2883\n'
                    'product_key = "a1testprod"\n'
                    'endpoint_host = "mqtt.example.local"\n'
                    'tls_cert_file = "mqtt.pem"\n'
                    'tls_key_file = "mqtt.key"\n'
                    '[tts_local_runtime]\n'
                    'provider = "sherpa_vits"\n'
                    'speed = 1.15\n'
                )
            cfg = load_config(toml_path, require_config=True, strict_multi_tenant=True)
            self.assertTrue(cfg.mqtt_broker.enabled)
            self.assertEqual(cfg.mqtt_broker.port, 2883)
            self.assertEqual(cfg.mqtt_broker.product_key, "a1testprod")
            self.assertEqual(cfg.mqtt_broker.endpoint_host, "mqtt.example.local")
            self.assertEqual(cfg.secret_files.get("mqtt_broker.tls_key_file"), key_path)
            self.assertAlmostEqual(cfg.tts.speed, 1.15)


if __name__ == "__main__":
    unittest.main()
