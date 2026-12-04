"""Pure-Python TLSv1.2 MQTT v3.1.1 downlink broker + PushProtocol envelope builders (T8)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import socket
import ssl
import struct
import threading
import time
from typing import Any, Callable
import uuid

from baoserver.portal.mqtt_store import alarm_uuid_to_int_id

_MQTT_PROTOCOL_NAMES = (b"MQTT", b"MQIsdp")


class MqttBrokerError(RuntimeError):
    """Typed MQTT broker/downlink error."""

    def __init__(self, code: str, message: str, *, http_status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = int(http_status)


def check_tls_san(cert_file: str, expected_host: str) -> dict[str, Any]:
    """Verify TLS server certificate SAN matches <productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com."""
    clean_cert = (cert_file or "").strip()
    clean_host = (expected_host or "").strip().lower()
    if not clean_cert:
        return {"ok": False, "configured": False, "expected_host": clean_host, "sans": [], "error": "tls cert_file not configured"}
    try:
        info = ssl._ssl._test_decode_cert(clean_cert)
        sans = [str(v).strip().lower() for kind, v in (info.get("subjectAltName") or ()) if kind == "DNS"]
        matched = False
        if clean_host:
            for san in sans:
                if san == clean_host:
                    matched = True
                    break
                if san.startswith("*.") and clean_host.endswith(san[1:]) and clean_host.count(".") == san.count("."):
                    matched = True
                    break
        else:
            matched = bool(sans)
        return {
            "ok": bool(matched),
            "configured": True,
            "expected_host": clean_host,
            "sans": sans,
            "error": None if matched else f"certificate SAN {sans} misses required MQTT host {clean_host!r}",
        }
    except Exception as exc:
        return {"ok": False, "configured": True, "expected_host": clean_host, "sans": [], "error": f"{type(exc).__name__}: {exc}"}


def encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    x = int(length)
    while True:
        encoded = x % 128
        x //= 128
        if x > 0:
            encoded |= 128
        out.append(encoded)
        if x <= 0:
            break
    return bytes(out)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("EOF while reading MQTT frame")
        buf.extend(chunk)
    return bytes(buf)


def read_mqtt_packet(sock: socket.socket) -> tuple[int, int, bytes]:
    """Read one complete MQTT v3.1.1 packet -> (packet_type, flags, body)."""
    first = _recv_exact(sock, 1)[0]
    ptype = (first >> 4) & 0x0F
    flags = first & 0x0F
    multiplier = 1
    rem_len = 0
    for _ in range(4):
        b = _recv_exact(sock, 1)[0]
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
    else:
        raise ValueError("malformed MQTT remaining length")
    if rem_len > 262144:
        raise ValueError("MQTT packet exceeds 256 KiB cap")
    body = _recv_exact(sock, rem_len) if rem_len > 0 else b""
    return ptype, flags, body


def _read_utf8(buf: bytes, offset: int) -> tuple[str, int]:
    if offset + 2 > len(buf):
        raise ValueError("truncated MQTT UTF-8 length")
    (slen,) = struct.unpack("!H", buf[offset : offset + 2])
    end = offset + 2 + slen
    if end > len(buf):
        raise ValueError("truncated MQTT UTF-8 payload")
    return buf[offset + 2 : end].decode("utf-8", errors="strict"), end


def encode_mqtt_str(s: str) -> bytes:
    raw = (s or "").encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def build_connack(return_code: int, *, session_present: bool = False) -> bytes:
    sp = 1 if session_present else 0
    return bytes([0x20, 0x02, sp, int(return_code) & 0xFF])


def build_suback(packet_id: int, return_codes: list[int]) -> bytes:
    body = struct.pack("!H", packet_id & 0xFFFF) + bytes(rc & 0xFF for rc in return_codes)
    return bytes([0x90]) + encode_remaining_length(len(body)) + body


def build_pingresp() -> bytes:
    return b"\xd0\x00"


def build_puback(packet_id: int) -> bytes:
    return struct.pack("!BBH", 0x40, 0x02, packet_id & 0xFFFF)


def build_publish(topic: str, payload: bytes, *, qos: int = 1, packet_id: int = 1, retain: bool = False) -> bytes:
    flags = ((qos & 0x03) << 1) | (0x01 if retain else 0)
    header_byte = 0x30 | flags
    var = bytearray(encode_mqtt_str(topic))
    if qos > 0:
        var.extend(struct.pack("!H", packet_id & 0xFFFF))
    body = bytes(var) + payload
    return bytes([header_byte]) + encode_remaining_length(len(body)) + body


def parse_connect_packet(body: bytes) -> dict[str, Any]:
    proto_name, idx = _read_utf8(body, 0)
    if proto_name.encode("ascii", "ignore") not in _MQTT_PROTOCOL_NAMES:
        raise ValueError(f"unsupported MQTT protocol {proto_name!r}")
    if idx + 4 > len(body):
        raise ValueError("truncated MQTT CONNECT header")
    level = body[idx]
    cflags = body[idx + 1]
    (keepalive,) = struct.unpack("!H", body[idx + 2 : idx + 4])
    idx += 4
    client_id, idx = _read_utf8(body, idx)
    if cflags & 0x04:  # Will flag
        _, idx = _read_utf8(body, idx)
        if idx + 2 > len(body):
            raise ValueError("truncated will payload")
        (wlen,) = struct.unpack("!H", body[idx : idx + 2])
        idx += 2 + wlen
    username = ""
    password = ""
    if cflags & 0x80:
        username, idx = _read_utf8(body, idx)
    if cflags & 0x40:
        if idx + 2 > len(body):
            raise ValueError("truncated password")
        (plen,) = struct.unpack("!H", body[idx : idx + 2])
        end = idx + 2 + plen
        if end > len(body):
            raise ValueError("truncated password bytes")
        password = body[idx + 2 : end].decode("utf-8", errors="strict")
        idx = end
    return {
        "protocol": proto_name,
        "level": level,
        "clean_session": bool(cflags & 0x02),
        "keepalive": int(keepalive),
        "client_id": client_id,
        "username": username,
        "password": password,
    }


def parse_subscribe_packet(body: bytes) -> tuple[int, list[tuple[str, int]]]:
    if len(body) < 3:
        raise ValueError("truncated SUBSCRIBE")
    (packet_id,) = struct.unpack("!H", body[0:2])
    idx = 2
    topics: list[tuple[str, int]] = []
    while idx < len(body):
        topic, idx = _read_utf8(body, idx)
        if idx >= len(body):
            raise ValueError("missing SUBSCRIBE QoS byte")
        qos = body[idx] & 0x03
        idx += 1
        topics.append((topic, qos))
    return packet_id, topics


def parse_publish_packet(flags: int, body: bytes) -> tuple[str, int | None, bytes]:
    qos = (flags >> 1) & 0x03
    topic, idx = _read_utf8(body, 0)
    pid = None
    if qos > 0:
        if idx + 2 > len(body):
            raise ValueError("truncated PUBLISH packet_id")
        (pid,) = struct.unpack("!H", body[idx : idx + 2])
        idx += 2
    return topic, pid, body[idx:]


def _topic_matches(sub_filter: str, topic: str) -> bool:
    if sub_filter == "#" or sub_filter == topic:
        return True
    f_parts = sub_filter.split("/")
    t_parts = topic.split("/")
    for i, fp in enumerate(f_parts):
        if fp == "#":
            return True
        if i >= len(t_parts):
            return False
        if fp != "+" and fp != t_parts[i]:
            return False
    return len(f_parts) == len(t_parts)


def build_push_protocol_envelope(
    *,
    domain: str,
    intent: str,
    data: Any,
    ttl_s: int = 300,
    now_s: int | None = None,
    message_id: str = "",
) -> dict[str, Any]:
    """Build exact PushMsgHandler + PushProtocol wire JSON envelope."""
    base_now = int(now_s if now_s is not None else time.time())
    mid = (message_id or "").strip() or str(uuid.uuid4())
    return {
        "code": 200,
        "expiredDt": base_now + max(10, int(ttl_s)),
        "messageId": mid,
        "domain": domain,
        "english_domain": domain,
        "intent": intent,
        "data": data,
    }


def build_inverse_control_push(
    command: str,
    *,
    volume: int | None = None,
    delta: int = 1,
    text: str = "",
    now_s: int | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Map Portal remote control action into exact InverseBean / BizPush payload."""
    cmd = (command or "").strip().lower()
    ts = int(now_s if now_s is not None else time.time())
    action_key = str(uuid.uuid4())

    def _inv(act: str, value: dict[str, Any] | None = None) -> tuple[str, str, dict[str, Any]]:
        bean: dict[str, Any] = {
            "action": act,
            "action_key": action_key,
            "ts_start": ts,
            "ts_expire": ts + 300,
        }
        if value is not None:
            bean["value"] = value
        return "BizInverseControl", "pushAction", bean

    if cmd == "pause":
        return _inv("0")
    if cmd == "play":
        return _inv("1")
    if cmd == "vol_set":
        if volume is None or isinstance(volume, bool) or not (0 <= int(volume) <= 10):
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "volume must be an integer 0..10", http_status=400)
        return _inv("2", {"volume": str(int(volume))})
    if cmd == "next":
        return _inv("4", {"domain": "general_command", "intent": "next_command"})
    if cmd == "prev":
        return _inv("5", {"domain": "general_command", "intent": "previous_command"})
    if cmd == "mic_unmute":
        return _inv("6")
    if cmd == "mic_mute":
        return _inv("7")
    if cmd == "vol_up":
        step = max(1, min(10, int(delta)))
        return _inv("14", {"volumn_delta": str(step)})
    if cmd == "vol_down":
        step = max(1, min(10, int(delta)))
        return _inv("15", {"volumn_delta": str(step)})
    if cmd == "tts_broadcast":
        clean_t = (text or "").strip()
        if not clean_t or len(clean_t) > 200:
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "tts broadcast text must be 1..200 characters", http_status=400)
        return _inv("13", {"domain": "general_command", "intent": "speak", "text": clean_t})
    if cmd == "tts_push_activity":
        clean_t = (text or "").strip()
        if not clean_t or len(clean_t) > 200:
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "tts broadcast text must be 1..200 characters", http_status=400)
        now_dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return "BizPush", "speaker", {
            "taskId": action_key,
            "pushType": 1,
            "title": "Portal 廣播",
            "ttsContent": clean_t,
            "operationType": "manual",
            "showPublishTimeBegin": "00:00",
            "showPublishTimeEnd": "23:59",
            "effectiveTime": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        }
    raise MqttBrokerError("PORTAL_INVALID_INPUT", f"unsupported MQTT control command {command!r}", http_status=400)


