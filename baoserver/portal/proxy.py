"""Fail-closed trusted reverse proxy verification and client IP/scheme extraction (A1)."""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
from typing import Any, Callable, Mapping, Sequence


@dataclass(frozen=True)
class ClientOriginContext:
    """Verified client origin resolved from direct socket and optional trusted proxy headers."""

    client_ip: str
    is_https: bool
    via_trusted_proxy: bool
    cookie_secure: bool
    spoof_ignored: bool = False
    spoofed_proto: str = ""


def _get_header(headers: Mapping[str, str], target: str) -> str:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return str(v or "").strip()
    return ""


def _normalize_ip(raw_ip: str) -> str | None:
    s = (raw_ip or "").strip()
    if not s:
        return None
    if s.startswith("[") and "]" in s:
        s = s[1 : s.index("]")]
    elif s.count(":") == 1 and "." in s:
        # Strip IPv4:port if present.
        s = s.split(":", 1)[0]
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


def normalize_trusted_proxy_ips(raw_ips: Sequence[str] | None) -> frozenset[str]:
    """Canonicalize an allowlist of trusted reverse proxy IP addresses."""
    if not raw_ips:
        return frozenset()
    out: set[str] = set()
    for item in raw_ips:
        norm = _normalize_ip(str(item or ""))
        if norm:
            out.add(norm)
    return frozenset(out)


def _extract_rightmost_untrusted_ip(
    xff_raw: str,
    xreal_raw: str,
    trusted_set: frozenset[str],
    peer_ip: str,
) -> str:
    if xff_raw:
        hops = [h.strip() for h in xff_raw.split(",") if h.strip()]
        # Walk right-to-left skipping trusted reverse proxies to resist leftmost client spoofing.
        for hop in reversed(hops):
            norm = _normalize_ip(hop)
            if norm and norm not in trusted_set:
                return norm
    if xreal_raw:
        norm_real = _normalize_ip(xreal_raw)
        if norm_real:
            return norm_real
    return peer_ip


def resolve_client_context(
    headers: Mapping[str, str],
    *,
    remote_ip: str = "127.0.0.1",
    is_tls_conn: bool = False,
    trusted_proxy_ips: Sequence[str] | None = ("192.168.50.89",),
    allow_insecure_http_dev: bool = False,
    log_fn: Callable[[dict[str, Any]], None] | None = None,
) -> ClientOriginContext:
    """Resolve client_ip, HTTPS status, and cookie Security flag fail-closed.

    Forwarded headers (`X-Forwarded-Proto`, `X-Forwarded-For`, `X-Real-IP`) are
    honored ONLY when the direct TCP peer matches `trusted_proxy_ips`.
    """
    peer = _normalize_ip(remote_ip) or (remote_ip or "127.0.0.1").strip() or "127.0.0.1"
    trusted_set = normalize_trusted_proxy_ips(trusted_proxy_ips)

    fwd_proto = _get_header(headers, "X-Forwarded-Proto")
    fwd_for = _get_header(headers, "X-Forwarded-For")
    real_ip = _get_header(headers, "X-Real-IP")

    if peer not in trusted_set:
        spoof_ignored = bool(fwd_proto or fwd_for)
        if spoof_ignored and log_fn is not None:
            try:
                log_fn(
                    {
                        "kind": "portal.proxy.untrusted_spoof_ignored",
                        "client_ip": peer,
                        "spoofed_proto": fwd_proto.split(",", 1)[0].strip().lower()[:32],
                        "peer_ip": peer,
                    }
                )
            except Exception:
                pass
        is_https = bool(is_tls_conn)
        return ClientOriginContext(
            client_ip=peer,
            is_https=is_https,
            via_trusted_proxy=False,
            cookie_secure=(not bool(allow_insecure_http_dev)) or is_https,
            spoof_ignored=spoof_ignored,
            spoofed_proto=fwd_proto.split(",", 1)[0].strip().lower() if spoof_ignored else "",
        )

    client_ip = _extract_rightmost_untrusted_ip(fwd_for, real_ip, trusted_set, peer)
    proto_token = fwd_proto.split(",", 1)[0].strip().lower()
    is_https = bool(is_tls_conn) or (proto_token == "https")
    return ClientOriginContext(
        client_ip=client_ip,
        is_https=is_https,
        via_trusted_proxy=True,
        cookie_secure=(not bool(allow_insecure_http_dev)) or is_https,
        spoof_ignored=False,
        spoofed_proto="",
    )
