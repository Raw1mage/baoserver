"""Pluggable Vertex AI generateContent HTTP transport (D-7, D-13, cmsgw Wave 1A).

Primary mode (`cmsgw_relay`) sends Vertex `generateContent` JSON payloads wrapped in the
Wave 1A envelope (`{"model": ..., "location": ..., "body": ...}`) to CMSAI's
`cmsgw` Mode A Vertex Relay endpoint (`POST /api/v2/ext/<client_id>/model/generateContent`).

Default authentication uses Assume-Breach Ed25519 request signing (`auth_mode="ed25519"`)
with a private key PEM read from `/etc/baoserver/cmsgw-ed25519.key` (permission-checked
via `check_secret_file`, cached by `(mtime_ns, size)`, never logged). Optional
`auth_mode="bearer"` remains supported only when explicitly configured.

Standing ruling D-13:
- Primary GCP project is pinned to `project-79748e66-c07c-48d1-b0b` (`raw.example.com`).
- Never auto-switch or rotate to another GCP project or account on any error.
- Never configure `gemini-2.5-flash` / `gemini-2.5-pro` (non-TTS), which return HTTP 404
  on the pinned project.
"""
from __future__ import annotations

import base64
from datetime import timezone
import email.utils
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

PINNED_GCP_PROJECT = "project-79748e66-c07c-48d1-b0b"
DEFAULT_CLIENT_ID = "baoserver"
DEFAULT_AUTH_MODE = "ed25519"
ALLOWED_AUTH_MODES: tuple[str, ...] = ("ed25519", "bearer")
DEFAULT_ED25519_KEY_FILE = "/etc/baoserver/cmsgw-ed25519.key"
DEFAULT_CMSGW_TOKEN_FILE = "/etc/baoserver/cmsgw.token"
DEFAULT_ENDPOINT_TEMPLATE = "{base_url}/api/v2/ext/{client_id}/model/generateContent"
DEFAULT_TIMEOUT_S = 60.0
MIN_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024

ALLOWED_LOCATIONS: tuple[str, ...] = ("global", "us-central1")
SUPPORTED_MODELS: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.1-pro-preview",
    "gemini-2.5-flash-preview-tts",
    "gemini-2.5-pro-preview-tts",
)
FORBIDDEN_MODELS: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
)

