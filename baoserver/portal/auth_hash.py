"""scrypt password hashing, validation helpers, and sliding-window rate limiter (A52)."""
from __future__ import annotations

import base64
from collections import defaultdict, deque
import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Callable

from baoserver.portal.db import PortalRateLimitError, PortalValidationError

USERNAME_RX = re.compile(r"^[a-z0-9_.-]{3,64}$")
SCRYPT_LN = 14  # N = 2**14 = 16384
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
_DUMMY_SALT = b"baoserver-dummy-salt-16b"[:16]


def _b64enc(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii").rstrip("=")


def _b64dec(text: str) -> bytes:
    pad = (-len(text)) % 4
    return base64.b64decode((text + ("=" * pad)).encode("ascii"), validate=True)


def validate_username(username: str) -> str:
    """Normalize and validate login username against allow-list."""
    norm = (username or "").strip().lower()
    if not USERNAME_RX.match(norm):
        raise PortalValidationError("PORTAL_INVALID_USERNAME", "username must be 3..64 chars matching [a-z0-9_.-]")
    return norm


def validate_password_strength(password: str) -> str:
    """Enforce password length bounds while allowing arbitrary Unicode/special characters."""
    if not isinstance(password, str):
        raise PortalValidationError("PORTAL_WEAK_PASSWORD", "password must be a string")
    if len(password) < MIN_PASSWORD_LEN:
        raise PortalValidationError("PORTAL_WEAK_PASSWORD", f"password must be at least {MIN_PASSWORD_LEN} characters")
    if len(password) > MAX_PASSWORD_LEN:
        raise PortalValidationError("PORTAL_WEAK_PASSWORD", f"password must not exceed {MAX_PASSWORD_LEN} characters")
    return password


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Hash a validated password using stdlib scrypt and per-user CSPRNG salt."""
    validate_password_strength(password)
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    if len(raw_salt) < 16:
        raise ValueError("password salt must be at least 16 bytes")
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=raw_salt,
        n=1 << SCRYPT_LN,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f"$scrypt$ln={SCRYPT_LN},r={SCRYPT_R},p={SCRYPT_P}${_b64enc(raw_salt)}${_b64enc(digest)}"


def equalize_unknown_login_timing(password: str) -> None:
    """Run dummy scrypt KDF to equalize latency when user is unknown or disabled."""
    hashlib.scrypt(
        (password or "").encode("utf-8")[:MAX_PASSWORD_LEN],
        salt=_DUMMY_SALT,
        n=1 << SCRYPT_LN,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored PHC scrypt hash in constant time."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    if not password or len(password) > MAX_PASSWORD_LEN:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 5 or parts[0] != "" or parts[1] != "scrypt":
        return False
    try:
        param_map: dict[str, int] = {}
        for item in parts[2].split(","):
            k, _, v = item.partition("=")
            param_map[k] = int(v)
        ln, r, p = param_map["ln"], param_map["r"], param_map["p"]
        if not (10 <= ln <= 20 and 1 <= r <= 32 and 1 <= p <= 8):
            return False
        raw_salt, expected = _b64dec(parts[3]), _b64dec(parts[4])
        if len(raw_salt) < 8 or not expected:
            return False
        derived = hashlib.scrypt(password.encode("utf-8"), salt=raw_salt, n=1 << ln, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def scrub_remote(remote_ip: str) -> str:
    ip = (remote_ip or "").strip()
    if "." in ip and len(parts := ip.split(".")) == 4:
        return ".".join(parts[:3]) + ".0/24"
    if ":" in ip:
        return ip.split(":")[0] + "::/64"
    return "unknown"


def username_hash(username: str) -> str:
    return hashlib.sha256((username or "").encode("utf-8")).hexdigest()[:12]


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_s: float = 300.0,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_s = max(1.0, float(window_s))
        self._now_fn = now_fn or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _prune_locked(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self.window_s
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check(self, key: str) -> None:
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets.get(key)
            if not bucket:
                return
            self._prune_locked(bucket, now)
            if not bucket:
                self._buckets.pop(key, None)
                return
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, int(bucket[0] + self.window_s - now) + 1)
                raise PortalRateLimitError(
                    "PORTAL_RATE_LIMITED",
                    "too many failed attempts; please wait before retrying",
                    retry_after=retry_after,
                )

    def consume(self, key: str, *, error_code: str = "PORTAL_RATE_LIMITED") -> None:
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets[key]
            self._prune_locked(bucket, now)
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, int(bucket[0] + self.window_s - now) + 1)
                raise PortalRateLimitError(error_code, "rate limit exceeded", retry_after=retry_after)
            bucket.append(now)

    def record_failure(self, key: str) -> None:
        now = float(self._now_fn())
        with self._lock:
            bucket = self._buckets[key]
            self._prune_locked(bucket, now)
            bucket.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


__all__ = [
    "MAX_PASSWORD_LEN", "MIN_PASSWORD_LEN", "SCRYPT_DKLEN", "SCRYPT_LN", "SCRYPT_P",
    "SCRYPT_R", "SlidingWindowRateLimiter", "USERNAME_RX", "_DUMMY_SALT",
    "_b64dec", "_b64enc", "equalize_unknown_login_timing", "hash_password",
    "scrub_remote", "username_hash", "validate_password_strength", "validate_username",
    "verify_password",
]
