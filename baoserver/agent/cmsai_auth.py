"""CMSAI secret token reader, credential guards, and outbound/inbound signing helpers (A41)."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
from typing import Callable, Mapping

from baoserver.agent.base import AgentError
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.providers.vertex_transport import (
    ALLOWED_AUTH_MODES,
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    Ed25519KeySigner,
    VertexTransportError,
    sign_ext_ed25519_headers,
)

RESERVED_OUTBOUND_HEADERS: frozenset[str] = frozenset(
    {
        "cookie",
        "authorization",
        "content-type",
        "x-ext-client",
        "x-ext-ts",
        "x-ext-nonce",
        "x-ext-sig",
    }
)
_HEX64_RX = re.compile(r"^[0-9a-fA-F]{64}$")


class CmsaiHookError(AgentError):
    """Typed error raised on cmsai_hook transport, auth, config, or contract failures."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        detail: str = "",
        adapter: str = "cmsai_hook",
    ):
        super().__init__(code, message, adapter=adapter)
        self.http_status = http_status
        self.retry_after = retry_after
        self.detail = detail

    def __str__(self) -> str:
        parts = [self.adapter, self.code] if self.adapter else [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"[{':'.join(parts)}] {self.message}"


def redact_text(text: str, secrets_to_mask: tuple[str, ...]) -> str:
    out = text
    for sec in secrets_to_mask:
        if sec and sec in out:
            out = out.replace(sec, "<REDACTED>")
    return out


class SecretTokenReader:
    """Thread-safe stat-cached secret file reader guarded by `check_secret_file`."""

    def __init__(self, path: str, label: str, *, error_prefix: str = "token"):
        self.path = path
        self.label = label
        self.error_prefix = error_prefix
        self._lock = threading.Lock()
        self._cached_token: str | None = None
        self._cached_stat: tuple[int, int] | None = None

    def load(self) -> str:
        with self._lock:
            try:
                check_secret_file(self.path, required=True)
            except SecretPermissionError as e:
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError(f"{self.error_prefix}_permission", str(e)) from e
            except ConfigError as e:
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError(f"{self.error_prefix}_missing", str(e)) from e

            try:
                st = os.stat(self.path)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_stat == sig:
                    return self._cached_token
                with open(self.path, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as e:
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError(
                    f"{self.error_prefix}_read_error",
                    f"failed to read {self.label} file {self.path}: {e}",
                ) from e

            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError(
                    f"{self.error_prefix}_invalid",
                    f"{self.label} file is empty or multi-line: {self.path}",
                )

            self._cached_token = token
            self._cached_stat = sig
            return token


def build_outbound_headers(
    *,
    default_headers: Mapping[str, str],
    auth_mode: str,
    client_id: str,
    ed25519_key_file: str,
    ed25519_signer: Ed25519KeySigner,
    bearer_token_reader: SecretTokenReader,
    epoch_clock: Callable[[], float],
    nonce_fn: Callable[[], str],
    method: str,
    url: str,
    raw_body: bytes,
    include_content_type: bool,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Build sanitized outbound HTTP headers with Ed25519 signature or Bearer token."""
    hdrs: dict[str, str] = {}
    for k, v in default_headers.items():
        if k.lower() not in RESERVED_OUTBOUND_HEADERS:
            hdrs[k] = v
    hdrs.setdefault("Accept", "application/json")
    if include_content_type:
        hdrs["Content-Type"] = "application/json; charset=utf-8"

    if auth_mode == "ed25519":
        ts = str(int(epoch_clock()))
        nonce = str(nonce_fn()).strip()
        if not nonce or any(ch in nonce for ch in ("\r", "\n")):
            raise CmsaiHookError("auth_sign_error", "generated nonce is invalid")
        try:
            sig_hdrs = sign_ext_ed25519_headers(
                client_id=client_id,
                method=method,
                url=url,
                raw_body=raw_body,
                key_file=ed25519_key_file,
                ts=ts,
                nonce=nonce,
                signer=ed25519_signer,
            )
        except VertexTransportError as e:
            raise CmsaiHookError(e.code, e.message) from e
        hdrs.update(sig_hdrs)
        return hdrs, ()

    token = bearer_token_reader.load()
    hdrs["Authorization"] = f"Bearer {token}"
    return hdrs, (token,)


def verify_callback_hmac(
    callback_secret_reader: SecretTokenReader | None,
    headers: Mapping[str, str] | None,
    raw_bytes: bytes,
) -> bool:
    """Verify inbound HMAC-SHA256 signature from X-Ext-Signature or X-Hook-Signature."""
    if callback_secret_reader is None:
        raise CmsaiHookError("callback_secret_missing", "callback_secret_file is not configured")
    secret = callback_secret_reader.load()

    ext_sig = ""
    hook_sig = ""
    if headers:
        for k, v in headers.items():
            lk = str(k).strip().lower()
            if lk == "x-ext-signature":
                ext_sig = str(v).strip()
            elif lk == "x-hook-signature":
                hook_sig = str(v).strip()

    raw_sig = ext_sig or hook_sig
    if not raw_sig:
        return False

    hex_part = raw_sig[7:].strip() if raw_sig.lower().startswith("sha256=") else raw_sig
    if not _HEX64_RX.match(hex_part):
        return False

    expected_hex = hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest().lower()
    return hmac.compare_digest(hex_part.lower().encode("ascii"), expected_hex.encode("ascii"))


__all__ = [
    "ALLOWED_AUTH_MODES",
    "CmsaiHookError",
    "DEFAULT_AUTH_MODE",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_CMSGW_TOKEN_FILE",
    "DEFAULT_ED25519_KEY_FILE",
    "Ed25519KeySigner",
    "RESERVED_OUTBOUND_HEADERS",
    "SecretTokenReader",
    "build_outbound_headers",
    "redact_text",
    "verify_callback_hmac",
]
