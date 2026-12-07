"""Pure-Python TLSv1.2 MQTT v3.1.1 downlink broker socket server (A23)."""
from __future__ import annotations

from dataclasses import dataclass
import json
import select
import socket
import ssl
import struct
import threading
import time
from typing import Any, Callable

from baoserver.edge.mqtt_codec import (
    build_connack, build_pingresp, build_puback, build_publish, build_suback,
    parse_connect_packet, parse_publish_packet, parse_subscribe_packet, read_mqtt_packet,
    topic_matches, try_pop_mqtt_packet,
)
from baoserver.edge.mqtt_push import MqttBrokerError, build_push_protocol_envelope
from baoserver.edge.ports import SERVICES, MqttStorePort


@dataclass
class _MqttClientSession:
    devid: str
    client_id: str
    sock: socket.socket
    sub_topic: str
    subscriptions: list[str]
    write_lock: threading.Lock
    next_pkt_id: int = 1
    connected_at: float = 0.0
    last_seen_at: float = 0.0
    puback_events: dict[int, threading.Event] | None = None


class MqttDownlinkBroker:
    """Lightweight pure-Python TLSv1.2 MQTT v3.1.1 downlink broker for Xiaobao speakers."""

    def __init__(
        self, *, bind: str = "0.0.0.0", port: int = 1883, cert_file: str = "", key_file: str = "",
        auth_fn: Callable[[str, str, str], tuple[Any, ...]] | None = None,
        session_state_fn: Callable[[str, bool, bool], None] | None = None,
        on_subscribe_fn: Callable[[str, list[str]], None] | None = None,
        on_device_connect_fn: Callable[[str], None] | None = None,
        on_device_ready_fn: Callable[[str], None] | None = None,
        store_port: MqttStorePort | None = None, product_key: str = "a1baoserver",
        keepalive_s: int = 60, allow_insecure_dev: bool = False, log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        eff_store = store_port or SERVICES.mqtt_store
        if auth_fn is None:
            if eff_store is None:
                raise ValueError("auth_fn or store_port must be provided")
            auth_fn = lambda cid, u, p: eff_store.verify_connect_auth(client_id=cid, username=u, password=p)
        if session_state_fn is None and eff_store is not None:
            session_state_fn = lambda d, online, conn: eff_store.mark_session_state(d, online=online, connected=conn)
        if on_subscribe_fn is None and eff_store is not None:
            on_subscribe_fn = lambda d, topics: eff_store.mark_subscribed(d, topics)

        self.bind, self.port = bind or "0.0.0.0", int(port)
        self.cert_file, self.key_file = (cert_file or "").strip(), (key_file or "").strip()
        self._auth_fn = auth_fn
        self._session_state_fn, self._on_subscribe_fn, self._on_device_ready_fn = session_state_fn, on_subscribe_fn, on_device_ready_fn
        self._on_device_connect_fn = on_device_connect_fn
        self.product_key, self.keepalive_s = (product_key or "a1baoserver").strip(), max(15, int(keepalive_s))
        self.allow_insecure_dev, self._log_fn = bool(allow_insecure_dev), log_fn
        self._lock, self._sessions = threading.RLock(), {}
        self._stop_ev = threading.Event()
        self._srv_sock: socket.socket | None = None
        self._ssl_ctx: ssl.SSLContext | None = None
        self._accept_thread: threading.Thread | None = None
        self.bound_port: int = self.port

    def _emit(self, ev: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(ev)
            except Exception:
                pass

    def _safe_cb(self, fn: Callable[..., Any] | None, *args: Any) -> None:
        if fn is not None:
            try:
                fn(*args)
            except Exception:
                pass

    def _build_ssl_ctx(self) -> ssl.SSLContext | None:
        if not self.cert_file or not self.key_file:
            if not self.allow_insecure_dev:
                raise MqttBrokerError("MQTT_TLS_REQUIRED", "TLS cert_file and key_file required for :1883 MQTT", http_status=500)
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=self.cert_file, keyfile=self.key_file)
        return ctx

    def start(self) -> int:
        """Bind listening socket (TLSv1.2) and spawn accept loop daemon thread."""
        if self._srv_sock is not None:
            return self.bound_port
        self._ssl_ctx = self._build_ssl_ctx()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind, self.port))
        sock.listen(64)
        sock.settimeout(0.5)
        self._srv_sock, self.bound_port = sock, int(sock.getsockname()[1])
        self._accept_thread = threading.Thread(target=self._accept_loop, name="baoserver-mqtt-accept", daemon=True)
        self._accept_thread.start()
        self._emit({"kind": "mqtt.broker.started", "bind": self.bind, "port": self.bound_port, "tls": self._ssl_ctx is not None})
        return self.bound_port

    def _accept_loop(self) -> None:
        while not self._stop_ev.is_set() and self._srv_sock is not None:
            try:
                raw_conn, peer = self._srv_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve_client, args=(raw_conn, peer), name="baoserver-mqtt-client", daemon=True).start()

    def _notify_device_ready(self, devid: str) -> None:
        if (cb := self._on_device_ready_fn) is None or not devid:
            return

        def _run() -> None:
            try:
                cb(devid)
            except Exception as exc:
                self._emit({"kind": "mqtt.device_ready_error", "devid": devid, "error": str(exc)})

        threading.Thread(target=_run, name=f"baoserver-mqtt-ready-{devid[:12]}", daemon=True).start()

    def _safe_sendall(self, sock: socket.socket, data: bytes) -> None:
        view, total = memoryview(data), len(data)
        sent, deadline = 0, time.monotonic() + 5.0
        while sent < total:
            try:
                n = sock.send(view[sent:])
                if n <= 0:
                    raise ConnectionError("MQTT socket closed during write")
                sent += n
            except (ssl.SSLWantWriteError, ssl.SSLWantReadError, BlockingIOError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("MQTT socket write timed out")
                time.sleep(0.002)

    def _drain_incoming(self, sess: _MqttClientSession, rx_buf: bytearray) -> bool:
        """Read available non-blocking bytes under `sess.write_lock` so SSL_read never races SSL_write."""
        conn = sess.sock
        eof = False
        with sess.write_lock:
            prev_to = conn.gettimeout()
            conn.settimeout(0.0)
            try:
                while True:
                    try:
                        chunk = conn.recv(4096)
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
                        break
                    if not chunk:
                        eof = True
                        break
                    rx_buf.extend(chunk)
                    if getattr(conn, "pending", lambda: 0)() == 0:
                        break
            finally:
                try:
                    conn.settimeout(prev_to)
                except OSError:
                    pass
        return not eof

    def _handle_packet(self, sess: _MqttClientSession, devid: str, ptype: int, flags: int, body: bytes) -> bool:
        sess.last_seen_at = time.monotonic()
        if ptype == 12:
            with sess.write_lock:
                self._safe_sendall(sess.sock, build_pingresp())
            self._safe_cb(self._session_state_fn, devid, True, False)
            return True
        if ptype == 8:
            pid, items = parse_subscribe_packet(body)
            granted: list[int] = []
            with self._lock:
                for tfilt, req_qos in items:
                    if tfilt and tfilt not in sess.subscriptions:
                        sess.subscriptions.append(tfilt)
                    granted.append(min(1, req_qos))
            topics = [t for t, _ in items]
            self._safe_cb(self._on_subscribe_fn, devid, topics)
            with sess.write_lock:
                self._safe_sendall(sess.sock, build_suback(pid, granted))
            self._emit({"kind": "mqtt.client.subscribed", "devid": devid, "topics": topics})
            self._notify_device_ready(devid)
            return True
        if ptype == 10 and len(body) >= 2:
            with sess.write_lock:
                self._safe_sendall(sess.sock, struct.pack("!BBH", 0xB0, 0x02, struct.unpack("!H", body[:2])[0]))
            return True
        if ptype == 3:
            _topic, pid, _payload = parse_publish_packet(flags, body)
            if ((flags >> 1) & 0x03) == 1 and pid is not None:
                with sess.write_lock:
                    self._safe_sendall(sess.sock, build_puback(pid))
            self._safe_cb(self._session_state_fn, devid, True, False)
            return True
        if ptype == 4:
            if len(body) >= 2 and sess.puback_events is not None:
                if (ev := sess.puback_events.get(struct.unpack("!H", body[:2])[0])) is not None:
                    ev.set()
            return True
        return False

    def _serve_client(self, raw_conn: socket.socket, peer: Any) -> None:
        conn: socket.socket = raw_conn
        devid, sess = "", None
        try:
            conn.settimeout(15.0)
            if self._ssl_ctx is not None:
                conn = self._ssl_ctx.wrap_socket(raw_conn, server_side=True)
            ptype, _flags, body = read_mqtt_packet(conn)
            if ptype != 1:
                return
            info = parse_connect_packet(body)
            auth_res = self._auth_fn(info["client_id"], info["username"], info["password"])
            ok, auth_devid, default_topic = bool(auth_res[0]), str(auth_res[1]), str(auth_res[2])
            previously_subscribed = bool(auth_res[3]) if len(auth_res) >= 4 else False
            if not ok or not auth_devid:
                conn.sendall(build_connack(0x05))
                self._emit({"kind": "mqtt.auth_failed", "peer": str(peer), "client_id": info["client_id"][:80]})
                return
            devid = auth_devid
            keepalive_deadline_s = float(max(15, int(info["keepalive"] or self.keepalive_s))) * 1.5 + 5.0
            conn.settimeout(5.0)
            now_m, eff_topic = time.monotonic(), default_topic or f"/{self.product_key}/{devid}/data"
            initial_subs = [eff_topic] if (previously_subscribed and eff_topic) else []
            sess = _MqttClientSession(
                devid=devid, client_id=info["client_id"], sock=conn, sub_topic=eff_topic,
                subscriptions=initial_subs, write_lock=threading.Lock(), connected_at=now_m, last_seen_at=now_m, puback_events={},
            )
            with self._lock:
                stale = self._sessions.get(devid)
                self._sessions[devid] = sess
            if stale is not None and stale.sock is not conn:
                try:
                    stale.sock.close()
                except OSError:
                    pass
            with sess.write_lock:
                self._safe_sendall(conn, build_connack(0x00))
            self._safe_cb(self._session_state_fn, devid, True, True)
            self._safe_cb(self._on_device_connect_fn, devid)
            self._emit({"kind": "mqtt.client.connected", "devid": devid, "peer": str(peer)})
            if initial_subs:
                self._emit({"kind": "mqtt.client.subscription_restored", "devid": devid, "topic": eff_topic, "reason": "reconnect_cache"})
                self._notify_device_ready(devid)
            rx_buf = bytearray()
            while not self._stop_ev.is_set():
                if (pkt := try_pop_mqtt_packet(rx_buf)) is not None:
                    if not self._handle_packet(sess, devid, pkt[0], pkt[1], pkt[2]):
                        break
                    continue
                with sess.write_lock:
                    has_pending = getattr(conn, "pending", lambda: 0)() > 0
                if not has_pending:
                    readable, _, _ = select.select([conn], [], [], 0.05)
                    if not readable:
                        if time.monotonic() - sess.last_seen_at > keepalive_deadline_s:
                            break
                        continue
                if not self._drain_incoming(sess, rx_buf):
                    break
        except (EOFError, ConnectionError, OSError):
            pass
        except Exception as exc:
            if devid:
                self._emit({"kind": "mqtt.client.error", "devid": devid, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            if devid and sess is not None:
                with self._lock:
                    removed = self._sessions.get(devid) is sess and (self._sessions.pop(devid, None) is not None)
                if removed:
                    self._safe_cb(self._session_state_fn, devid, False, False)
                    self._emit({"kind": "mqtt.client.disconnected", "devid": devid})
            try:
                conn.close()
            except OSError:
                pass

    def is_listening(self) -> bool:
        return self._srv_sock is not None and not self._stop_ev.is_set()

    def is_device_online(self, devid: str) -> bool:
        with self._lock:
            return (devid or "").strip() in self._sessions

    def is_device_subscribed(self, devid: str) -> bool:
        clean_dev = (devid or "").strip()
        with self._lock:
            sess = self._sessions.get(clean_dev)
            return bool(sess and sess.subscriptions and any(topic_matches(f, sess.sub_topic) for f in sess.subscriptions))

    def list_online_devices(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions.keys())

    def publish_push_protocol(
        self, devid: str, *, domain: str, intent: str, data: Any, ttl_s: int = 300, qos: int = 1, wait_puback_s: float = 0.0,
    ) -> dict[str, Any]:
        """Publish signed/validated PushProtocol envelope to live speaker MQTT session."""
        clean_dev = (devid or "").strip()
        with self._lock:
            sess = self._sessions.get(clean_dev)
            if sess is None:
                raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "speaker has no live :1883 MQTT session", http_status=409)
            topic, pkt_id = sess.sub_topic, sess.next_pkt_id
            sess.next_pkt_id = (sess.next_pkt_id % 65535) + 1
            subscribed = bool(sess.subscriptions) and any(topic_matches(f, topic) for f in sess.subscriptions)
        if not subscribed:
            raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "speaker MQTT session has not subscribed to push topic", http_status=409)
        envelope = build_push_protocol_envelope(domain=domain, intent=intent, data=data, ttl_s=ttl_s)
        frame = build_publish(topic, json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), qos=qos, packet_id=pkt_id)
        ack_ev = threading.Event() if (qos == 1 and wait_puback_s > 0 and sess.puback_events is not None) else None
        if ack_ev is not None and sess.puback_events is not None:
            sess.puback_events[pkt_id] = ack_ev
        try:
            with sess.write_lock:
                self._safe_sendall(sess.sock, frame)
            acked = ack_ev.wait(wait_puback_s) if ack_ev is not None else False
        except OSError as exc:
            raise MqttBrokerError("MQTT_DEVICE_OFFLINE", f"MQTT socket write failed: {exc}", http_status=409) from exc
        finally:
            if sess.puback_events is not None:
                sess.puback_events.pop(pkt_id, None)
        self._emit({"kind": "mqtt.downlink.published", "devid": clean_dev, "domain": domain, "intent": intent, "message_id": envelope["messageId"], "topic": topic})
        return {"delivered": True, "acked": bool(acked), "message_id": envelope["messageId"], "expired_dt": envelope["expiredDt"], "topic": topic, "domain": domain, "intent": intent}

    def close(self) -> None:
        self._stop_ev.set()
        if (srv := self._srv_sock) is not None:
            self._srv_sock = None
            try:
                srv.close()
            except OSError:
                pass
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            try:
                sess.sock.close()
            except OSError:
                pass
        if self._accept_thread is not None and self._accept_thread.is_alive():
            self._accept_thread.join(timeout=1.5)