_TAIPEI_TZ = timezone(timedelta(hours=8))


def _parse_repeat_week(repeat_mask: Any) -> list[int]:
    rep = str(repeat_mask or "").strip().lower()
    if rep == "daily":
        return [1, 2, 3, 4, 5, 6, 7]
    if rep == "weekdays":
        return [1, 2, 3, 4, 5]
    if rep == "weekends":
        return [6, 7]
    if rep:
        return sorted({int(x) for x in rep.split(",") if x.isdigit() and 1 <= int(x) <= 7})
    return []


def _parse_alarm_time_and_date(alarm: dict[str, Any], *, now_dt: datetime | None = None) -> tuple[int, int, list[int], datetime]:
    hhmm = str(alarm.get("time_hhmm") or "07:00").strip()
    h_str, _, m_str = hhmm.partition(":")
    hour = int(h_str)
    minute = int(m_str)
    week = _parse_repeat_week(alarm.get("repeat_mask"))
    if now_dt is None:
        dt = datetime.now(_TAIPEI_TZ)
    elif now_dt.tzinfo is None:
        dt = now_dt.replace(tzinfo=timezone.utc).astimezone(_TAIPEI_TZ)
    else:
        dt = now_dt.astimezone(_TAIPEI_TZ)
    return hour, minute, week, dt


