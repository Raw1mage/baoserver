#!/usr/bin/env python3
"""Cooee-style Wi-Fi provisioning packet plan for the baobao speaker (dry-run by default).

Derived from (a Python port of) the MIT-licensed public sender
  https://github.com/NeonBeanbag/GravityPlusPlus  (_refs/apk/airkiss_send.mjs, LICENSE fetched 2026-12-01)
  MIT License, Copyright (c) 2026 NeonBeanbag
  Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
  associated documentation files (the "Software"), to deal in the Software without restriction, including
  without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
  copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
  following conditions: The above copyright notice and this permission notice shall be included in all
  copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF
  ANY KIND (full text: https://raw.githubusercontent.com/NeonBeanbag/GravityPlusPlus/main/LICENSE).

Status: UNVERIFIED against the speaker until a live test (docs/reverse-engineering/wifi-provisioning.md s6).
Constants (key, nonce) match the speaker's own libxiaobaoRk3229.so defaults; see the doc.

Wire model (information rides only in UDP payload LENGTHS, destination port 1503):
  frame  = [0x20][len(tlv)+18][8 x 0x00] + AES-128-CCM(tlv, aad=first 10 bytes, tag 8) + tag
  tlv    = 00|len|SSID  03|len|PASSWORD  02|04|sender-IPv4(dotted order)
  round i (0..len(frame)-1) sends 3 packets, ~8 ms apart:
     multicast 239.254.frame[G].frame[G+1]   length G      (G += 2 per round, wraps to 0)
     broadcast 255.255.255.255               length i+20
     broadcast 255.255.255.255               length frame[i]+180
  then the whole pass repeats after a 1 s gap.

Password convention of the speaker app (static, a/a/c.java:52-58): the "password" field carries two extra
trailing digits: key-mgmt index (1 = WPA-PSK, 0 = open) then hidden flag (1/0). `with_suffix()` adds them.

Safety: no network I/O unless --send is given. The password is never taken from argv: use the env var
BAOBAO_WIFI_PSK or the interactive prompt. Tests use dummy values only.
"""
from __future__ import annotations

import argparse
import getpass
import os
import socket
import sys
import time
from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

PORT = 1503
BCAST = "255.255.255.255"
HEAD_OFF = 20
DATA_OFF = 180
HDR_LEN = 18  # 10-byte header + 8-byte tag
KEY = b"abcdabcdabcdabcd"  # speaker lib default blob @ .data 0xeb14 (static)
NONCE = bytes(8) + b"wiced"  # 13 bytes; speaker lib blob: 8 zero bytes then "wiced..."
PACE_MS = 8
GAP_MS = 1000


def with_suffix(password: str, key_mgmt: int = 1, hidden: bool = False) -> str:
    """Append the speaker app's 2-digit suffix (KM digit, hidden digit). Open network: key_mgmt=0."""
    if key_mgmt not in range(0, 10):
        raise ValueError("key_mgmt must be one digit")
    return f"{password}{key_mgmt}{1 if hidden else 0}"


def extra_value(sender_ip: str) -> int:
    """`extra` the speaker app receives: the sender IPv4 as a byte-swapped (Android getIpAddress style) int.

    Static reading of bcast_get_extra (libxiaobaoRk3229.so 0x9d54-0x9d6e): the TLV 02|04 bytes are stored
    big-endian, then fully byte-swapped. UNVERIFIED live. Must be non-zero (a/a/c.java:46).
    """
    q = [int(x) for x in sender_ip.split(".")]
    return q[0] | q[1] << 8 | q[2] << 16 | q[3] << 24


def build_tlv(ssid: str, password: str, sender_ip: Optional[str]) -> bytes:
    s = ssid.encode("utf-8")[:32]
    p = password.encode("utf-8")[:64]
    out = bytes([0x00, len(s)]) + s + bytes([0x03, len(p)]) + p
    if sender_ip:
        q = [int(x) for x in sender_ip.split(".")]
        if len(q) != 4 or any(not 0 <= x <= 255 for x in q):
            raise ValueError(f"bad IPv4: {sender_ip!r}")
        out += bytes([0x02, 0x04]) + bytes(q)
    return out


def build_frame(tlv: bytes) -> bytes:
    hdr = bytes([0x20, len(tlv) + HDR_LEN]) + NONCE[:8]
    ct_tag = AESCCM(KEY, tag_length=8).encrypt(NONCE, tlv, hdr)  # ciphertext || tag
    frame = hdr + ct_tag
    assert len(frame) == len(tlv) + HDR_LEN
    return frame


