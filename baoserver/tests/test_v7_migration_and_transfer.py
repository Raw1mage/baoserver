"""Unit tests for T5: migrate-host-slot CLI (TV-8) & Q2 transfer turn_history isolation (TV-4)."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.core.config import BaoConfig
from baoserver.portal.cli import main as portal_cli_main
from baoserver.portal.crypto import ByokCrypto, init_master_key_file
from baoserver.portal.db import PortalDatabase
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


class T5MigrationAndTransferTest(unittest.TestCase):
    def test_tv8_migrate_host_slot_cli_idempotent_and_binds_box(self):
        with tempfile.TemporaryDirectory() as td:
            key_path = os.path.join(td, "cmsgw-ed25519.key")
            priv = Ed25519PrivateKey.generate()
            pem = priv.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ).decode("utf-8")
            with open(key_path, "w", encoding="utf-8") as f:
                f.write(pem)
            os.chmod(key_path, 0o600)

            mkey_path = init_master_key_file(os.path.join(td, "portal-master.key"))
            db_path = os.path.join(td, "portal.db")
            toml_path = os.path.join(td, "legacy.toml")
            with open(toml_path, "w", encoding="utf-8") as f:
                f.write(
                    f'[portal]\ndb_path = "{db_path}"\nmaster_key_file = "{mkey_path}"\n'
                    f'[cmsgw]\nbase_url = "https://gw.example.internal"\nclient_id = "baoserver"\n'
                    f'auth_mode = "ed25519"\ned25519_key_file = "{key_path}"\n'
                    f'pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"\n'
                    f'[gcp]\nproject = "project-79748e66-c07c-48d1-b0b"\nlocation = "us-central1"\n'
                )

            cfg = BaoConfig()
            cfg.portal.db_path = db_path
            rt = PortalRuntime(cfg, master_key=ByokCrypto.from_key_file(mkey_path)._master_key)
            try:
                raw_user = rt.auth.create_user("raw", "RawStrongPass!1", role="owner")
                rt.registry.bind_device("000000000000001", user_id=raw_user.user_id)
            finally:
                rt.close()

            rc1 = portal_cli_main(
                ["migrate-host-slot", "--config", toml_path, "--username", "raw", "--devid", "000000000000001"]
            )
            self.assertEqual(rc1, 0)
            rc2 = portal_cli_main(
                ["migrate-host-slot", "--config", toml_path, "--username", "raw", "--devid", "000000000000001"]
            )
            self.assertEqual(rc2, 0)

            rt2 = PortalRuntime(cfg, master_key=ByokCrypto.from_key_file(mkey_path)._master_key)
            try:
                slots = rt2.credentials.list_slots(raw_user.user_id)
                self.assertEqual(len(slots), 1)
                slot = slots[0]
                self.assertEqual(slot.provider_kind, "cmsgw_relay")
                self.assertEqual(slot.account_mode, "pinned")
                self.assertEqual(slot.pinned_account_id, "gemini-cli-subscription-raw-sob-com-tw--b0b")
                dec = rt2.credentials.resolve_slot(user_id=raw_user.user_id, slot_id=slot.slot_id)
                assert dec is not None
                self.assertEqual(dec.ed25519_private_key_pem.strip(), pem.strip())
                self.assertEqual(dec.gcp_project, "project-79748e66-c07c-48d1-b0b")

                ds = rt2.db.fetchone("SELECT * FROM device_settings WHERE devid = '000000000000001'")
                self.assertEqual(ds["llm_slot_id"], slot.slot_id)
                self.assertEqual(ds["tts_slot_id"], slot.slot_id)
                self.assertEqual(ds["tts_provider"], "slot")
            finally:
                rt2.close()

    def test_tv4_transfer_turn_history_readonly_prior_owner_and_stranger_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                alice = rt.auth.create_user("alice", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob", "BobPass!1234", role="member")
                carol = rt.auth.create_user("carol", "CarolPass!123", role="member")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=alice.user_id)
                rt.history.record_turn(
                    turn_id="t-alice-1",
                    user_id=alice.user_id,
                    devid=devid,
                    transcript="Alice secret",
                    reply_text="Reply A",
                    created_at="2026-12-03T10:00:00Z",
                )
                # Transfer A -> B
                rt.registry.open_transfer_window(devid, actor_user_id=alice.user_id, ttl_s=600)
                issued = rt.pairing.issue_voice_code(devid)
                rt.pairing.claim_device_code(user_id=bob.user_id, code=issued.code)
                rt.history.record_turn(
                    turn_id="t-bob-1",
                    user_id=bob.user_id,
                    devid=devid,
                    transcript="Bob turn",
                    reply_text="Reply B",
                    created_at="2099-01-01T00:00:00Z",
                )

                tok_a, ctx_a = rt.sessions.create_session(alice.user_id)
                tok_b, _ = rt.sessions.create_session(bob.user_id)
                tok_c, _ = rt.sessions.create_session(carol.user_id)

                # Alice retains read-only access ONLY to Alice's rows
                ra = router.handle("GET", f"/api/portal/devices/{devid}/history", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(ra.status, 200)
                da = json.loads(ra.body)
                self.assertEqual([it["turn_id"] for it in da["items"]], ["t-alice-1"])

                # Alice cannot delete or mutate post-transfer
                ra_del = router.handle(
                    "DELETE",
                    f"/api/portal/devices/{devid}/history",
                    {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token},
                )
                self.assertEqual(ra_del.status, 403)

                # Bob sees only post-transfer Bob rows
                rb = router.handle("GET", f"/api/portal/devices/{devid}/history", {"Cookie": f"bao_sid={tok_b}"})
                self.assertEqual(rb.status, 200)
                db_json = json.loads(rb.body)
                self.assertEqual([it["turn_id"] for it in db_json["items"]], ["t-bob-1"])

                # Carol (stranger) is blocked 403
                rc = router.handle("GET", f"/api/portal/devices/{devid}/history", {"Cookie": f"bao_sid={tok_c}"})
                self.assertEqual(rc.status, 403)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