def build_bigmaster_alarm_push(
    alarm: dict[str, Any],
    *,
    public_base_url: str = "http://192.168.50.12",
    now_dt: datetime | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Build BizSchedule/setBigMaster AlarmBigMasterSlots payload for YouTube/custom ringtone alarms."""
    aid_str = str(alarm.get("alarm_id") or "").strip()
    aid_int = alarm_uuid_to_int_id(aid_str)
    hour, minute, week, tpe_now = _parse_alarm_time_and_date(alarm, now_dt=now_dt)

    if not week:
        super_type = 1
        sub_type = 0
        date_dt = tpe_now + timedelta(days=1) if (hour, minute) <= (tpe_now.hour, tpe_now.minute) else tpe_now
        loop_dates: list[dict[str, Any]] = []
    elif week == [1, 2, 3, 4, 5, 6, 7]:
        super_type = 3
        sub_type = 3
        date_dt = tpe_now
        loop_dates = []
    else:
        super_type = 3
        sub_type = 4
        date_dt = tpe_now
        loop_dates = [
            {
                "loopWeek": ",".join(str(d) for d in week),
                "loopHour": hour,
                "loopMinute": minute,
                "loopSecond": 0,
            }
        ]

    pub = (public_base_url or "http://192.168.50.12").strip().rstrip("/")
    intent_time: dict[str, Any] = {
        "superType": super_type,
        "subType": sub_type,
        "dateYear": date_dt.year,
        "dateMonth": date_dt.month,
        "dateDay": date_dt.day,
        "dateHour": hour,
        "dateMinute": minute,
        "dateSecond": 0,
    }
    if loop_dates:
        intent_time["loopDates"] = loop_dates
    return (
        "BizSchedule",
        "setBigMaster",
        {
            "alarmId": aid_int,
            "soundUrl": f"{pub}/ainirobot/alarm/{aid_str}.m4a",
            "intentTime": intent_time,
        },
    )


def build_alarm_push(op: str, alarm: dict[str, Any], *, now_dt: datetime | None = None) -> tuple[str, str, dict[str, Any]]:
    """Build exact PushAlertProcessor AlarmBean / cancelBigMaster payload (schedule/e.java:104-186)."""
    clean_op = (op or "").strip().lower()
    if clean_op not in ("set_alarm", "modify_alarm", "delete_alarm", "cancelbigmaster", "cancel_big_master"):
        raise ValueError(f"unsupported alarm push op {op!r}")
    aid_int = alarm_uuid_to_int_id(str(alarm.get("alarm_id") or ""))
    if clean_op == "delete_alarm":
        return "BizSchedule", "delete_alarm", {"alarm_id": str(aid_int)}
    if clean_op in ("cancelbigmaster", "cancel_big_master"):
        return "BizSchedule", "cancelBigMaster", {"alarmId": aid_int}

    hour, minute, week, dt = _parse_alarm_time_and_date(alarm, now_dt=now_dt)
    bean = {
        "alarm_id": aid_int,
        "old_alarm_id": aid_int if clean_op == "modify_alarm" else -1,
        "alarm_type": 1,
        "type": 3 if week else 1,
        "sub_type": 0,
        "text": str(alarm.get("label") or ""),
        "time": {"hour": hour, "minute": minute, "second": 0},
        "date": {"year": dt.year, "month": dt.month, "day": dt.day},
        "week": week,
    }
    return "BizSchedule", clean_op, bean


def build_alarm_push_sequence(
    op: str,
    alarm: dict[str, Any],
    *,
    prev_ringtone_type: str | None = None,
    public_base_url: str = "http://192.168.50.12",
    now_dt: datetime | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return ordered BizSchedule packets handling setBigMaster duplicate-entry and delete quirks."""
    clean_op = (op or "").strip().lower()
    new_rtype = str(alarm.get("ringtone_type") or "default").strip().lower()
    prev_rtype = str(prev_ringtone_type or new_rtype or "default").strip().lower()
    enabled = bool(alarm.get("enabled", True))
    involves_bigmaster = (new_rtype == "youtube") or (prev_rtype == "youtube")

    if clean_op == "delete_alarm" or not enabled:
        if involves_bigmaster:
            return [
                build_alarm_push("cancel_big_master", alarm, now_dt=now_dt),
                build_alarm_push("delete_alarm", alarm, now_dt=now_dt),
            ]
        return [build_alarm_push("delete_alarm", alarm, now_dt=now_dt)]

    active = (
        build_bigmaster_alarm_push(alarm, public_base_url=public_base_url, now_dt=now_dt)
        if new_rtype == "youtube"
        else build_alarm_push("set_alarm" if involves_bigmaster else clean_op, alarm, now_dt=now_dt)
    )
    if involves_bigmaster:
        return [
            build_alarm_push("cancel_big_master", alarm, now_dt=now_dt),
            build_alarm_push("delete_alarm", alarm, now_dt=now_dt),
            active,
        ]
    return [active]


def build_dnd_push(dnd_config: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Build exact BizPush/doNotDisturbConfig DisturbConfigBean data payload."""
    enabled = bool(dnd_config.get("enabled"))
    s_h, _, s_m = str(dnd_config.get("start_hhmm") or "23:00").partition(":")
    e_h, _, e_m = str(dnd_config.get("end_hhmm") or "07:00").partition(":")
    return "BizPush", "doNotDisturbConfig", {
        "status": 1 if enabled else 0,
        "config": {
            "from": {"hour": int(s_h), "minute": int(s_m)},
            "to": {"hour": int(e_h), "minute": int(e_m)},
        },
    }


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
        self,
        *,
        bind: str = "0.0.0.0",
        port: int = 1883,
        cert_file: str = "",
        key_file: str = "",
        auth_fn: Callable[[str, str, str], tuple[Any, ...]],
        session_state_fn: Callable[[str, bool, bool], None] | None = None,
        on_subscribe_fn: Callable[[str, list[str]], None] | None = None,
        on_device_ready_fn: Callable[[str], None] | None = None,
        product_key: str = "a1baoserver",
        keepalive_s: int = 60,
        allow_insecure_dev: bool = False,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.bind = bind or "0.0.0.0"
        self.port = int(port)
        self.cert_file = (cert_file or "").strip()
        self.key_file = (key_file or "").strip()
        self._auth_fn = auth_fn
        self._session_state_fn = session_state_fn
        self._on_subscribe_fn = on_subscribe_fn
        self._on_device_ready_fn = on_device_ready_fn
        self.product_key = (product_key or "a1baoserver").strip()
        self.keepalive_s = max(15, int(keepalive_s))
        self.allow_insecure_dev = bool(allow_insecure_dev)
        self._log_fn = log_fn

        self._lock = threading.RLock()
        self._sessions: dict[str, _MqttClientSession] = {}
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
        self._srv_sock = sock
        self.bound_port = int(sock.getsockname()[1])
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="baoserver-mqtt-accept",
            daemon=True,
        )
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
            t = threading.Thread(
                target=self._serve_client,
                args=(raw_conn, peer),
                name="baoserver-mqtt-client",
                daemon=True,
            )
            t.start()

    def _update_session_state(self, devid: str, online: bool, connected: bool) -> None:
        if self._session_state_fn is not None:
            try:
                self._session_state_fn(devid, online, connected)
            except Exception:
                pass

    def _update_subscription_store(self, devid: str, topics: list[str]) -> None:
        if self._on_subscribe_fn is not None:
            try:
                self._on_subscribe_fn(devid, topics)
            except Exception:
                pass

    def _notify_device_ready(self, devid: str) -> None:
        cb = self._on_device_ready_fn
        if cb is None or not devid:
            return

        def _run() -> None:
            try:
                cb(devid)
            except Exception as exc:
                self._emit({"kind": "mqtt.device_ready_error", "devid": devid, "error": str(exc)})

        threading.Thread(target=_run, name=f"baoserver-mqtt-ready-{devid[:12]}", daemon=True).start()

    def _serve_client(self, raw_conn: socket.socket, peer: Any) -> None:
        conn: socket.socket = raw_conn
        devid = ""
        sess: _MqttClientSession | None = None
        try:
            conn.settimeout(15.0)
            if self._ssl_ctx is not None:
                conn = self._ssl_ctx.wrap_socket(raw_conn, server_side=True)
            ptype, _flags, body = read_mqtt_packet(conn)
            if ptype != 1:
                return
            info = parse_connect_packet(body)
            auth_res = self._auth_fn(
                info["client_id"],
                info["username"],
                info["password"],
            )
            if len(auth_res) >= 4:
                ok, auth_devid, default_topic, previously_subscribed = (
                    bool(auth_res[0]),
                    str(auth_res[1]),
                    str(auth_res[2]),
                    bool(auth_res[3]),
                )
            else:
                ok, auth_devid, default_topic = bool(auth_res[0]), str(auth_res[1]), str(auth_res[2])
                previously_subscribed = False
            if not ok or not auth_devid:
                conn.sendall(build_connack(0x05))  # Not Authorized
                self._emit({"kind": "mqtt.auth_failed", "peer": str(peer), "client_id": info["client_id"][:80]})
                return

            devid = auth_devid
            ka = max(15, int(info["keepalive"] or self.keepalive_s))
            conn.settimeout(float(ka) * 1.5 + 5.0)
            now_m = time.monotonic()
            eff_topic = default_topic or f"/{self.product_key}/{devid}/data"
            initial_subs = [eff_topic] if (previously_subscribed and eff_topic) else []
            sess = _MqttClientSession(
                devid=devid,
                client_id=info["client_id"],
                sock=conn,
                sub_topic=eff_topic,
                subscriptions=initial_subs,
                write_lock=threading.Lock(),
                connected_at=now_m,
                last_seen_at=now_m,
                puback_events={},
            )
            stale: _MqttClientSession | None = None
            with self._lock:
                stale = self._sessions.get(devid)
                self._sessions[devid] = sess
            if stale is not None and stale.sock is not conn:
                try:
                    stale.sock.close()
                except OSError:
                    pass
            conn.sendall(build_connack(0x00))
            self._update_session_state(devid, True, True)
            self._emit({"kind": "mqtt.client.connected", "devid": devid, "peer": str(peer)})
            if initial_subs:
                self._emit(
                    {
                        "kind": "mqtt.client.subscription_restored",
                        "devid": devid,
                        "topic": eff_topic,
                        "reason": "reconnect_cache",
                    }
                )
                self._notify_device_ready(devid)

            while not self._stop_ev.is_set():
                ptype, flags, body = read_mqtt_packet(conn)
                sess.last_seen_at = time.monotonic()
                if ptype == 12:  # PINGREQ
                    with sess.write_lock:
                        conn.sendall(build_pingresp())
                    self._update_session_state(devid, True, False)
                elif ptype == 8:  # SUBSCRIBE
                    pid, items = parse_subscribe_packet(body)
                    granted: list[int] = []
                    with self._lock:
                        for tfilt, req_qos in items:
                            if tfilt and tfilt not in sess.subscriptions:
                                sess.subscriptions.append(tfilt)
                            granted.append(min(1, req_qos))
                    topics = [t for t, _ in items]
                    self._update_subscription_store(devid, topics)
                    with sess.write_lock:
                        conn.sendall(build_suback(pid, granted))
                    self._emit({"kind": "mqtt.client.subscribed", "devid": devid, "topics": topics})
                    self._notify_device_ready(devid)
                elif ptype == 10:  # UNSUBSCRIBE
                    if len(body) >= 2:
                        (pid,) = struct.unpack("!H", body[:2])
                        with sess.write_lock:
                            conn.sendall(struct.pack("!BBH", 0xB0, 0x02, pid))
                elif ptype == 3:  # PUBLISH
                    qos = (flags >> 1) & 0x03
                    _topic, pid, _payload = parse_publish_packet(flags, body)
                    if qos == 1 and pid is not None:
                        with sess.write_lock:
                            conn.sendall(build_puback(pid))
                    self._update_session_state(devid, True, False)
                elif ptype == 4:  # PUBACK
                    if len(body) >= 2 and sess.puback_events is not None:
                        (pid,) = struct.unpack("!H", body[:2])
                        ev = sess.puback_events.get(pid)
                        if ev is not None:
                            ev.set()
                elif ptype == 14:  # DISCONNECT
                    break
                else:
                    break
        except Exception:
            pass
        finally:
            if devid and sess is not None:
                removed = False
                with self._lock:
                    if self._sessions.get(devid) is sess:
                        self._sessions.pop(devid, None)
                        removed = True
                if removed:
                    self._update_session_state(devid, False, False)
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
            if sess is None:
                return False
            return bool(sess.subscriptions) and any(_topic_matches(f, sess.sub_topic) for f in sess.subscriptions)

    def list_online_devices(self) -> list[str]:
        with self._lock:
            return sorted(self._sessions.keys())

    def publish_push_protocol(
        self,
        devid: str,
        *,
        domain: str,
        intent: str,
        data: Any,
        ttl_s: int = 300,
        qos: int = 1,
        wait_puback_s: float = 0.0,
    ) -> dict[str, Any]:
        """Publish signed/validated PushProtocol envelope to live speaker MQTT session."""
        clean_dev = (devid or "").strip()
        with self._lock:
            sess = self._sessions.get(clean_dev)
            if sess is None:
                raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "speaker has no live :1883 MQTT session", http_status=409)
            topic = sess.sub_topic
            pkt_id = sess.next_pkt_id
            sess.next_pkt_id = (sess.next_pkt_id % 65535) + 1
            subscribed = bool(sess.subscriptions) and any(_topic_matches(f, topic) for f in sess.subscriptions)

        if not subscribed:
            raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "speaker MQTT session has not subscribed to push topic", http_status=409)

        envelope = build_push_protocol_envelope(domain=domain, intent=intent, data=data, ttl_s=ttl_s)
        raw_json = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        frame = build_publish(topic, raw_json, qos=qos, packet_id=pkt_id)
        ack_ev: threading.Event | None = None
        if qos == 1 and wait_puback_s > 0 and sess.puback_events is not None:
            ack_ev = threading.Event()
            sess.puback_events[pkt_id] = ack_ev
        try:
            with sess.write_lock:
                sess.sock.sendall(frame)
            acked = ack_ev.wait(wait_puback_s) if ack_ev is not None else False
        except OSError as exc:
            raise MqttBrokerError("MQTT_DEVICE_OFFLINE", f"MQTT socket write failed: {exc}", http_status=409) from exc
        finally:
            if sess.puback_events is not None:
                sess.puback_events.pop(pkt_id, None)

        self._emit(
            {
                "kind": "mqtt.downlink.published",
                "devid": clean_dev,
                "domain": domain,
                "intent": intent,
                "message_id": envelope["messageId"],
                "topic": topic,
            }
        )
        return {
            "delivered": True,
            "acked": bool(acked),
            "message_id": envelope["messageId"],
            "expired_dt": envelope["expiredDt"],
            "topic": topic,
            "domain": domain,
            "intent": intent,
        }

    def close(self) -> None:
        self._stop_ev.set()
        srv = self._srv_sock
        self._srv_sock = None
        if srv is not None:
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
