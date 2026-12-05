"""Unit tests for baoserver.ops.health and direct multi-port mux (task 0.4 + direct mode)."""
from __future__ import annotations

import errno
import json
import os
import socket
import ssl
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

from baoserver.agent import build_agent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import BaoConfig
from baoserver.edge import http1, mux, nlu
from baoserver.ops.health import HealthTracker, serve_health


class _DummyBackend:
    def __init__(self, tts_ok=True, asr_ok=True):
        self.tts_ok = tts_ok
        self.asr_ok = asr_ok

    def synthesize_tts(self, text, params):
        if not self.tts_ok:
            raise RuntimeError("tts probe boom")
        return b"\x44\x00\x00\x00" + b"\x00\x00\x00\x04\x00\x00\x00\x00\x01\x02\x03\x04", {
            "tts_engine": "dummy"
        }

    def probe_asr(self):
        return (self.asr_ok, None if self.asr_ok else "asr probe boom")


class _FakeSocket:
    def __init__(self, fd=10):
        self._fd = fd

    def fileno(self):
        return self._fd


class HealthEndpointTest(unittest.TestCase):
    def _get(self, port, path):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_healthz_and_readyz_transitions(self):
        cfg = BaoConfig()
        cfg.health.bind = "127.0.0.1"
        cfg.health.port = 0
        old_hook = nlu.HOOK
        nlu.HOOK = RuleTableHook()
        backend = _DummyBackend(tts_ok=True, asr_ok=True)
        tracker = HealthTracker(cfg, backend=backend)
        srv = serve_health("127.0.0.1", 0, tracker)
        port = srv.server_address[1]
        try:
            # Before listener or probe -> healthz=200 (degraded), readyz=503
            st, body = self._get(port, "/healthz")
            self.assertEqual(st, 200)
            self.assertEqual(body["status"], "degraded")
            self.assertFalse(body["ready"])
            for key in ("uptime_s", "build", "providers", "turns_24h", "errors_24h"):
                self.assertIn(key, body)

            st, _ = self._get(port, "/readyz")
            self.assertEqual(st, 503)

            # With active listener and healthy probe -> readyz=200
            tracker.set_listeners([_FakeSocket()])
            tracker.probe_once()
            st, body = self._get(port, "/readyz")
            self.assertEqual(st, 200)
            self.assertEqual(body["status"], "ok")
            self.assertTrue(body["ready"])
            self.assertIsNotNone(body["providers"]["stt"]["last_ok_at"])
            self.assertIsNotNone(body["providers"]["tts"]["last_ok_at"])

            # Turn + error logging counters
            tracker.record_log_event({"role": "h2asr", "packets": 2})
            tracker.record_log_event({"kind": "replica-error", "role": "h2asr"})
            _, body = self._get(port, "/healthz")
            self.assertEqual(body["turns_24h"], 1)
            self.assertEqual(body["errors_24h"], 1)

            # Failed provider probe -> readyz=503 without switching provider
            backend.asr_ok = False
            tracker.probe_once()
            st, body = self._get(port, "/readyz")
            self.assertEqual(st, 503)
            self.assertEqual(body["providers"]["stt"]["name"], cfg.stt.provider)
            self.assertIn("asr probe boom", body["providers"]["stt"]["last_error"])

            # Separate tts_provider failing -> readyz=503 without switching provider
            backend.asr_ok = True
            cfg.tts.provider = "vertex_gemini"
            tracker2 = HealthTracker(cfg, backend=backend, tts_provider=_DummyBackend(tts_ok=False, asr_ok=True))
            tracker2.set_listeners([_FakeSocket()])
            snap2 = tracker2.probe_once()
            self.assertFalse(snap2["ready"])
            self.assertEqual(snap2["providers"]["tts"]["name"], "vertex_gemini")
            self.assertIn("tts probe boom", snap2["providers"]["tts"]["last_error"])
        finally:
            srv.shutdown()
            srv.server_close()
            nlu.HOOK = old_hook

    def test_readyz_strict_multi_tenant_vault_mode_without_host_cmsgw(self):
        cfg = BaoConfig()
        cfg.agent.adapter = "llm_direct"
        cfg.strict_multi_tenant = True
        cfg.portal.strict_multi_tenant = True
        cfg.portal.enabled = True
        cfg.cmsgw.base_url = ""
        cfg.cmsgw.ed25519_key_file = ""
        cfg.gcp.project = ""
        cfg.gcp.sa_file = ""
        cfg.health.bind = "127.0.0.1"
        cfg.health.port = 0

        old_agent = nlu.AGENT
        nlu.AGENT = build_agent(cfg)
        backend = _DummyBackend(tts_ok=True, asr_ok=True)
        tracker = HealthTracker(cfg, backend=backend)
        tracker.set_listeners([_FakeSocket()])
        srv = serve_health("127.0.0.1", 0, tracker)
        port = srv.server_address[1]
        try:
            tracker.probe_once()
            st, body = self._get(port, "/readyz")
            self.assertEqual(st, 200, body)
            self.assertTrue(body["ready"])
            self.assertEqual(body["status"], "ok")
            self.assertTrue(body["checks"]["strict_multi_tenant"])
            self.assertIsNone(body["providers"]["agent"]["last_error"])
            self.assertIsNotNone(body["providers"]["agent"]["last_ok_at"])

            # Non-strict mode with empty host cmsgw still fails probe loudly -> /readyz 503
            cfg_legacy = BaoConfig()
            cfg_legacy.agent.adapter = "llm_direct"
            cfg_legacy.strict_multi_tenant = False
            cfg_legacy.portal.strict_multi_tenant = False
            cfg_legacy.cmsgw.base_url = ""
            nlu.AGENT = build_agent(cfg_legacy)
            tracker2 = HealthTracker(cfg_legacy, backend=backend)
            tracker2.set_listeners([_FakeSocket()])
            snap2 = tracker2.probe_once()
            self.assertFalse(snap2["ready"])
            self.assertIsNotNone(snap2["providers"]["agent"]["last_error"])
        finally:
            srv.shutdown()
            srv.server_close()
            nlu.AGENT = old_agent