_SAFE_SEGMENT_RX = re.compile(r"^[A-Za-z0-9._-]+$")
_RESERVED_HEADER_NAMES = frozenset(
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

HttpPostFn = Callable[
    [str, bytes, dict[str, str], float, int],
    tuple[int, bytes] | tuple[int, bytes, dict[str, str]],
]


class VertexTransportError(RuntimeError):
    """Typed error raised on Vertex transport, config, auth, or API failures (D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        mode: str = "",
        project: str = PINNED_GCP_PROJECT,
        location: str = "",
        model: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.mode = mode
        self.project = project
        self.location = location
        self.model = model

    def __str__(self) -> str:
        parts = [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"[vertex_transport:{':'.join(parts)}] {self.message}"


def _read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
    """Read HTTP response stream incrementally without exceeding `max_bytes`."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = min(65536, max_bytes + 1)
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise VertexTransportError(
                "response_too_large",
                f"Vertex response exceeded max_response_bytes ({max_bytes} bytes)",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _headers_to_dict(hdrs: Any) -> dict[str, str]:
    if not hdrs:
        return {}
    if isinstance(hdrs, dict):
        return {str(k): str(v) for k, v in hdrs.items()}
    if hasattr(hdrs, "items"):
        return {str(k): str(v) for k, v in hdrs.items()}
    return {}


def _parse_retry_after(headers: dict[str, str] | None, *, now_epoch: float | None = None) -> float | None:
    if not headers:
        return None
    raw = ""
    for k, v in headers.items():
        if str(k).strip().lower() == "retry-after":
            raw = str(v).strip()
            break
    if not raw:
        return None
    try:
        secs = float(raw)
        if secs >= 0 and secs != float("inf"):
            return secs
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = time.time() if now_epoch is None else float(now_epoch)
            return max(0.0, round(dt.timestamp() - now, 3))
    except Exception:
        pass
    return None


def _default_http_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout_s: float,
    max_response_bytes: int,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl_hdr = resp.headers.get("Content-Length") if resp.headers else None
            if cl_hdr is not None:
                try:
                    if int(cl_hdr) > max_response_bytes:
                        raise VertexTransportError(
                            "response_too_large",
                            f"Vertex Content-Length {cl_hdr} exceeds cap {max_response_bytes}",
                        )
                except ValueError:
                    pass
            return int(resp.status), _read_bounded_stream(resp, max_response_bytes), _headers_to_dict(resp.headers)
    except VertexTransportError:
        raise
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = _read_bounded_stream(e, min(max_response_bytes, 65536))
        except VertexTransportError:
            err_body = b"<error body exceeded cap>"
        except Exception:
            pass
        return int(e.code), err_body, _headers_to_dict(getattr(e, "headers", None))
    except (TimeoutError, socket.timeout) as e:
        raise VertexTransportError(
            "timeout",
            f"Vertex HTTP request timed out after {timeout_s}s: {e}",
        ) from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise VertexTransportError(
                "timeout",
                f"Vertex HTTP request timed out after {timeout_s}s: {reason}",
            ) from e
        raise VertexTransportError(
            "network_error",
            f"Vertex HTTP request failed: {reason}",
        ) from e
    except (http.client.HTTPException, OSError) as e:
        raise VertexTransportError(
            "network_error",
            f"Vertex HTTP connection failed: {type(e).__name__}: {e}",
        ) from e


def _validate_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise VertexTransportError("invalid_config", "base_url must not be empty")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise VertexTransportError(
            "invalid_config",
            f"base_url must be a valid http(s) URL, got {base_url!r}",
        )
    return cleaned


def _validate_client_id(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or not _SAFE_SEGMENT_RX.match(cid):
        raise VertexTransportError(
            "invalid_config",
            f"invalid client_id: {client_id!r}",
        )
    return cid


def _validate_location(location: str) -> str:
    loc = (location or "").strip()
    if loc not in ALLOWED_LOCATIONS:
        raise VertexTransportError(
            "unsupported_location",
            f"location {loc!r} is not supported; expected one of {ALLOWED_LOCATIONS}",
            location=loc,
        )
    return loc


def _validate_model(model: str, *, strict_model_check: bool = True) -> str:
    m = (model or "").strip()
    if not m or not _SAFE_SEGMENT_RX.match(m):
        raise VertexTransportError(
            "unsupported_model",
            f"invalid Vertex model name: {model!r}",
            model=m,
        )
    if m in FORBIDDEN_MODELS:
        raise VertexTransportError(
            "forbidden_model",
            f"model {m!r} is forbidden on {PINNED_GCP_PROJECT} (returns HTTP 404 per D-13)",
            model=m,
        )
    if strict_model_check and m not in SUPPORTED_MODELS:
        raise VertexTransportError(
            "unsupported_model",
            f"model {m!r} is not in supported models {SUPPORTED_MODELS}",
            model=m,
        )
    return m


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_ed25519_signing_string(
    method: str,
    url_path: str,
    ts: str,
    nonce: str,
    raw_body: bytes,
) -> bytes:
    """Build exact Wave 1A/1B canonical UTF-8 payload: METHOD\\nPATH\\nTS\\nNONCE\\nSHA256_HEX."""
    body_hash = hashlib.sha256(raw_body).hexdigest().lower()
    return f"{method.upper()}\n{url_path}\n{ts}\n{nonce}\n{body_hash}".encode("utf-8")


class Ed25519KeySigner:
    """Stat-cached Assume-Breach Ed25519 request signer shared by Wave 1A and Wave 1B."""

    def __init__(self, key_file: str, *, mode: str = "cmsgw_relay"):
        self.key_file = (key_file or "").strip() or DEFAULT_ED25519_KEY_FILE
        self.mode = mode
        self._lock = threading.Lock()
        self._cached_key: Any = None
        self._cached_stat: tuple[int, int] | None = None
        self._cached_openssl_stat: tuple[int, int] | None = None

    def _validate_key_file_locked(self) -> tuple[int, int]:
        try:
            check_secret_file(self.key_file, required=True)
        except SecretPermissionError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError("key_permission", str(e), mode=self.mode) from e
        except ConfigError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError("key_missing", str(e), mode=self.mode) from e

        try:
            st = os.stat(self.key_file)
        except OSError as e:
            self._cached_key = None
            self._cached_stat = None
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to stat Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e
        return (int(st.st_mtime_ns), int(st.st_size))

    def _load_cryptography_key_locked(self, sig_stat: tuple[int, int]) -> Any | None:
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            return None

        if self._cached_key is not None and self._cached_stat == sig_stat:
            return self._cached_key

        try:
            with open(self.key_file, "rb") as f:
                pem_bytes = f.read()
        except OSError as e:
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to read Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e

        if not pem_bytes.strip():
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"Ed25519 key file is empty: {self.key_file}",
                mode=self.mode,
            )

        try:
            key_obj = serialization.load_pem_private_key(pem_bytes, password=None)
        except Exception as e:
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"failed to parse Ed25519 PEM private key {self.key_file}: {type(e).__name__}",
                mode=self.mode,
            ) from e

        if not isinstance(key_obj, Ed25519PrivateKey):
            self._cached_key = None
            self._cached_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"private key {self.key_file} is {type(key_obj).__name__}, expected Ed25519PrivateKey",
                mode=self.mode,
            )

        self._cached_key = key_obj
        self._cached_stat = sig_stat
        return key_obj

    def _validate_openssl_key_locked(self, sig_stat: tuple[int, int]) -> None:
        if self._cached_openssl_stat == sig_stat:
            return
        try:
            with open(self.key_file, "rb") as f:
                pem_bytes = f.read()
        except OSError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_read_error",
                f"failed to read Ed25519 key file {self.key_file}: {e}",
                mode=self.mode,
            ) from e
        if not pem_bytes.strip():
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"Ed25519 key file is empty: {self.key_file}",
                mode=self.mode,
            )

        try:
            proc = subprocess.run(
                ["openssl", "pkey", "-in", self.key_file, "-noout", "-text"],
                capture_output=True,
                check=False,
            )
        except FileNotFoundError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "auth_dependency_missing",
                "neither cryptography package nor openssl binary is available for Ed25519 signing",
                mode=self.mode,
            ) from e
        except OSError as e:
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "auth_sign_error",
                f"openssl key validation failed: {e}",
                mode=self.mode,
            ) from e

        if proc.returncode != 0 or b"ED25519" not in proc.stdout.upper():
            self._cached_openssl_stat = None
            raise VertexTransportError(
                "key_invalid",
                f"private key {self.key_file} is not a valid Ed25519 PEM key",
                mode=self.mode,
            )
        self._cached_openssl_stat = sig_stat

    def _sign_with_openssl_locked(self, signing_bytes: bytes) -> bytes:
        if not hasattr(os, "memfd_create"):
            raise VertexTransportError(
                "auth_dependency_missing",
                "os.memfd_create is required for zero-tempfile openssl Ed25519 signing",
                mode=self.mode,
            )
        try:
            fd = os.memfd_create("baoserver-ed25519")
        except OSError as e:
            raise VertexTransportError(
                "auth_sign_error",
                f"failed to create memfd for openssl Ed25519 signing: {e}",
                mode=self.mode,
            ) from e
        try:
            view = memoryview(signing_bytes)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                proc = subprocess.run(
                    [
                        "openssl",
                        "pkeyutl",
                        "-sign",
                        "-rawin",
                        "-inkey",
                        self.key_file,
                        "-in",
                        f"/proc/self/fd/{fd}",
                    ],
                    pass_fds=(fd,),
                    capture_output=True,
                    check=False,
                )
            except FileNotFoundError as e:
                raise VertexTransportError(
                    "auth_dependency_missing",
                    "openssl binary not found for Ed25519 signing",
                    mode=self.mode,
                ) from e
            except OSError as e:
                raise VertexTransportError(
                    "auth_sign_error",
                    f"openssl pkeyutl execution failed: {e}",
                    mode=self.mode,
                ) from e
        finally:
            os.close(fd)

        if proc.returncode != 0 or len(proc.stdout) != 64:
            err = proc.stderr.decode("utf-8", "replace").strip()[:160]
            raise VertexTransportError(
                "auth_sign_error",
                f"openssl Ed25519 signing failed (rc={proc.returncode}, sig_len={len(proc.stdout)}): {err}",
                mode=self.mode,
            )
        return proc.stdout

    def validate_ready(self) -> None:
        with self._lock:
            sig_stat = self._validate_key_file_locked()
            key_obj = self._load_cryptography_key_locked(sig_stat)
            if key_obj is None:
                self._validate_openssl_key_locked(sig_stat)

    def sign_bytes(self, signing_bytes: bytes) -> bytes:
        with self._lock:
            sig_stat = self._validate_key_file_locked()
            key_obj = self._load_cryptography_key_locked(sig_stat)
            if key_obj is not None:
                try:
                    sig = key_obj.sign(signing_bytes)
                except Exception as e:
                    raise VertexTransportError(
                        "auth_sign_error",
                        f"cryptography Ed25519 signing failed: {type(e).__name__}",
                        mode=self.mode,
                    ) from e
                if len(sig) != 64:
                    raise VertexTransportError(
                        "auth_sign_error",
                        f"unexpected Ed25519 signature length: {len(sig)}",
                        mode=self.mode,
                    )
                return sig

            self._validate_openssl_key_locked(sig_stat)
            return self._sign_with_openssl_locked(signing_bytes)


