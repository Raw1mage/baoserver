"""Unit tests for Layer 3 multi-slot AES-256-GCM CredentialStore vault & inline transports (T4)."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest

from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.agent.base import TurnRequest
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.core.config import BaoConfig
from baoserver.core.conversation import ConversationManager
from baoserver.core.turns import TurnStore
from baoserver.edge import nlu
from baoserver.portal.auth import AuthService
from baoserver.portal.crypto import ByokCrypto, CredentialStore
from baoserver.portal.db import PortalDatabase, PortalValidationError
from baoserver.portal.runtime import PortalRuntime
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

    def test_shared_us_central1_slot_sends_global_for_gemini3_llm_and_us_central1_for_tts(self):
        import base64

        pem = _gen_ed25519_pem()
        sa_json = _gen_rsa_sa_json("proj-shared-42")
        pcm_b64 = base64.b64encode(b"\x01\x00" * 48).decode("ascii")

        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.legacy_single_device = False
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            orig_nlu = (nlu.AGENT, nlu.TURN_STORE, nlu.CONVERSATION, nlu.HOOK, nlu.PORTAL, nlu.DEVICE_ID)
            try:
                owner = rt.auth.create_user("raw", "RawStrongPass!1", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)

                # Single shared cmsgw_relay slot stored with gcp_location="us-central1" (like Host cmsgw Slot)
                relay_slot = rt.credentials.create_slot(
                    user_id=owner.user_id,
                    provider_kind="cmsgw_relay",
                    label="Host cmsgw Slot",
                    base_url="https://cmsgw.example.internal",
                    client_id="baoserver",
                    auth_mode="ed25519",
                    ed25519_private_key_pem=pem,
                    account_mode="pinned",
                    pinned_account_id="gemini-cli-subscription-raw-sob-com-tw--b0b",
                    gcp_project="project-79748e66-c07c-48d1-b0b",
                    gcp_location="us-central1",
                    default_model="gemini-3-flash-preview",
                )
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid=devid,
                    updates={
                        "llm_provider": "vertex",
                        "llm_model": "gemini-3-flash-preview",
                        "llm_slot_id": relay_slot.slot_id,
                        "tts_provider": "slot",
                        "tts_slot_id": relay_slot.slot_id,
                    },
                )

                relay_llm_envelopes: list[dict] = []
                relay_tts_envelopes: list[dict] = []

                def fake_relay_llm_post(url, body, headers, timeout_s, max_bytes):
                    del url, headers, timeout_s, max_bytes
                    relay_llm_envelopes.append(json.loads(body.decode("utf-8")))
                    resp = {"candidates": [{"content": {"role": "model", "parts": [{"text": "你好，今天天氣很好。"}]}}]}
                    return 200, json.dumps(resp).encode("utf-8")

                def fake_relay_tts_post(url, body, headers, timeout_s):
                    del url, headers, timeout_s
                    relay_tts_envelopes.append(json.loads(body.decode("utf-8")))
                    resp = {
                        "candidates": [
                            {"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000;channels=1", "data": pcm_b64}}]}}
                        ]
                    }
                    return 200, json.dumps(resp).encode("utf-8")

                rt._tts_http_post = fake_relay_tts_post
                agent = LlmDirectAgent(api="vertex", model="gemini-3-flash-preview", location="us-central1", weather_key_file="")
                agent._vertex_http_post = fake_relay_llm_post
                nlu.configure(agent=agent, turn_store=TurnStore(), conversation=ConversationManager(), device_id=devid, portal=rt)

                # 1) cmsgw_relay LLM calls send location="global" for both gemini-3-flash-preview & gemini-3.1-pro-preview
                _, m1 = nlu.dispatch_turn(sid="s-g3f", source="h2asr", text="你好", device_id=devid)
                self.assertEqual(m1["turn_status"], "completed")
                self.assertEqual(relay_llm_envelopes[-1]["model"], "gemini-3-flash-preview")
                self.assertEqual(relay_llm_envelopes[-1]["location"], "global")

                rt.settings.update_settings(user_id=owner.user_id, devid=devid, updates={"llm_model": "gemini-3.1-pro-preview"})
                _, m2 = nlu.dispatch_turn(sid="s-g3p", source="h2asr", text="再說一次", device_id=devid)
                self.assertEqual(m2["turn_status"], "completed")
                self.assertEqual(relay_llm_envelopes[-1]["model"], "gemini-3.1-pro-preview")
                self.assertEqual(relay_llm_envelopes[-1]["location"], "global")

                # 2) Same shared cmsgw_relay slot sends location="us-central1" for gemini-2.5-flash-preview-tts
                _, tts_target = rt.resolve_tts_execution(form={"deviceid": devid})
                rt.synthesize_byok_gemini_tts("你好測試", {"_tts_target": tts_target})
                self.assertEqual(relay_tts_envelopes[-1]["model"], "gemini-2.5-flash-preview-tts")
                self.assertEqual(relay_tts_envelopes[-1]["location"], "us-central1")

                # 3) Vault credential test matches live location resolution per model
                t_llm = rt.test_byok_credential(user_id=owner.user_id, provider_id="cmsgw_relay", slot_id=relay_slot.slot_id, model="gemini-3-flash-preview")
                self.assertTrue(t_llm["ok"])
                self.assertEqual(t_llm["location"], "global")
                t_tts = rt.test_byok_credential(user_id=owner.user_id, provider_id="cmsgw_relay", slot_id=relay_slot.slot_id, model="gemini-2.5-flash-preview-tts")
                self.assertTrue(t_tts["ok"])
                self.assertEqual(t_tts["location"], "us-central1")

                # 4) Direct gcp_vertex slot with gcp_location="us-central1" also routes Gemini 3 -> global and TTS -> us-central1
                vertex_slot = rt.credentials.create_slot(
                    user_id=owner.user_id,
                    provider_kind="gcp_vertex",
                    label="Vertex Shared Slot",
                    sa_json=sa_json,
                    gcp_project="proj-shared-42",
                    gcp_location="us-central1",
                    default_model="gemini-3-flash-preview",
                )
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid=devid,
                    updates={"llm_model": "gemini-3-flash-preview", "llm_slot_id": vertex_slot.slot_id, "tts_slot_id": vertex_slot.slot_id},
                )
                sa_urls: list[str] = []

                def fake_sa_llm_post(url, body, headers, timeout_s):
                    del body, headers, timeout_s
                    sa_urls.append(url)
                    return 200, json.dumps({"candidates": [{"content": {"role": "model", "parts": [{"text": "Vertex SA OK"}]}}]}).encode("utf-8")

                def fake_sa_tts_post(url, body, headers, timeout_s):
                    del body, headers, timeout_s
                    sa_urls.append(url)
                    return 200, json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000;channels=1", "data": pcm_b64}}]}}]}).encode("utf-8")

                agent._gemini_http_post = fake_sa_llm_post
                rt._tts_http_post = fake_sa_tts_post
                with mock.patch("baoserver.agent.llm_slot_dispatch.mint_gcp_sa_access_token", return_value=("tok-llm", 9999999999.0)):
                    _, m3 = nlu.dispatch_turn(sid="s-vtx-g3", source="h2asr", text="哈囉", device_id=devid)
                self.assertEqual(m3["turn_status"], "completed")
                self.assertEqual(
                    sa_urls[-1],
                    "https://aiplatform.googleapis.com/v1beta1/projects/proj-shared-42/locations/global/publishers/google/models/gemini-3-flash-preview:generateContent",
                )
                _, tts_vtx_target = rt.resolve_tts_execution(form={"deviceid": devid})
                with mock.patch("baoserver.providers.tts.vertex_gemini.mint_gcp_sa_access_token", return_value=("tok-tts", 9999999999.0)):
                    rt.synthesize_byok_gemini_tts("你好語音", {"_tts_target": tts_vtx_target})
                self.assertEqual(
                    sa_urls[-1],
                    "https://us-central1-aiplatform.googleapis.com/v1beta1/projects/proj-shared-42/locations/us-central1/publishers/google/models/gemini-2.5-flash-preview-tts:generateContent",
                )

                # 5) Legacy non-slot LlmDirectAgent initialized with location="us-central1" + Gemini 3 also sends location="global"
                direct_sent: list[dict] = []

                def fake_direct_post(url, body, headers, timeout_s, max_bytes):
                    del url, headers, timeout_s, max_bytes
                    direct_sent.append(json.loads(body.decode("utf-8")))
                    return 200, json.dumps({"candidates": [{"content": {"role": "model", "parts": [{"text": "Direct OK"}]}}]}).encode("utf-8")

                direct_vc = VertexGenerateContentClient(
                    mode="cmsgw_relay",
                    base_url="https://cmsgw.example.internal",
                    ed25519_key_file="",
                    ed25519_private_key_pem=pem,
                    location="us-central1",
                    model="gemini-3-flash-preview",
                    http_post=fake_direct_post,
                )
                direct_agent = LlmDirectAgent(api="vertex", model="gemini-3-flash-preview", location="us-central1", vertex_client=direct_vc, weather_key_file="")
                direct_agent._handle_vertex(
                    TurnRequest.from_dict(
                        {
                            "turn_id": "t-dir-g3",
                            "device": {"id": devid},
                            "session": {"id": "s-dir"},
                            "transcript": {"text": "hi"},
                            "context": {},
                        }
                    )
                )
                self.assertEqual(direct_sent[-1]["location"], "global")
                self.assertEqual(direct_sent[-1]["model"], "gemini-3-flash-preview")
            finally:
                nlu.configure(agent=orig_nlu[0], turn_store=orig_nlu[1], conversation=orig_nlu[2], hook=orig_nlu[3], device_id=orig_nlu[5], portal=orig_nlu[4])
                rt.close()


if __name__ == "__main__":
    unittest.main()
