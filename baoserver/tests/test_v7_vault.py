"""Unit tests for Layer 3 multi-slot AES-256-GCM CredentialStore vault & inline transports (T4)."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent.base import TurnRequest
from baoserver.portal.auth import AuthService
from baoserver.portal.crypto import ByokCrypto, CredentialStore
from baoserver.portal.db import PortalDatabase, PortalValidationError
from baoserver.providers.tts.vertex_gemini import VertexGeminiTtsProvider
from baoserver.providers.vertex_transport import VertexGenerateContentClient


def _gen_ed25519_pem() -> str:
    priv = Ed25519PrivateKey.generate()
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


def _gen_rsa_sa_json(project_id: str = "proj-user-123") -> str:
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return json.dumps(
        {
            "type": "service_account",
            "project_id": project_id,
            "private_key_id": "kid-test-1",
            "private_key": pem,
            "client_email": f"bot@{project_id}.iam.gserviceaccount.com",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


class V7MultiSlotVaultTest(unittest.TestCase):
    def test_multi_slot_all_five_provider_kinds_and_unique_labels(self):
        with tempfile.TemporaryDirectory() as td:
            db = PortalDatabase(os.path.join(td, "portal.db"))
            try:
                auth = AuthService(db)
                alice = auth.create_user("alice", "AlicePass!123", role="owner")
                bob = auth.create_user("bob_mem", "BobPass!123", role="member")
                store = CredentialStore(db, ByokCrypto(secrets.token_bytes(32)))

                pem = _gen_ed25519_pem()
                sa_json = _gen_rsa_sa_json("proj-alice-99")

                s1 = store.create_slot(
                    user_id=alice.user_id,
                    provider_kind="cmsgw_relay",
                    label="Work cmsgw pinned",
                    base_url="https://gw.example.internal",
                    client_id="baoserver",
                    auth_mode="ed25519",
                    ed25519_private_key_pem=pem,
                    account_mode="pinned",
                    pinned_account_id="acc-work-1",
                    gcp_project="proj-work-1",
                )
                s2 = store.create_slot(
                    user_id=alice.user_id,
                    provider_kind="cmsgw_relay",
                    label="Pool cmsgw",
                    base_url="https://gw.example.internal",
                    client_id="poolcli",
                    auth_mode="ed25519",
                    ed25519_private_key_pem=pem,
                    account_mode="gemini_cli_pool",
                )
                s3 = store.create_slot(
                    user_id=alice.user_id,
                    provider_kind="gcp_vertex",
                    label="My Vertex SA",
                    sa_json=sa_json,
                    gcp_location="us-central1",
                )
                s4 = store.create_slot(
                    user_id=alice.user_id,
                    provider_kind="gemini_ai_studio",
                    label="AI Studio Free",
                    api_key="AIzaSyTestSlotKey987654",
                )
                s5 = store.create_slot(
                    user_id=alice.user_id,
                    provider_kind="openai_compat",
                    label="Local vLLM",
                    base_url="https://vllm.local/v1",
                    api_key="sk-local-1234567890",
                    default_model="qwen2.5-32b",
                )

                # Duplicate label for same user rejected
                with self.assertRaises(PortalValidationError):
                    store.create_slot(
                        user_id=alice.user_id,
                        provider_kind="openai",
                        label="Local vLLM",
                        api_key="sk-dup-1234567890",
                    )

                # Same label allowed for Bob (tenant-scoped)
                b1 = store.create_slot(
                    user_id=bob.user_id,
                    provider_kind="openai",
                    label="Local vLLM",
                    api_key="sk-bob-1234567890",
                )
                self.assertEqual(len(store.list_slots(alice.user_id)), 5)
                self.assertIsNone(store.resolve_slot(user_id=bob.user_id, slot_id=s1.slot_id))
                self.assertIsNotNone(store.resolve_slot(user_id=bob.user_id, slot_id=b1.slot_id))

                # Inline PEM & SA never appear in MaskedCredential JSON or __repr__
                dump_str = json.dumps([x.to_dict() for x in store.list_slots(alice.user_id)])
                self.assertNotIn("PRIVATE KEY", dump_str)
                self.assertNotIn("AIzaSyTestSlotKey987654", dump_str)
                self.assertNotIn("sk-local-1234567890", dump_str)

                dec1 = store.resolve_slot(user_id=alice.user_id, slot_id=s1.slot_id)
                assert dec1 is not None
                self.assertEqual(dec1.ed25519_private_key_pem.strip(), pem.strip())
                self.assertEqual(dec1.account_mode, "pinned")
                self.assertEqual(dec1.pinned_account_id, "acc-work-1")
                self.assertNotIn("PRIVATE KEY", repr(dec1))

                dec2 = store.resolve_slot(user_id=alice.user_id, slot_id=s2.slot_id)
                assert dec2 is not None
                self.assertEqual(dec2.account_mode, "gemini_cli_pool")

                dec3 = store.resolve_slot(user_id=alice.user_id, slot_id=s3.slot_id)
                assert dec3 is not None
                self.assertEqual(dec3.gcp_project, "proj-alice-99")
                self.assertIn("private_key", dec3.sa_json)

                # Partial update preserves secrets cleanly
                upd = store.update_slot(
                    user_id=alice.user_id,
                    slot_id=s4.slot_id,
                    label="AI Studio Paid",
                    default_model="gemini-2.5-flash",
                )
                self.assertEqual(upd.label, "AI Studio Paid")
                dec4 = store.resolve_slot(user_id=alice.user_id, slot_id=s4.slot_id)
                assert dec4 is not None
                self.assertEqual(dec4.api_key, "AIzaSyTestSlotKey987654")
            finally:
                db.close()

    def test_inline_ed25519_pem_and_sa_json_transports(self):
        pem = _gen_ed25519_pem()
        seen_headers: list[dict[str, str]] = []

        def fake_post(url: str, body: bytes, headers: dict[str, str], timeout: float, max_bytes: int):
            del url, body, timeout, max_bytes
            seen_headers.append(dict(headers))
            payload = {"candidates": [{"content": {"role": "model", "parts": [{"text": "inline ok"}]}}]}
            return 200, json.dumps(payload).encode("utf-8")

        client_pinned = VertexGenerateContentClient(
            mode="cmsgw_relay",
            base_url="https://gw.example.internal",
            client_id="alicecli",
            auth_mode="ed25519",
            ed25519_key_file="/nonexistent/never-touched.key",
            ed25519_private_key_pem=pem,
            account_mode="pinned",
            pinned_account_id="acc-pinned-22",
            strict_project_pin=False,
            project="proj-user-55",
            http_post=fake_post,
        )
        ok, err = client_pinned.probe()
        self.assertTrue(ok, err)
        res = client_pinned.generate_content({"contents": []})
        self.assertIn("candidates", res)
        self.assertEqual(seen_headers[-1]["X-Ext-Client"], "alicecli")
        self.assertEqual(seen_headers[-1]["X-Ext-Account"], "acc-pinned-22")
        self.assertIn("X-Ext-Sig", seen_headers[-1])

        client_pool = VertexGenerateContentClient(
            mode="cmsgw_relay",
            base_url="https://gw.example.internal",
            client_id="poolcli",
            auth_mode="ed25519",
            ed25519_key_file="",
            ed25519_private_key_pem=pem,
            account_mode="gemini_cli_pool",
            strict_project_pin=False,
            project="",
            http_post=fake_post,
        )
        client_pool.generate_content({"contents": []})
        self.assertEqual(seen_headers[-1]["X-Ext-Account-Mode"], "gemini_cli_pool")
        self.assertNotIn("X-Ext-Account", seen_headers[-1])

        # VertexGeminiTtsProvider with inline gcp_sa_json succeeds probe without disk SA file
        sa_json = _gen_rsa_sa_json("proj-tts-77")
        tts = VertexGeminiTtsProvider(
            transport="vertex_sa",
            project="proj-tts-77",
            gcp_sa_file="/nonexistent/sa.json",
            gcp_sa_json=sa_json,
        )
        ok_tts, err_tts = tts.probe()
        self.assertTrue(ok_tts, err_tts)


if __name__ == "__main__":
    unittest.main()
