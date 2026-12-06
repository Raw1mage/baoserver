"""Unit & real TLSv1.2 loopback integration tests for T8/T9 (MqttDownlinkBroker, pushServiceRegister, PushProtocol, Portal UI)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import ipaddress
import json
import os
import secrets
import socket
import ssl
import struct
import tempfile
import time
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from baoserver.core.config import BaoConfig
from baoserver.edge import nlu, stubs
from baoserver.edge.http1 import Request
from baoserver.edge.mqtt_broker import (
    MqttDownlinkBroker,
    check_tls_san,
    encode_mqtt_str,
    encode_remaining_length,
    parse_publish_packet,
    read_mqtt_packet,
)
from baoserver.ops.health import HealthTracker
from baoserver.portal.mqtt_store import compute_aliyun_hmacsha1_password
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.web_app import PortalRouter


def _write_san_cert(tmp_dir: str, *, san_hosts: list[str], prefix: str = "") -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, san_hosts[0] if san_hosts else "localhost")])
    san_entries: list[x509.GeneralName] = [x509.DNSName(h) for h in san_hosts]
    san_entries.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = os.path.join(tmp_dir, f"{prefix}mqtt-cert.pem")
    key_path = os.path.join(tmp_dir, f"{prefix}mqtt-key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    os.chmod(key_path, 0o600)
    return cert_path, key_path


def _mqtt_connect_packet(client_id: str, username: str, password: str, keepalive: int = 60) -> bytes:
    var = bytearray()
    var.extend(encode_mqtt_str("MQTT"))
    var.append(4)  # v3.1.1
    var.append(0xC2)  # username + password + clean_session
    var.extend(struct.pack("!H", keepalive))
    pay = bytearray()
    pay.extend(encode_mqtt_str(client_id))
    pay.extend(encode_mqtt_str(username))
    pay.extend(encode_mqtt_str(password))
    body = bytes(var) + bytes(pay)
    return bytes([0x10]) + encode_remaining_length(len(body)) + body


def _mqtt_subscribe_packet(packet_id: int, topic: str, qos: int = 1) -> bytes:
    body = struct.pack("!H", packet_id) + encode_mqtt_str(topic) + bytes([qos & 0x03])
    return bytes([0x82]) + encode_remaining_length(len(body)) + body


def _mqtt_puback_packet(packet_id: int) -> bytes:
    return struct.pack("!BBH", 0x40, 0x02, packet_id)


def _login_session(router: PortalRouter, username: str, password: str) -> tuple[str, str]:
    r_login = router.handle(
        "POST",
        "/api/portal/auth/login",
        {"Content-Type": "application/json"},
        json.dumps({"username": username, "password": password}).encode("utf-8"),
    )
    assert r_login.status == 200
    ck_parts = [sc.split(";", 1)[0].strip() for sc in (r_login.cookies or [])]
    csrf = str(json.loads(r_login.body).get("csrf_token") or "")
    return "; ".join(ck_parts), csrf


def _wait_until(predicate, *, timeout_s: float = 5.0, interval_s: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


class T8T9MqttBrokerAndRemoteControlTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orig_alarms = stubs.ALARMS_LIST_PROVIDER
        self.orig_mqtt_reg = stubs.MQTT_REGISTER_PROVIDER

    def tearDown(self) -> None:
        stubs.configure_stubs(
            alarms_provider=self.orig_alarms,
            mqtt_register_provider=self.orig_mqtt_reg,
        )

    def test_tv9_tls_mqtt_auth_subscribe_pushprotocol_and_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            pk = "a1testbao"
            san_host = f"{pk}.iot-as-mqtt.cn-shanghai.aliyuncs.com"
            cert_path, key_path = _write_san_cert(td, san_hosts=[san_host], prefix="good-")
            bad_cert_path, _ = _write_san_cert(td, san_hosts=["wrong.example.com"], prefix="bad-")

            self.assertTrue(check_tls_san(cert_path, san_host)["ok"])
            self.assertFalse(check_tls_san(bad_cert_path, san_host)["ok"])

            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.portal.legacy_single_device = False
            cfg.mqtt_broker.enabled = True
            cfg.mqtt_broker.bind = "127.0.0.1"
            cfg.mqtt_broker.port = 0
            cfg.mqtt_broker.product_key = pk
            cfg.mqtt_broker.tls_cert_file = cert_path
            cfg.mqtt_broker.tls_key_file = key_path

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            broker = MqttDownlinkBroker(
                bind="127.0.0.1",
                port=0,
                cert_file=cert_path,
                key_file=key_path,
                auth_fn=lambda cid, u, p: rt.mqtt_store.verify_connect_auth(client_id=cid, username=u, password=p),
                session_state_fn=lambda d, online, conn: rt.mqtt_store.mark_session_state(d, online=online, connected=conn),
                on_subscribe_fn=lambda d, topics: rt.mqtt_store.mark_subscribed(d, topics),
                product_key=pk,
                keepalive_s=30,
            )
            port = broker.start()
            self.assertTrue(_wait_until(broker.is_listening), "broker did not start listening")
            rt.set_mqtt_broker(broker)
            tracker = HealthTracker(cfg)
            tracker.set_mqtt_broker(broker)
            stubs.configure_stubs(
                alarms_provider=rt.box_controls.list_alarms_for_device,
                mqtt_register_provider=rt.mqtt_store.provision_device,
            )
            router = PortalRouter(rt)

            try:
                alice = rt.auth.create_user("alice", "AliceStrong!123", role="owner")
                bob = rt.auth.create_user("bob", "BobStrong!123", role="member")
                devid = "000000000000001"

                # 1. Pre-pairing speaker calls BizSpeaker/pushServiceRegister twice -> durable credentials
                intent_arr = json.dumps(
                    [{"domain": "BizSpeaker", "intent": "pushServiceRegister", "data": {"device_name": devid}}]
                )
                req_reg1 = Request(
                    "front",
                    "jp-xiaobaoapispeaker.ainirobot.com",
                    "POST",
                    "/v1/BizSpeaker/pushServiceRegister",
                    {},
                    {"sid": "reg-1", "deviceid": devid, "intent": intent_arr},
                    b"",
                    "application/x-www-form-urlencoded",
                    {},
                )
                resp1 = stubs.speaker_api(req_reg1)
                self.assertEqual(resp1.status, 200)
                body1 = json.loads(resp1.body)
                self.assertEqual(body1["code"], 200)
                reg1 = body1["data"]
                self.assertTrue(reg1["success"])
                self.assertEqual(reg1["product_key"], pk)
                self.assertEqual(reg1["device_name"], devid)
                self.assertEqual(reg1["sub_topic"], f"/{pk}/{devid}/data")

                # Also verify /intent/invoke on front host routes pushServiceRegister cleanly
                req_reg2 = Request(
                    "front",
                    "jp-ovs.ainirobot.com",
                    "POST",
                    "/intent/invoke",
                    {},
                    {"sid": "reg-2", "text": "pushServiceRegister", "intent": intent_arr},
                    b"",
                    "application/x-www-form-urlencoded",
                    {},
                )
                resp2 = nlu.intent_invoke(req_reg2)
                reg2 = json.loads(resp2.body)["data"]
                self.assertEqual(reg2["device_secret"], reg1["device_secret"])
                self.assertEqual(reg2["iot_id"], reg1["iot_id"])

                # Bind device to alice & log in both tenants
                rt.registry.bind_device(devid, user_id=alice.user_id)
                ck_a, csrf_a = _login_session(router, "alice", "AliceStrong!123")
                ck_b, csrf_b = _login_session(router, "bob", "BobStrong!123")

                # 2. Offline device control fails closed (409 MQTT_DEVICE_OFFLINE)
                r_off = router.handle(
                    "POST",
                    f"/api/portal/devices/{devid}/mqtt/control",
                    {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                    json.dumps({"command": "mic_mute"}).encode("utf-8"),
                )
                self.assertEqual(r_off.status, 409)
                self.assertEqual(json.loads(r_off.body)["error"]["code"], "MQTT_DEVICE_OFFLINE")

                # 3. TLSv1.2 MQTT client with WRONG hmacsha1 password rejected (CONNACK 0x05)
                cctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                cctx.minimum_version = ssl.TLSVersion.TLSv1_2
                cctx.load_verify_locations(cafile=cert_path)
                cctx.check_hostname = True

                raw_bad = socket.create_connection(("127.0.0.1", port), timeout=5.0)
                tls_bad = cctx.wrap_socket(raw_bad, server_hostname=san_host)
                try:
                    cid = f"{devid}&{pk}|securemode=2,signmethod=hmacsha1,timestamp=1733300000000|"
                    uname = f"{devid}&{pk}"
                    tls_bad.sendall(_mqtt_connect_packet(cid, uname, "DEADBEEF0000"))
                    ptype, _flags, cack = read_mqtt_packet(tls_bad)
                    self.assertEqual(ptype, 2)
                    self.assertEqual(cack[1], 0x05)
                finally:
                    tls_bad.close()

                # 4. TLSv1.2 MQTT client with valid Aliyun hmacsha1 signature connects & subscribes
                ts = "1733300001234"
                cid_ok = f"{devid}&{pk}|securemode=2,signmethod=hmacsha1,timestamp={ts}|"
                uname_ok = f"{devid}&{pk}"
                pwd_ok = compute_aliyun_hmacsha1_password(
                    product_key=pk,
                    device_name=devid,
                    device_secret=reg1["device_secret"],
                    timestamp=ts,
                )
                raw_ok = socket.create_connection(("127.0.0.1", port), timeout=5.0)
                tls_ok = cctx.wrap_socket(raw_ok, server_hostname=san_host)
                tls_ok.settimeout(5.0)
                try:
                    tls_ok.sendall(_mqtt_connect_packet(cid_ok, uname_ok, pwd_ok))
                    ptype, _flags, cack = read_mqtt_packet(tls_ok)
                    self.assertEqual((ptype, cack[1]), (2, 0x00))

                    # Subscribe to push topic + PINGREQ check
                    tls_ok.sendall(_mqtt_subscribe_packet(1, reg1["sub_topic"], 1))
                    pt_sub, _f, sb_body = read_mqtt_packet(tls_ok)
                    self.assertEqual(pt_sub, 9)  # SUBACK
                    self.assertEqual(sb_body[2], 1)

                    tls_ok.sendall(b"\xc0\x00")  # PINGREQ
                    pt_ping, _f, _pb = read_mqtt_packet(tls_ok)
                    self.assertEqual(pt_ping, 13)  # PINGRESP

                    # Wait deterministically for live broker session & subscription readiness
                    self.assertTrue(
                        _wait_until(lambda: broker.is_device_online(devid) and broker.is_device_subscribed(devid)),
                        "broker session/subscription did not become ready",
                    )

                    # Health tracker & Portal status confirm online + TLS SAN ok
                    snap = tracker.snapshot()
                    self.assertTrue(snap["mqtt_broker"]["listening"])
                    self.assertEqual(snap["mqtt_broker"]["online_devices"], 1)

                    r_st = router.handle("GET", f"/api/portal/devices/{devid}/mqtt/status", {"Cookie": ck_a})
                    self.assertEqual(r_st.status, 200)
                    mq = json.loads(r_st.body)["mqtt"]
                    self.assertTrue(mq["online"])
                    self.assertTrue(mq["subscribed"])
                    self.assertTrue(mq["tls_san"]["ok"])
                    self.assertEqual(mq["endpoint_host"], san_host)

                    # Cross-tenant Bob is strictly forbidden (403)
                    r_idor = router.handle(
                        "POST",
                        f"/api/portal/devices/{devid}/mqtt/control",
                        {"Cookie": ck_b, "X-CSRF-Token": csrf_b, "Content-Type": "application/json"},
                        json.dumps({"command": "mic_mute"}).encode("utf-8"),
                    )
                    self.assertEqual(r_idor.status, 403)

                    def _recv_push() -> dict:
                        pt, fl, body = read_mqtt_packet(tls_ok)
                        self.assertEqual(pt, 3)  # PUBLISH
                        topic, pid, payload = parse_publish_packet(fl, body)
                        self.assertEqual(topic, reg1["sub_topic"])
                        if pid is not None:
                            tls_ok.sendall(_mqtt_puback_packet(pid))
                        env = json.loads(payload.decode("utf-8"))
                        self.assertEqual(env["code"], 200)
                        self.assertTrue(env["messageId"])
                        self.assertGreater(env["expiredDt"], 1700000000)
                        return env

                    # 5. Remote controls (TV-9 mic_mute action=7 + play/pause/next/prev/vol/tts_broadcast)
                    cases = [
                        ({"command": "mic_mute"}, "BizInverseControl", "pushAction", "7", None),
                        ({"command": "mic_unmute"}, "BizInverseControl", "pushAction", "6", None),
                        ({"command": "play"}, "BizInverseControl", "pushAction", "1", None),
                        ({"command": "pause"}, "BizInverseControl", "pushAction", "0", None),
                        ({"command": "vol_set", "volume": 8}, "BizInverseControl", "pushAction", "2", {"volume": "8"}),
                        ({"command": "vol_up", "delta": 2}, "BizInverseControl", "pushAction", "14", {"volumn_delta": "2"}),
                        ({"command": "vol_down", "delta": 1}, "BizInverseControl", "pushAction", "15", {"volumn_delta": "1"}),
                        ({"command": "next"}, "BizInverseControl", "pushAction", "4", {"intent": "next_command"}),
                        ({"command": "prev"}, "BizInverseControl", "pushAction", "5", {"intent": "previous_command"}),
                        ({"command": "tts_broadcast", "text": "吃晚餐囉"}, "BizInverseControl", "pushAction", "13", {"text": "吃晚餐囉"}),
                    ]
                    seen_mids: set[str] = set()
                    for req_pay, exp_dom, exp_int, exp_act, exp_val_sub in cases:
                        rc = router.handle(
                            "POST",
                            f"/api/portal/devices/{devid}/mqtt/control",
                            {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                            json.dumps(req_pay).encode("utf-8"),
                        )
                        self.assertEqual(rc.status, 200, rc.body.decode("utf-8"))
                        env = _recv_push()
                        self.assertNotIn(env["messageId"], seen_mids)
                        seen_mids.add(env["messageId"])
                        self.assertEqual(env["domain"], exp_dom)
                        self.assertEqual(env["english_domain"], exp_dom)
                        self.assertEqual(env["intent"], exp_int)
                        self.assertEqual(env["data"]["action"], exp_act)
                        if exp_val_sub:
                            for k, v in exp_val_sub.items():
                                self.assertEqual(env["data"]["value"][k], v)

                    # 6. Box alarms CRUD pushes set_alarm / modify_alarm / delete_alarm & stamps synced_at
                    r_al_add = router.handle(
                        "POST",
                        f"/api/portal/devices/{devid}/alarms",
                        {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                        json.dumps({"time_hhmm": "08:15", "repeat_mask": "weekdays", "label": "上班"}).encode("utf-8"),
                    )
                    self.assertEqual(r_al_add.status, 201)
                    d_add = json.loads(r_al_add.body)
                    self.assertTrue(d_add["mqtt_push"]["pushed"])
                    self.assertIsNotNone(d_add["alarm"]["synced_at"])
                    alarm_id = d_add["alarm"]["alarm_id"]
                    env_set = _recv_push()
                    self.assertEqual((env_set["domain"], env_set["english_domain"], env_set["intent"]), ("BizSchedule", "BizSchedule", "set_alarm"))
                    self.assertEqual(env_set["data"]["time"], {"hour": 8, "minute": 15, "second": 0})
                    self.assertEqual(env_set["data"]["week"], [1, 2, 3, 4, 5])

                    r_al_mod = router.handle(
                        "PATCH",
                        f"/api/portal/devices/{devid}/alarms/{alarm_id}",
                        {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                        json.dumps({"time_hhmm": "09:00"}).encode("utf-8"),
                    )
                    self.assertEqual(r_al_mod.status, 200)
                    env_mod = _recv_push()
                    self.assertEqual(env_mod["intent"], "modify_alarm")
                    self.assertEqual(env_mod["data"]["time"]["hour"], 9)

                    r_al_del = router.handle(
                        "DELETE",
                        f"/api/portal/devices/{devid}/alarms/{alarm_id}",
                        {"Cookie": ck_a, "X-CSRF-Token": csrf_a},
                    )
                    self.assertEqual(r_al_del.status, 200)
                    env_del = _recv_push()
                    self.assertEqual(env_del["intent"], "delete_alarm")
                    self.assertTrue(str(env_del["data"]["alarm_id"]).isdigit())

                    # 7. Settings PATCH with dnd_config pushes BizPush/doNotDisturbConfig
                    r_dnd = router.handle(
                        "PATCH",
                        f"/api/portal/devices/{devid}/settings",
                        {"Cookie": ck_a, "X-CSRF-Token": csrf_a, "Content-Type": "application/json"},
                        json.dumps({"dnd_config": {"enabled": True, "start_hhmm": "22:30", "end_hhmm": "06:45"}}).encode("utf-8"),
                    )
                    self.assertEqual(r_dnd.status, 200)
                    self.assertTrue(json.loads(r_dnd.body)["mqtt_push"]["pushed"])
                    env_dnd = _recv_push()
                    self.assertEqual((env_dnd["domain"], env_dnd["english_domain"], env_dnd["intent"]), ("BizPush", "BizPush", "doNotDisturbConfig"))
                    self.assertEqual(env_dnd["data"]["status"], 1)
                    self.assertEqual(env_dnd["data"]["config"]["from"], {"hour": 22, "minute": 30})
                    self.assertEqual(env_dnd["data"]["config"]["to"], {"hour": 6, "minute": 45})

                    # 8. Legacy /portal/remote redirects -> /portal/alarms; /portal/alarms & global_playback_dock.js render cleanly
                    r_rem = router.handle("GET", "/portal/remote", {"Cookie": ck_a})
                    self.assertEqual(r_rem.status, 302)
                    self.assertEqual(r_rem.headers["Location"], "/portal/alarms")
                    r_page = router.handle("GET", "/portal/alarms", {"Cookie": ck_a})
                    self.assertEqual(r_page.status, 200)
                    html_txt = r_page.body.decode("utf-8")
                    self.assertIn('id="global-playback-dock"', html_txt)
                    self.assertIn('id="box-alarms-panel"', html_txt)
                    self.assertNotIn('id="box-mqtt-remote-card"', html_txt)
                    r_js = router.handle("GET", "/portal/static/global_playback_dock.js")
                    self.assertEqual(r_js.status, 200)
                    self.assertIn(b"dock-vol-slider", r_js.body)

                    # Disconnect cleanly -> status reverts to offline
                    tls_ok.sendall(b"\xe0\x00")  # DISCONNECT
                finally:
                    tls_ok.close()

                # Wait deterministically for broker disconnect cleanup before asserting offline
                self.assertTrue(
                    _wait_until(lambda: not broker.is_device_online(devid)),
                    "broker did not clear disconnected session cleanly",
                )
                self.assertFalse(broker.is_device_online(devid))
            finally:
                broker.close()
                rt.close()

    def test_sherpa_backend_with_gemini_cli_pool_and_mqtt_sync_helpers(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from baoserver.edge import h2tts
        from baoserver.edge.mqtt_broker import build_inverse_control_push
        from baoserver.providers.tts import SherpaVitsTtsProvider, build_tts_provider
        from baoserver.providers.tts.sherpa_vits import normalize_for_aishell3

        # 1. Trad->Simp covers Zero-AI & system phrases
        self.assertEqual(
            normalize_for_aishell3("正在切換藍牙裝置，純本機模式祝你好夢"),
            "正在切换蓝牙装置，纯本机模式祝你好梦",
        )

        # 2. build_tts_provider handles cfg.tts.provider='sherpa_local' cleanly
        cfg = BaoConfig()
        cfg.tts.provider = "sherpa_local"
        cfg.tts.model_dir = "/nonexistent-test-dir"
        cfg.tts.python_bin = "/nonexistent-python"
        prov = build_tts_provider(cfg, warm_phrases=())
        self.assertIsInstance(prov, SherpaVitsTtsProvider)

        # 3. tts_push_activity + build_push_protocol_envelope english_domain + /text-asr/v1 tts_broadcast correlation
        from baoserver.edge.mqtt_broker import build_alarm_push, build_dnd_push, build_push_protocol_envelope
        from baoserver.edge.http1 import Request
        from baoserver.edge import nlu

        dom, intent, data = build_inverse_control_push("tts_push_activity", text="早安新聞推播")
        self.assertEqual((dom, intent), ("BizPush", "speaker"))
        self.assertEqual(data["ttsContent"], "早安新聞推播")

        for helper_res in (
            build_inverse_control_push("pause"),
            build_inverse_control_push("tts_broadcast", text="吃晚餐囉"),
            build_alarm_push("set_alarm", {"alarm_id": "a1", "time_hhmm": "07:00"}),
            build_dnd_push({"enabled": True, "start_hhmm": "23:00", "end_hhmm": "07:00"}),
        ):
            env = build_push_protocol_envelope(domain=helper_res[0], intent=helper_res[1], data=helper_res[2])
            self.assertEqual(env["domain"], helper_res[0])
            self.assertEqual(env["english_domain"], helper_res[0])
            self.assertTrue(env["english_domain"])

        nlu_calls: list[str] = []
        orig_hook = nlu.HOOK
        class _TrackHook:
            def handle(self, utt):
                nlu_calls.append(utt["text"])
                return {"kind": "speak", "domain": "chat", "intent": "chat", "text": f"NLU:{utt['text']}"}
        nlu.HOOK = _TrackHook()
        try:
            h2tts.register_pending_tts_broadcast("吃晚餐囉", ttl_s=60.0)
            req_bc = Request(
                "tts", "xb.asr.ainirobot.com", "POST", "/text-asr/v1", {}, {},
                json.dumps({"sid": "writing_123", "text": "吃晚餐囉"}).encode("utf-8"),
                "application/json", {},
            )
            r_bc = h2tts.text_asr(req_bc)
            self.assertEqual(r_bc.status, 200)
            res_bc = json.loads(json.loads(r_bc.body)["asr_content"]["resource"])
            self.assertEqual(res_bc["answer"]["text"], "吃晚餐囉")
            self.assertEqual(nlu_calls, [])

            req_q = Request(
                "tts", "xb.asr.ainirobot.com", "POST", "/text-asr/v1", {}, {},
                json.dumps({"sid": "writing_124", "text": "今天天氣如何"}).encode("utf-8"),
                "application/json", {},
            )
            r_q = h2tts.text_asr(req_q)
            self.assertEqual(r_q.status, 200)
            res_q = json.loads(json.loads(r_q.body)["asr_content"]["resource"])
            self.assertEqual(res_q["answer"]["text"], "NLU:今天天氣如何")
            self.assertEqual(nlu_calls, ["今天天氣如何"])
        finally:
            nlu.HOOK = orig_hook

        # 4. Main BACKEND=SherpaVitsTtsProvider coexists cleanly with cmsgw_relay gemini_cli_pool slot
        class _DummySherpa(SherpaVitsTtsProvider):
            def __init__(self):
                self.calls = []
                self.cache_max_entries = 0
                self._pcm_cache = {}
                self.tts_speed = 1.0
                self._has_sherpa = False

            def synthesize_tts(self, text: str, params=None):
                self.calls.append(normalize_for_aishell3(text))
                return b"OPUS_LOCAL", {"tts_engine": "sherpa_vits_aishell3"}

        with tempfile.TemporaryDirectory() as td:
            cfg2 = BaoConfig()
            cfg2.portal.enabled = True
            cfg2.portal.db_path = os.path.join(td, "portal.db")
            cfg2.portal.legacy_single_device = False
            cfg2.tts.provider = "sherpa_local"
            tts_calls: list[dict] = []

            def _fake_tts_post(url: str, body: bytes, headers: dict, timeout_s: float):
                del timeout_s
                tts_calls.append({"url": url, "headers": dict(headers), "body": json.loads(body.decode("utf-8"))})
                return 200, json.dumps({"error": "force fallback"}).encode("utf-8")

            rt = PortalRuntime(cfg2, master_key=secrets.token_bytes(32), tts_http_post=_fake_tts_post)
            orig_h2 = (h2tts.BACKEND, h2tts.POLICY_RESOLVER, h2tts.PORTAL)
            sherpa_main = _DummySherpa()
            h2tts.configure(sherpa_main, policy_resolver=rt.resolve_tts_overrides, portal=rt)
            try:
                owner = rt.auth.create_user("owner", "OwnerPass!123", role="owner")
                devid = "000000000000001"
                rt.registry.bind_device(devid, user_id=owner.user_id)
                pem = (
                    Ed25519PrivateKey.generate()
                    .private_bytes(
                        encoding=serialization.Encoding.PEM,
                        format=serialization.PrivateFormat.PKCS8,
                        encryption_algorithm=serialization.NoEncryption(),
                    )
                    .decode("utf-8")
                )
                slot = rt.credentials.create_slot(
                    user_id=owner.user_id,
                    provider_kind="cmsgw_relay",
                    label="Pool Slot",
                    base_url="https://gw.example.test",
                    client_id="baoserver",
                    auth_mode="ed25519",
                    ed25519_private_key_pem=pem,
                    account_mode="gemini_cli_pool",
                )
                rt.settings.update_settings(
                    user_id=owner.user_id,
                    devid=devid,
                    updates={"tts_provider": "slot", "tts_slot_id": slot.slot_id},
                )
                req = Request(
                    "tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {},
                    {"sn": "sn-pool", "deviceid": devid, "idx": "1", "tex": "設定藍牙", "cod": "2", "aue": "2"},
                    b"", "application/x-www-form-urlencoded", {},
                )
                # Cloud TTS slot failure falls back safely to SherpaVitsTtsProvider main BACKEND
                resp = h2tts.text2audio(req)
                self.assertEqual(resp.status, 200)
                self.assertEqual(tts_calls[0]["headers"].get("X-Ext-Account-Mode"), "gemini_cli_pool")
                self.assertEqual(sherpa_main.calls[-1], "设定蓝牙")
            finally:
                h2tts.configure(orig_h2[0], policy_resolver=orig_h2[1], portal=orig_h2[2])
                rt.close()

    def test_mqtt_subscription_recovery_across_broker_restart_and_fresh_unsubscribed_guard(self):
        from baoserver.portal.mqtt_routes import try_push_alarm, try_push_dnd
        from baoserver.portal.mqtt_store import compute_aliyun_hmacsha1_password
        from baoserver.edge.mqtt_broker import MqttBrokerError

        with tempfile.TemporaryDirectory() as td:
            pk = "a1testsubrec"
            cfg = BaoConfig()
            cfg.portal.enabled = True
            cfg.portal.db_path = os.path.join(td, "portal.db")
            cfg.portal.allow_insecure_http_dev = True
            cfg.mqtt_broker.enabled = True
            cfg.mqtt_broker.allow_insecure = True
            cfg.mqtt_broker.product_key = pk

            rt = PortalRuntime(cfg, master_key=secrets.token_bytes(32))
            owner = rt.auth.create_user("owner_sub", "OwnerStrong!123", role="owner")
            devid = "062201830009988"
            rt.registry.bind_device(devid, user_id=owner.user_id)
            reg = rt.mqtt_store.provision_device(devid)
            router = PortalRouter(rt)
            tok, _ctx = rt.sessions.create_session(owner.user_id)
            ck = f"bao_sid={tok}"

            ts = "1700000001000"
            cid = f"{devid}&{pk}|securemode=2,signmethod=hmacsha1,timestamp={ts}|"
            uname = f"{devid}&{pk}"
            pwd = compute_aliyun_hmacsha1_password(
                product_key=pk, device_name=devid, device_secret=reg["device_secret"], timestamp=ts,
            )

            events: list[dict] = []

            def _mk_broker():
                b = MqttDownlinkBroker(
                    bind="127.0.0.1",
                    port=0,
                    auth_fn=lambda c, u, p: rt.mqtt_store.verify_connect_auth(client_id=c, username=u, password=p),
                    session_state_fn=lambda d, online, conn: rt.mqtt_store.mark_session_state(d, online=online, connected=conn),
                    on_subscribe_fn=lambda d, topics: rt.mqtt_store.mark_subscribed(d, topics),
                    product_key=pk,
                    allow_insecure_dev=True,
                    log_fn=events.append,
                )
                p = b.start()
                self.assertTrue(_wait_until(b.is_listening), "broker did not start listening")
                return b, p

            b1, p1 = _mk_broker()
            rt.set_mqtt_broker(b1)
            s1 = None
            b2 = None
            s2 = None
            try:
                # 1) Fresh device connects WITHOUT subscribing: online=True, subscribed=False, push fails cleanly
                s1 = socket.create_connection(("127.0.0.1", p1), timeout=5.0)
                s1.settimeout(5.0)
                s1.sendall(_mqtt_connect_packet(cid, uname, pwd))
                pt, _f, body = read_mqtt_packet(s1)
                self.assertEqual((pt, body[1]), (2, 0x00))

                self.assertTrue(b1.is_device_online(devid))
                self.assertFalse(b1.is_device_subscribed(devid))
                mq1 = json.loads(router.handle("GET", f"/api/portal/devices/{devid}/mqtt/status", {"Cookie": ck}).body)["mqtt"]
                self.assertTrue(mq1["online"])
                self.assertFalse(mq1["subscribed"])
                dev_item1 = json.loads(router.handle("GET", "/api/portal/devices", {"Cookie": ck}).body)["devices"][0]
                self.assertFalse(dev_item1["mqtt_online"])
                self.assertTrue(dev_item1["mqtt_connected"])
                self.assertFalse(dev_item1["mqtt_subscribed"])

                with self.assertRaises(MqttBrokerError) as ctx_err:
                    b1.publish_push_protocol(devid, domain="general_command", intent="pause", data={})
                self.assertEqual(ctx_err.exception.http_status, 409)

                al_push = try_push_alarm(rt, user_id=owner.user_id, devid=devid, op="set_alarm", alarm={"alarm_id": "a1"})
                dnd_push = try_push_dnd(rt, devid=devid, dnd_config={"enabled": True})
                self.assertFalse(al_push["pushed"])
                self.assertFalse(dnd_push["pushed"])
                self.assertIn("尚未完成遠端推播訂閱", al_push["message"])
                self.assertIn("尚未完成遠端推播訂閱", dnd_push["message"])

                # 2) Initial SUBSCRIBE persists last_subscribed_at
                s1.sendall(_mqtt_subscribe_packet(1, reg["sub_topic"], 1))
                self.assertEqual(read_mqtt_packet(s1)[0], 9)
                self.assertTrue(b1.is_device_subscribed(devid))
                self.assertIsNotNone(rt.mqtt_store.get_status(devid)["last_subscribed_at"])
                s1.close()
                s1 = None
                b1.close()

                # 3) Broker restart + reconnect with CONNECT ONLY (no SUBSCRIBE packet) restores subscription automatically
                events.clear()
                b2, p2 = _mk_broker()
                rt.set_mqtt_broker(b2)
                s2 = socket.create_connection(("127.0.0.1", p2), timeout=5.0)
                s2.settimeout(5.0)
                s2.sendall(_mqtt_connect_packet(cid, uname, pwd))
                self.assertEqual(read_mqtt_packet(s2)[0], 2)

                self.assertTrue(
                    _wait_until(lambda: b2.is_device_online(devid) and b2.is_device_subscribed(devid)),
                    "reconnected broker session did not become ready",
                )
                self.assertTrue(
                    _wait_until(lambda: any(e.get("kind") == "mqtt.client.subscription_restored" for e in events)),
                    "subscription_restored event not emitted",
                )
                restored_evs = [e for e in events if e.get("kind") == "mqtt.client.subscription_restored"]
                self.assertEqual(len(restored_evs), 1)
                self.assertEqual(restored_evs[0]["reason"], "reconnect_cache")
                self.assertEqual(restored_evs[0]["topic"], reg["sub_topic"])

                res = b2.publish_push_protocol(devid, domain="general_command", intent="pause", data={"ok": 1})
                self.assertTrue(res["delivered"])
                pt_pub, fl_pub, pub_body = read_mqtt_packet(s2)
                self.assertEqual(pt_pub, 3)
                topic_rx, _pid, _pl = parse_publish_packet(fl_pub, pub_body)
                self.assertEqual(topic_rx, reg["sub_topic"])
            finally:
                for sc in (s1, s2):
                    if sc is not None:
                        try:
                            sc.close()
                        except OSError:
                            pass
                b1.close()
                if b2 is not None:
                    b2.close()
                rt.close()


if __name__ == "__main__":
    unittest.main()