def open_frame(frame: bytes) -> bytes:
    """Inverse of build_frame (self-check only; a model, not the speaker's native decoder)."""
    hdr, ct_tag = frame[:10], frame[10:]
    return AESCCM(KEY, tag_length=8).decrypt(NONCE, ct_tag, hdr)


@dataclass(frozen=True)
class Pkt:
    rnd: int
    dst: str
    length: int  # UDP payload length in bytes


def plan_pass(frame: bytes, g0: int = 0) -> Iterator[Pkt]:
    fp = len(frame)
    g = g0
    for i in range(fp):
        hi = frame[g + 1] if g + 1 < fp else 0
        yield Pkt(i, f"239.254.{frame[g]}.{hi}", g)
        g += 2
        if g >= fp:
            g = 0
        yield Pkt(i, BCAST, i + HEAD_OFF)
        yield Pkt(i, BCAST, frame[i] + DATA_OFF)


def groups_of(frame: bytes, g0: int = 0) -> List[str]:
    seen: List[str] = []
    for p in plan_pass(frame, g0):
        if p.dst != BCAST and p.dst not in seen:
            seen.append(p.dst)
    return seen


def decode_model(packets: List[Tuple[str, int]]) -> bytes:
    """Model of the receive side of THIS plan: pair bcast (i+20) with the next bcast (byte+180).

    Not a port of the speaker's firmware (not recovered); it only proves the plan is self-consistent.
    """
    slots = {}
    bc = [n for d, n in packets if d == BCAST]
    for a, b in zip(bc[0::2], bc[1::2]):
        slots[a - HEAD_OFF] = b - DATA_OFF
    return bytes(slots[i] for i in range(len(slots)))


def run_send(frame: bytes, local: str, g0: int, passes: int) -> None:  # pragma: no cover (live only)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local))
    sock.bind((local, 0))
    payload = bytes([0x41]) * (DATA_OFF + 256)
    for n in range(passes):
        nxt = time.monotonic()
        for p in plan_pass(frame, g0):
            sock.sendto(payload[: p.length], (p.dst, PORT))
            if p.dst == BCAST and p.length >= DATA_OFF:  # last packet of the round
                nxt += PACE_MS / 1000
                while time.monotonic() < nxt:
                    pass
        print(f"pass {n + 1}/{passes} sent", file=sys.stderr)
        time.sleep(GAP_MS / 1000)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ssid", required=True)
    ap.add_argument("--sender-ip", required=True, help="IPv4 of this host on the target AP (becomes 'extra')")
    ap.add_argument("--key-mgmt", type=int, default=1, help="1=WPA-PSK (default), 0=open")
    ap.add_argument("--hidden", action="store_true")
    ap.add_argument("--g0", type=int, default=0, help="initial multicast counter (public sender: 0; lib .data: 9)")
    ap.add_argument("--rounds", type=int, default=12, help="rounds to print in the plan")
    ap.add_argument("--send", action="store_true", help="REALLY transmit (default: dry-run, prints plan only)")
    ap.add_argument("--passes", type=int, default=30)
    a = ap.parse_args(argv)

    pw = os.environ.get("BAOBAO_WIFI_PSK")
    if pw is None:
        pw = "" if a.key_mgmt == 0 else getpass.getpass("Wi-Fi password (not echoed): ")
    tlv = build_tlv(a.ssid, with_suffix(pw, a.key_mgmt, a.hidden), a.sender_ip)
    frame = build_frame(tlv)
    assert open_frame(frame) == tlv
    pk = list(plan_pass(frame, a.g0))
    print(f"ssid_len={len(a.ssid.encode())} tlv={len(tlv)}B frame={len(frame)}B rounds={len(frame)} "
          f"packets/pass={len(pk)} pass_time~{len(frame) * PACE_MS} ms gap={GAP_MS} ms port={PORT}")
    print("rnd | dst                   | udp_len")
    for p in pk[: a.rounds * 3]:
        print(f"{p.rnd:3d} | {p.dst:21s} | {p.length}")
    print(f"multicast groups to join: {len(groups_of(frame, a.g0))}")
    if not a.send:
        print("DRY-RUN: nothing transmitted (use --send to transmit).")
        return 0
    run_send(frame, a.sender_ip, a.g0, a.passes)  # pragma: no cover
    return 0


if __name__ == "__main__":
    sys.exit(main())
