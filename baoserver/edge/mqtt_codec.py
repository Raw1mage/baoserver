"""MQTT v3.1.1 binary packet codec, TLS SAN verification, and topic matching (A23)."""
from __future__ import annotations

import socket
import ssl
import struct
from typing import Any

_MQTT_PROTOCOL_NAMES = (b"MQTT", b"MQIsdp")


def check_tls_san(cert_file: str, expected_host: str) -> dict[str, Any]:
    """Verify TLS server certificate SAN matches <productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com."""
    clean_cert, clean_host = (cert_file or "").strip(), (expected_host or "").strip().lower()
    if not clean_cert:
        return {"ok": False, "configured": False, "expected_host": clean_host, "sans": [], "error": "tls cert_file not configured"}
    try:
        info = ssl._ssl._test_decode_cert(clean_cert)
        sans = [str(v).strip().lower() for kind, v in (info.get("subjectAltName") or ()) if kind == "DNS"]
        matched = bool(sans) if not clean_host else any(
            san == clean_host or (san.startswith("*.") and clean_host.endswith(san[1:]) and clean_host.count(".") == san.count("."))
            for san in sans
        )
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
    out, x = bytearray(), int(length)
    while True:
        encoded, x = x % 128, x // 128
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
    ptype, flags = (first >> 4) & 0x0F, first & 0x0F
    multiplier, rem_len = 1, 0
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
    return ptype, flags, (_recv_exact(sock, rem_len) if rem_len > 0 else b"")


def try_pop_mqtt_packet(buf: bytearray) -> tuple[int, int, bytes] | None:
    """Non-blocking frame decoder: pop one complete MQTT packet from `buf`, or return None."""
    if len(buf) < 2:
        return None
    first = buf[0]
    ptype, flags = (first >> 4) & 0x0F, first & 0x0F
    multiplier, rem_len, idx = 1, 0, 1
    while True:
        if idx >= len(buf):
            return None
        b = buf[idx]
        idx += 1
        rem_len += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            break
        multiplier *= 128
        if idx >= 5:
            raise ValueError("malformed MQTT remaining length")
    if rem_len > 262144:
        raise ValueError("MQTT packet exceeds 256 KiB cap")
    total_len = idx + rem_len
    if len(buf) < total_len:
        return None
    body = bytes(buf[idx:total_len])
    del buf[:total_len]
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
    return bytes([0x20, 0x02, 1 if session_present else 0, int(return_code) & 0xFF])


def build_suback(packet_id: int, return_codes: list[int]) -> bytes:
    body = struct.pack("!H", packet_id & 0xFFFF) + bytes(rc & 0xFF for rc in return_codes)
    return bytes([0x90]) + encode_remaining_length(len(body)) + body


def build_pingresp() -> bytes:
    return b"\xd0\x00"


def build_puback(packet_id: int) -> bytes:
    return struct.pack("!BBH", 0x40, 0x02, packet_id & 0xFFFF)


def build_publish(topic: str, payload: bytes, *, qos: int = 1, packet_id: int = 1, retain: bool = False) -> bytes:
    header_byte = 0x30 | (((qos & 0x03) << 1) | (0x01 if retain else 0))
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
    level, cflags = body[idx], body[idx + 1]
    (keepalive,) = struct.unpack("!H", body[idx + 2 : idx + 4])
    idx += 4
    client_id, idx = _read_utf8(body, idx)
    if cflags & 0x04:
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
    return {
        "protocol": proto_name, "level": level, "clean_session": bool(cflags & 0x02),
        "keepalive": int(keepalive), "client_id": client_id, "username": username, "password": password,
    }


def parse_subscribe_packet(body: bytes) -> tuple[int, list[tuple[str, int]]]:
    if len(body) < 3:
        raise ValueError("truncated SUBSCRIBE")
    (packet_id,), idx, topics = struct.unpack("!H", body[0:2]), 2, []
    while idx < len(body):
        topic, idx = _read_utf8(body, idx)
        if idx >= len(body):
            raise ValueError("missing SUBSCRIBE QoS byte")
        topics.append((topic, body[idx] & 0x03))
        idx += 1
    return packet_id, topics


def parse_publish_packet(flags: int, body: bytes) -> tuple[str, int | None, bytes]:
    qos, (topic, idx), pid = (flags >> 1) & 0x03, _read_utf8(body, 0), None
    if qos > 0:
        if idx + 2 > len(body):
            raise ValueError("truncated PUBLISH packet_id")
        (pid,) = struct.unpack("!H", body[idx : idx + 2])
        idx += 2
    return topic, pid, body[idx:]


def topic_matches(sub_filter: str, topic: str) -> bool:
    if sub_filter in ("#", topic):
        return True
    f_parts, t_parts = sub_filter.split("/"), topic.split("/")
    for i, fp in enumerate(f_parts):
        if fp == "#":
            return True
        if i >= len(t_parts) or (fp != "+" and fp != t_parts[i]):
            return False
    return len(f_parts) == len(t_parts)