def sign_ext_ed25519_headers(
    *,
    client_id: str,
    method: str,
    url: str,
    raw_body: bytes = b"",
    key_file: str = DEFAULT_ED25519_KEY_FILE,
    ts: str | int | None = None,
    nonce: str | None = None,
    signer: Ed25519KeySigner | None = None,
) -> dict[str, str]:
    """Return Wave 1A/1B Assume-Breach Ed25519 headers for a single HTTP request."""
    cid = _validate_client_id(client_id)
    ts_str = str(int(time.time())) if ts is None else str(ts).strip()
    nonce_str = (secrets.token_urlsafe(18) if nonce is None else str(nonce)).strip()
    if not nonce_str or any(ch in nonce_str for ch in ("\r", "\n")):
        raise VertexTransportError("auth_sign_error", "generated nonce is invalid")
    url_path = urllib.parse.urlsplit(url).path or "/"
    canonical = build_ed25519_signing_string(method, url_path, ts_str, nonce_str, raw_body)
    eff_signer = signer if signer is not None else Ed25519KeySigner(key_file)
    sig_bytes = eff_signer.sign_bytes(canonical)
    return {
        "X-Ext-Client": cid,
        "X-Ext-Ts": ts_str,
        "X-Ext-Nonce": nonce_str,
        "X-Ext-Sig": _b64url(sig_bytes),
    }


