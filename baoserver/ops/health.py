"""Operations, healthz/readyz, and provider probes for baoserver (design §13)."""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
import threading
import time
import urllib.parse

from baoserver import __version__
from baoserver.edge.mux import is_listener_alive


class HealthTracker:
    """Tracks mux/listener liveness, TLS cert expiry, provider probes, and 24h turn/error counts."""

    def __init__(self, cfg, backend=None, tts_provider=None):
        self.cfg = cfg
        self.backend = backend
        self.tts_provider = tts_provider if tts_provider is not None else backend
        self.started_mono = time.monotonic()
        self.started_at = time.time()
        self.lock = threading.Lock()
        self.listeners: list = []
        self.events: list[tuple[float, bool]] = []  # (epoch_s, is_error)
        self.providers = {
            "stt": {
                "name": cfg.stt.provider,
                "last_ok_at": None,
                "last_error": None,
                "last_probe_epoch": None,
            },
            "tts": {
                "name": cfg.tts.provider,
                "last_ok_at": None,
                "last_error": None,
                "last_probe_epoch": None,
            },
            "agent": {
                "name": cfg.agent.adapter,
                "last_ok_at": None,
                "last_error": None,
                "last_probe_epoch": None,
            },
        }
        self._stop_ev = threading.Event()
        self._probe_thread: threading.Thread | None = None
        self.mqtt_broker: Any = None

    def set_listeners(self, listeners):
        with self.lock:
            self.listeners = list(listeners or [])

    def set_mqtt_broker(self, broker):
        with self.lock:
            self.mqtt_broker = broker

    def record_log_event(self, rec: dict):
        kind = str(rec.get("kind") or "")
        role = str(rec.get("role") or "")
        is_err = kind.endswith("error")
        is_turn = role == "h2asr" and "packets" in rec
        if not is_err and not is_turn:
            return
        now = time.time()
        cutoff = now - 86400.0
        with self.lock:
            self.events.append((now, is_err))
            if len(self.events) > 5000:
                self.events = [e for e in self.events if e[0] >= cutoff]

    def _iso(self, epoch: float | None) -> str | None:
        if epoch is None:
            return None
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

    def check_tls_cert(self) -> dict:
        cert_file = self.cfg.tls.cert_file
        if not cert_file:
            return {"ok": True, "configured": False, "days_left": None, "error": None}
        try:
            info = ssl._ssl._test_decode_cert(cert_file)
            not_after = info.get("notAfter")
            if not not_after:
                return {"ok": False, "configured": True, "days_left": None, "error": "missing notAfter"}
            dt = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
            days_left = (dt - datetime.now(timezone.utc)).total_seconds() / 86400.0
            warn_days = float(self.cfg.health.cert_warn_days)
            ok = days_left >= warn_days
            err = None if ok else f"cert expires in {days_left:.1f}d (< {warn_days:.0f}d)"
            return {
                "ok": ok,
                "configured": True,
                "not_after": not_after,
                "days_left": round(days_left, 1),
                "error": err,
            }
        except Exception as e:
            return {"ok": False, "configured": True, "days_left": None, "error": f"{type(e).__name__}: {e}"}

    def check_mux_listening(self) -> bool:
        with self.lock:
            listeners = list(self.listeners)
        if not listeners:
            return False
        return all(is_listener_alive(ls) for ls in listeners)

    def probe_once(self) -> dict:
        """Probe configured STT, TTS, and agent providers (design §13)."""
        now = time.time()
        iso = self._iso(now)

        # 1. TTS probe: synthesize "測試"
        tts_err = None
        try:
            tts_target = self.tts_provider if self.tts_provider is not None else self.backend
            if tts_target is None:
                raise RuntimeError("tts backend not initialized")
            blob, meta = tts_target.synthesize_tts("測試", {"aue": "2", "_probe": True})
            if not blob or len(blob) < 12:
                raise RuntimeError("tts probe produced empty opus")
            if meta.get("tts_engine") == "tone_fallback" and self.cfg.tts.provider in ("sherpa_local", "sherpa_vits"):
                raise RuntimeError(f"{self.cfg.tts.provider} fell back to tone_fallback")
        except Exception as e:
            tts_err = f"{type(e).__name__}: {str(e)[:120]}"

        # 2. STT probe: transcribe 1s clip (or verify ASR worker readiness if no clip)
        stt_err = None
        try:
            if self.backend is None:
                raise RuntimeError("stt backend not initialized")
            if hasattr(self.backend, "probe_asr"):
                ok, detail = self.backend.probe_asr()
                if not ok:
                    raise RuntimeError(detail or "stt probe failed")
        except Exception as e:
            stt_err = f"{type(e).__name__}: {str(e)[:120]}"

        # 3. Agent probe: verify rule table / agent readiness
        agent_err = None
        try:
            from baoserver.edge import nlu

            if nlu.AGENT is not None:
                ok, detail = nlu.AGENT.probe()
                if not ok:
                    raise RuntimeError(detail or "agent probe failed")
            elif nlu.HOOK is None:
                raise RuntimeError("agent hook not initialized")
            elif hasattr(nlu.HOOK, "t") and not isinstance(nlu.HOOK.t, dict):
                raise RuntimeError("rules table invalid")
        except Exception as e:
            agent_err = f"{type(e).__name__}: {str(e)[:120]}"

        with self.lock:
            for key, err in (("tts", tts_err), ("stt", stt_err), ("agent", agent_err)):
                self.providers[key]["last_probe_epoch"] = now
                if err is None:
                    self.providers[key]["last_ok_at"] = iso
                    self.providers[key]["last_error"] = None
                else:
                    self.providers[key]["last_error"] = err
        return self.snapshot()

    def start_prober(self):
        interval = max(10, int(self.cfg.health.probe_interval_s))

        def loop():
            self.probe_once()
            while not self._stop_ev.wait(interval):
                self.probe_once()

        self._probe_thread = threading.Thread(target=loop, name="baoserver-prober", daemon=True)
        self._probe_thread.start()

    def stop_prober(self):
        self._stop_ev.set()

    def snapshot(self) -> dict:
        now = time.time()
        cutoff = now - 86400.0
        with self.lock:
            events = [e for e in self.events if e[0] >= cutoff]
            self.events = events
            turns_24h = sum(1 for _, is_err in events if not is_err)
            errors_24h = sum(1 for _, is_err in events if is_err)
            provs = {
                k: {
                    "name": v["name"],
                    "last_ok_at": v["last_ok_at"],
                    "last_error": v["last_error"],
                }
                for k, v in self.providers.items()
            }
            max_age = float(self.cfg.health.probe_max_age_s)
            probes_fresh_and_ok = all(
                v["last_error"] is None
                and v["last_probe_epoch"] is not None
                and (now - v["last_probe_epoch"]) <= max_age
                for v in self.providers.values()
            )
        mux_ok = self.check_mux_listening()
        cert_info = self.check_tls_cert()
        mqtt_cfg = getattr(self.cfg, "mqtt_broker", None)
        mqtt_enabled = bool(getattr(mqtt_cfg, "enabled", False)) if mqtt_cfg is not None else False
        mqtt_listening = bool(self.mqtt_broker.is_listening()) if self.mqtt_broker is not None else False
        mqtt_online = len(self.mqtt_broker.list_online_devices()) if self.mqtt_broker is not None else 0
        mqtt_ok = (not mqtt_enabled) or mqtt_listening
        ready = bool(mux_ok and cert_info["ok"] and probes_fresh_and_ok and mqtt_ok)
        strict_mt = bool(
            getattr(self.cfg, "strict_multi_tenant", False)
            or getattr(getattr(self.cfg, "portal", None), "strict_multi_tenant", False)
        )
        return {
            "status": "ok" if ready else "degraded",
            "ready": ready,
            "uptime_s": int(time.monotonic() - self.started_mono),
            "build": f"baoserver/{__version__}",
            "checks": {
                "mux_listening": mux_ok,
                "tls_cert": cert_info,
                "providers_ok": probes_fresh_and_ok,
                "mqtt_listening": mqtt_ok,
                "strict_multi_tenant": strict_mt,
            },
            "mqtt_broker": {
                "enabled": mqtt_enabled,
                "listening": mqtt_listening,
                "port": int(getattr(self.mqtt_broker, "bound_port", getattr(mqtt_cfg, "port", 1883))) if mqtt_enabled else None,
                "online_devices": mqtt_online,
            },
            "providers": provs,
            "turns_24h": turns_24h,
            "errors_24h": errors_24h,
        }


def serve_health(host: str, port: int, tracker: HealthTracker) -> ThreadingHTTPServer:
    """Start the LAN/admin HTTP health endpoint (/healthz and /readyz)."""

    class HealthHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "baoserver-health"

        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            snap = tracker.snapshot()
            if path == "/healthz":
                code = 200
            elif path == "/readyz":
                code = 200 if snap["ready"] else 503
            else:
                body = json.dumps({"error": "not found"}).encode("utf-8")
                self.send_response(404)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps(snap, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer((host, port), HealthHandler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, name="baoserver-health", daemon=True)
    t.start()
    return srv
