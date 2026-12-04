"""Unit tests for T6: Per-Box UI SSR/static hygiene, Layer 4 settings & slot ownership, alarms/timers CRUD."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import unittest

from baoserver.core.config import BaoConfig
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


class T6PerBoxSettingsAndControlsTest(unittest.TestCase):
    def test_settings_defaults_slot_ownership_and_alarms_timers_crud_with_idor(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            router = PortalRouter(rt)
            try:
                alice = rt.auth.create_user("alice", "AlicePass!123", role="owner")
                bob = rt.auth.create_user("bob_mem", "BobPass!1234", role="member")
                dev_a = "000000000000001"
                dev_b = "062201830009999"
                rt.registry.bind_device(dev_a, user_id=alice.user_id)
                rt.registry.bind_device(dev_b, user_id=bob.user_id)

                tok_a, ctx_a = rt.sessions.create_session(alice.user_id)
                tok_b, ctx_b = rt.sessions.create_session(bob.user_id)
                hdr_a = {"Cookie": f"bao_sid={tok_a}", "X-CSRF-Token": ctx_a.csrf_token, "Content-Type": "application/json"}
                hdr_b = {"Cookie": f"bao_sid={tok_b}", "X-CSRF-Token": ctx_b.csrf_token, "Content-Type": "application/json"}

                # Newly bound box defaults to sherpa_local TTS and llm_slot_id="none" (Zero-AI)
                r_get = router.handle("GET", f"/api/portal/devices/{dev_a}/settings", {"Cookie": f"bao_sid={tok_a}"})
                self.assertEqual(r_get.status, 200)
                s0 = json.loads(r_get.body)["settings"]
                self.assertEqual(s0["tts_provider"], "sherpa_local")
                self.assertEqual(s0["llm_slot_id"], "none")
                self.assertEqual(s0["tts_slot_id"], "none")
                self.assertEqual(s0["max_history_turns"], 10)
                self.assertEqual(s0["locale"], "zh-TW")
                self.assertTrue(s0["clock_24h"])
                self.assertTrue(s0["zero_ai_controls"]["clock"])
                self.assertEqual(s0["dnd_config"], {"enabled": False, "start_hhmm": "23:00", "end_hhmm": "07:00"})

                # Static JS files served with 200
                for js_name in ("credentials.js", "box_controls.js", "app.js"):
                    r_js = router.handle("GET", f"/portal/static/{js_name}")
                    self.assertEqual(r_js.status, 200, js_name)

                # Bob creates a slot; Alice tries to bind Bob's slot -> 403 PORTAL_TENANT_FORBIDDEN
                r_bob_slot = router.handle(
                    "POST",
                    "/api/portal/credentials/slots",
                    hdr_b,
                    json.dumps(
                        {
                            "provider_kind": "gemini_ai_studio",
                            "label": "Bob Gemini",
                            "api_key": "AIzaSyBobSecretKey1234",
                        }
                    ).encode(),
                )
                self.assertEqual(r_bob_slot.status, 201)
                bob_slot_id = json.loads(r_bob_slot.body)["slot"]["slot_id"]

                r_hijack = router.handle(
                    "PATCH",
                    f"/api/portal/devices/{dev_a}/settings",
                    hdr_a,
                    json.dumps({"llm_slot_id": bob_slot_id}).encode(),
                )
                self.assertEqual(r_hijack.status, 403)
                self.assertEqual(json.loads(r_hijack.body)["error"]["code"], "PORTAL_TENANT_FORBIDDEN")

                # Alice creates her own slot and binds both llm_slot_id & tts_slot_id + Zero-AI/DND
                r_alice_slot = router.handle(
                    "POST",
                    "/api/portal/credentials/slots",
                    hdr_a,
                    json.dumps(
                        {
                            "provider_kind": "gemini_ai_studio",
                            "label": "Alice Gemini",
                            "api_key": "AIzaSyAliceSecret1234",
                        }
                    ).encode(),
                )
                self.assertEqual(r_alice_slot.status, 201)
                alice_slot_id = json.loads(r_alice_slot.body)["slot"]["slot_id"]

                r_upd = router.handle(
                    "PATCH",
                    f"/api/portal/devices/{dev_a}/settings",
                    hdr_a,
                    json.dumps(
                        {
                            "llm_slot_id": alice_slot_id,
                            "tts_provider": "slot",
                            "tts_slot_id": alice_slot_id,
                            "max_history_turns": 6,
                            "locale": "en-US",
                            "clock_24h": False,
                            "zero_ai_controls": {"bluetooth": False},
                            "dnd_config": {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"},
                        }
                    ).encode(),
                )
                self.assertEqual(r_upd.status, 200)
                s1 = json.loads(r_upd.body)["settings"]
                self.assertEqual(s1["llm_slot_id"], alice_slot_id)
                self.assertEqual(s1["tts_provider"], "slot")
                self.assertEqual(s1["tts_slot_id"], alice_slot_id)
                self.assertEqual(s1["max_history_turns"], 6)
                self.assertEqual(s1["locale"], "en-US")
                self.assertFalse(s1["clock_24h"])
                self.assertFalse(s1["zero_ai_controls"]["bluetooth"])
                self.assertTrue(s1["zero_ai_controls"]["volume"])
                self.assertEqual(s1["dnd_config"], {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:30"})

                # Alarms & timers CRUD + IDOR guard
                r_al_add = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/alarms",
                    hdr_a,
                    json.dumps({"time_hhmm": "07:15", "repeat_mask": "weekdays", "label": "Work"}).encode(),
                )
                self.assertEqual(r_al_add.status, 201)
                alarm_id = json.loads(r_al_add.body)["alarm"]["alarm_id"]

                r_al_bob = router.handle("GET", f"/api/portal/devices/{dev_a}/alarms", {"Cookie": f"bao_sid={tok_b}"})
                self.assertEqual(r_al_bob.status, 403)

                r_tm_add = router.handle(
                    "POST",
                    f"/api/portal/devices/{dev_a}/timers",
                    hdr_a,
                    json.dumps({"duration_sec": 180, "label": "Tea"}).encode(),
                )
                self.assertEqual(r_tm_add.status, 201)
                timer_id = json.loads(r_tm_add.body)["timer"]["timer_id"]

                r_tm_del = router.handle("DELETE", f"/api/portal/devices/{dev_a}/timers/{timer_id}", hdr_a)
                self.assertEqual(r_tm_del.status, 200)
                self.assertEqual(json.loads(r_tm_del.body)["timer"]["status"], "cancelled")

                r_al_del = router.handle("DELETE", f"/api/portal/devices/{dev_a}/alarms/{alarm_id}", hdr_a)
                self.assertEqual(r_al_del.status, 200)
            finally:
                rt.close()


if __name__ == "__main__":
    unittest.main()