class VertexGenerateContentClient:
    """Pluggable Vertex `generateContent` HTTP transport.

    Default `mode="cmsgw_relay"` talks to CMSAI's `cmsgw` Mode A Vertex Relay
    using Assume-Breach Ed25519 request signing (`auth_mode="ed25519"`) with
    private key stored at `ed25519_key_file` (`/etc/baoserver/cmsgw-ed25519.key`).
    """

    pinned_project: str = PINNED_GCP_PROJECT

    def __init__(
        self,
        *,
        mode: str = "cmsgw_relay",
        base_url: str = "",
        endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE,
        client_id: str = DEFAULT_CLIENT_ID,
        auth_mode: str = DEFAULT_AUTH_MODE,
        ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE,
        token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        project: str = PINNED_GCP_PROJECT,
        location: str = "global",
        model: str = "gemini-3-flash-preview",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        headers: dict[str, str] | None = None,
        strict_model_check: bool = True,
        http_post: HttpPostFn | None = None,
        clock: Callable[[], float] | None = None,
        nonce_fn: Callable[[], str] | None = None,
    ):
        norm_mode = (mode or "").strip()
        if norm_mode != "cmsgw_relay":
            raise VertexTransportError(
                "unsupported_mode",
                f"unsupported Vertex transport mode {mode!r}; expected 'cmsgw_relay'",
                mode=norm_mode,
            )
        eff_project = (project or "").strip()
        if eff_project != PINNED_GCP_PROJECT:
            raise VertexTransportError(
                "project_not_pinned",
                f"GCP project must remain pinned to {PINNED_GCP_PROJECT!r} per D-13 (got {eff_project!r})",
                mode=norm_mode,
                project=eff_project,
            )
        norm_auth = (auth_mode or "").strip().lower()
        if norm_auth not in ALLOWED_AUTH_MODES:
            raise VertexTransportError(
                "invalid_config",
                f"unsupported auth_mode {auth_mode!r}; expected one of {ALLOWED_AUTH_MODES}",
                mode=norm_mode,
            )

        self.mode = norm_mode
        self.base_url = _validate_base_url(base_url)
        tpl = (endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()
        if not tpl:
            raise VertexTransportError("invalid_config", "endpoint_template must not be empty", mode=norm_mode)
        self.endpoint_template = tpl
        self.client_id = _validate_client_id(client_id)
        self.auth_mode = norm_auth
        self.ed25519_key_file = (ed25519_key_file or "").strip() or DEFAULT_ED25519_KEY_FILE
        self.token_file = (token_file or "").strip() or DEFAULT_CMSGW_TOKEN_FILE
        self.project = PINNED_GCP_PROJECT
        self.strict_model_check = bool(strict_model_check)
        self.location = _validate_location(location)
        self.model = _validate_model(model, strict_model_check=self.strict_model_check)

        if float(timeout_s) <= 0:
            raise VertexTransportError("invalid_config", f"timeout_s must be > 0, got {timeout_s}", mode=norm_mode)
        self.timeout_s = float(timeout_s)

        cap = int(max_response_bytes)
        if cap < MIN_MAX_RESPONSE_BYTES:
            raise VertexTransportError(
                "invalid_config",
                f"max_response_bytes must be >= {MIN_MAX_RESPONSE_BYTES} (16 MiB), got {cap}",
                mode=norm_mode,
            )
        self.max_response_bytes = cap

        self.default_headers: dict[str, str] = {}
        if headers:
            for k, v in headers.items():
                key = str(k).strip()
                if key and key.lower() not in _RESERVED_HEADER_NAMES:
                    self.default_headers[key] = str(v)

        self._http_post = http_post or _default_http_post
        self._clock = clock or time.time
        self._nonce_fn = nonce_fn or (lambda: secrets.token_urlsafe(18))

        self._auth_lock = threading.Lock()
        self._cached_token: str | None = None
        self._cached_token_stat: tuple[int, int] | None = None
        self._ed25519_signer = Ed25519KeySigner(self.ed25519_key_file, mode=self.mode)

    def endpoint_url(
        self,
        *,
        location: str | None = None,
        model: str | None = None,
    ) -> str:
        eff_loc = _validate_location(location if location is not None else self.location)
        eff_model = _validate_model(
            model if model is not None else self.model,
            strict_model_check=self.strict_model_check,
        )
        try:
            url = self.endpoint_template.format(
                base_url=self.base_url,
                client_id=self.client_id,
                project=self.pinned_project,
                location=eff_loc,
                model=eff_model,
            )
        except KeyError as e:
            raise VertexTransportError(
                "invalid_config",
                f"endpoint_template has unknown placeholder {e}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            ) from e
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise VertexTransportError(
                "invalid_config",
                f"resolved endpoint URL is invalid: {url!r}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )
        return url

    def _load_bearer_token(self) -> str:
        with self._auth_lock:
            try:
                check_secret_file(self.token_file, required=True)
            except SecretPermissionError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise VertexTransportError(
                    "token_permission",
                    str(e),
                    mode=self.mode,
                ) from e
            except ConfigError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise VertexTransportError(
                    "token_missing",
                    str(e),
                    mode=self.mode,
                ) from e

            try:
                st = os.stat(self.token_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_token_stat == sig:
                    return self._cached_token
                with open(self.token_file, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as e:
                self._cached_token = None
                self._cached_token_stat = None
                raise VertexTransportError(
                    "token_read_error",
                    f"failed to read token file {self.token_file}: {e}",
                    mode=self.mode,
                ) from e

            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = None
                self._cached_token_stat = None
                raise VertexTransportError(
                    "token_invalid",
                    f"token file is empty or multi-line: {self.token_file}",
                    mode=self.mode,
                )

            self._cached_token = token
            self._cached_token_stat = sig
            return token

    def _sign_ed25519(self, signing_bytes: bytes) -> bytes:
        return self._ed25519_signer.sign_bytes(signing_bytes)

    def probe(self) -> tuple[bool, str | None]:
        """Verify local transport configuration and auth key/token readiness without network I/O."""
        try:
            self.endpoint_url()
            if self.auth_mode == "ed25519":
                self._ed25519_signer.validate_ready()
            else:
                self._load_bearer_token()
            return True, None
        except Exception as e:
            return False, str(e)

    def generate_content(
        self,
        payload: dict[str, Any],
        *,
        location: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a `generateContent` JSON payload wrapped in the Wave 1A envelope."""
        if not isinstance(payload, dict):
            raise VertexTransportError(
                "invalid_payload",
                f"generateContent payload must be a dict, got {type(payload).__name__}",
                mode=self.mode,
            )

        eff_loc = _validate_location(location if location is not None else self.location)
        eff_model = _validate_model(
            model if model is not None else self.model,
            strict_model_check=self.strict_model_check,
        )
        eff_timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        if eff_timeout <= 0:
            raise VertexTransportError(
                "invalid_config",
                f"timeout_s must be > 0, got {eff_timeout}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )

        url = self.endpoint_url(location=eff_loc, model=eff_model)
        url_path = urllib.parse.urlsplit(url).path or "/"

        envelope = {
            "model": eff_model,
            "location": eff_loc,
            "body": payload,
        }
        try:
            body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise VertexTransportError(
                "invalid_payload",
                f"failed to serialize generateContent envelope as JSON: {e}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            ) from e

        req_headers: dict[str, str] = {}
        for k, v in self.default_headers.items():
            if k.lower() not in _RESERVED_HEADER_NAMES:
                req_headers[k] = v
        if headers:
            for k, v in headers.items():
                key = str(k).strip()
                if key and key.lower() not in _RESERVED_HEADER_NAMES:
                    req_headers[key] = str(v)

        req_headers["Content-Type"] = "application/json; charset=utf-8"
        req_headers.setdefault("Accept", "application/json")

        bearer_token: str | None = None
        if self.auth_mode == "ed25519":
            ts = str(int(self._clock()))
            nonce = str(self._nonce_fn()).strip()
            if not nonce or any(ch in nonce for ch in ("\r", "\n")):
                raise VertexTransportError(
                    "auth_sign_error",
                    "generated nonce is invalid",
                    mode=self.mode,
                    location=eff_loc,
                    model=eff_model,
                )
            canonical = build_ed25519_signing_string("POST", url_path, ts, nonce, body)
            sig_bytes = self._sign_ed25519(canonical)
            req_headers["X-Ext-Client"] = self.client_id
            req_headers["X-Ext-Ts"] = ts
            req_headers["X-Ext-Nonce"] = nonce
            req_headers["X-Ext-Sig"] = _b64url(sig_bytes)
        else:
            bearer_token = self._load_bearer_token()
            req_headers["Authorization"] = f"Bearer {bearer_token}"

        try:
            post_res = self._http_post(url, body, req_headers, eff_timeout, self.max_response_bytes)
        except VertexTransportError as e:
            if not e.mode:
                e.mode = self.mode
            if not e.location:
                e.location = eff_loc
            if not e.model:
                e.model = eff_model
            raise

        if isinstance(post_res, tuple) and len(post_res) == 3:
            status, raw, resp_headers = post_res
        elif isinstance(post_res, tuple) and len(post_res) == 2:
            status, raw = post_res
            resp_headers = {}
        else:
            raise VertexTransportError(
                "bad_payload",
                f"unexpected http_post return type: {type(post_res).__name__}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )

        if len(raw) > self.max_response_bytes:
            raise VertexTransportError(
                "response_too_large",
                f"Vertex response exceeded max_response_bytes ({self.max_response_bytes} bytes)",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )

        if status != 200:
            detail = raw.decode("utf-8", "replace")[:240]
            if bearer_token and bearer_token in detail:
                detail = detail.replace(bearer_token, "<REDACTED>")
            retry_after = _parse_retry_after(_headers_to_dict(resp_headers), now_epoch=self._clock()) if status == 429 else None
            raise VertexTransportError(
                f"http_{status}",
                f"Vertex generateContent failed HTTP {status}: {detail}",
                http_status=status,
                retry_after=retry_after,
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )

        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise VertexTransportError(
                "bad_payload",
                f"Vertex generateContent response is not valid JSON: {e}",
                http_status=status,
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            ) from e

        if not isinstance(decoded, dict):
            raise VertexTransportError(
                "bad_payload",
                f"Vertex generateContent response must be a JSON object, got {type(decoded).__name__}",
                http_status=status,
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            )
        return decoded

    def __repr__(self) -> str:
        return (
            f"VertexGenerateContentClient(mode={self.mode!r}, auth_mode={self.auth_mode!r}, "
            f"client_id={self.client_id!r}, project={self.pinned_project!r}, "
            f"location={self.location!r}, model={self.model!r}, timeout_s={self.timeout_s!r})"
        )


__all__ = [
    "ALLOWED_AUTH_MODES",
    "ALLOWED_LOCATIONS",
    "DEFAULT_AUTH_MODE",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_CMSGW_TOKEN_FILE",
    "DEFAULT_ED25519_KEY_FILE",
    "DEFAULT_ENDPOINT_TEMPLATE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_TIMEOUT_S",
    "Ed25519KeySigner",
    "FORBIDDEN_MODELS",
    "MIN_MAX_RESPONSE_BYTES",
    "PINNED_GCP_PROJECT",
    "SUPPORTED_MODELS",
    "VertexGenerateContentClient",
    "VertexTransportError",
    "build_ed25519_signing_string",
    "sign_ext_ed25519_headers",
]