class DirectMultiPortMuxTest(unittest.TestCase):
    def test_serve_direct_binds_multiple_ports_sharing_handlers(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        cert = os.path.join(repo_root, "work", "recon", "secret", "replica-ca", "leaf-chain.pem")
        key = os.path.join(repo_root, "work", "recon", "secret", "replica-ca", "leaf.key")
        ca = os.path.join(repo_root, "work", "recon", "secret", "replica-ca", "ca.pem")
        if not (os.path.isfile(cert) and os.path.isfile(key) and os.path.isfile(ca)):
            self.skipTest("replica leaf certs not present")

        with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
            log_path = tf.name
        old_log = http1.LOG
        log = http1.JsonlLog(log_path)
        http1.LOG = log
        # Bind two ephemeral ports (simulating direct 443 and 80)
        listeners = mux.serve_direct([("127.0.0.1", 0), ("127.0.0.1", 0)], cert, key, log)
        try:
            self.assertEqual(len(listeners), 2)
            p_tls = listeners[0].getsockname()[1]
            p_plain = listeners[1].getsockname()[1]

            # Plain HTTP OTA check on listener 2
            req = urllib.request.Request(
                f"http://127.0.0.1:{p_plain}/check/updateApp",
                headers={"Host": "jp-api.update.ainirobot.com"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read())["code"], "404")

            # TLS HTTP/1.1 checkBindMijia on listener 1
            ctx = ssl.create_default_context(cafile=ca)
            ctx.set_alpn_protocols(["http/1.1"])
            with socket.create_connection(("127.0.0.1", p_tls), timeout=3) as raw:
                with ctx.wrap_socket(raw, server_hostname="jp-xiaobaoapispeaker.ainirobot.com") as s:
                    s.sendall(
                        b"GET /SmartHome/checkBindMijia HTTP/1.1\r\n"
                        b"Host: jp-xiaobaoapispeaker.ainirobot.com\r\n"
                        b"Connection: close\r\n\r\n"
                    )
                    chunks = []
                    while True:
                        d = s.recv(4096)
                        if not d:
                            break
                        chunks.append(d)
                    raw_resp = b"".join(chunks)
                    self.assertIn(b'"is_bind": 0', raw_resp)
        finally:
            for ls in listeners:
                ls.close()
            log.close()
            http1.LOG = old_log
            if os.path.exists(log_path):
                os.unlink(log_path)

    def test_mux_accept_loop_survives_transient_emfile_and_tracks_liveness(self):
        class _DummyClient:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        class _FakeAcceptSocket:
            def __init__(self) -> None:
                self._fd = 42
                self.step = 0
                self.accepted_ev = threading.Event()
                self.stop_ev = threading.Event()

            def fileno(self) -> int:
                return self._fd

            def accept(self):
                self.step += 1
                if self.step <= 2:
                    raise OSError(errno.EMFILE, "Too many open files")
                if self.step == 3:
                    return _DummyClient(), ("127.0.0.1", 55555)
                if self.step == 4:
                    raise OSError(errno.ECONNABORTED, "Software caused connection abort")
                self.stop_ev.wait(timeout=2.0)
                self._fd = -1
                raise OSError(errno.EBADF, "Bad file descriptor")

        class _MemLog:
            def __init__(self) -> None:
                self.records: list[dict] = []

            def write(self, rec: dict) -> None:
                self.records.append(rec)

        fake_ls = _FakeAcceptSocket()
        handled: list[tuple] = []
        handled_ev = threading.Event()
        log = _MemLog()
        tracker = HealthTracker(BaoConfig(), backend=_DummyBackend())

        def _fake_handle(raw, addr, *_args, **_kwargs):
            handled.append((raw, addr))
            handled_ev.set()

        with mock.patch("baoserver.edge.mux.socket.create_server", return_value=fake_ls), mock.patch(
            "baoserver.edge.mux._handle_conn", side_effect=_fake_handle
        ):
            ls = mux._start_listener("127.0.0.1", 0, None, object(), log, name="test-mux")
            tracker.set_listeners([ls])
            self.assertTrue(handled_ev.wait(timeout=2.0), "accept loop did not survive EMFILE to accept connection")
            self.assertEqual(len(handled), 1)
            self.assertTrue(mux.is_listener_alive(ls))
            self.assertTrue(tracker.check_mux_listening())
            self.assertTrue(any(r.get("kind") == "replica-error" and r.get("event") == "accept-transient" for r in log.records))

            # Trigger controlled EBADF close -> accept loop terminates and liveness flips False
            fake_ls.stop_ev.set()
            deadline = threading.Event()
            for _ in range(40):
                if not mux.is_listener_alive(ls):
                    break
                deadline.wait(0.025)
            self.assertFalse(mux.is_listener_alive(ls))
            self.assertFalse(tracker.check_mux_listening())


if __name__ == "__main__":
    unittest.main()
