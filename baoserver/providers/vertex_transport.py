"""Pluggable Vertex AI generateContent HTTP transport (D-7, D-13, cmsgw Wave 1A).

Primary mode (`cmsgw_relay`) sends Vertex `generateContent` JSON payloads to CMSAI's
Mode A Vertex Relay with a scoped Bearer token read from `/etc/baoserver/cmsgw.token`
(permission-checked via `check_secret_file`, never logged).

Standing ruling D-13:
- Primary GCP project is pinned to `project-79748e66-c07c-48d1-b0b` (`raw.example.com`).
- Never auto-switch or rotate to another GCP project or account on any error.
- Never configure `gemini-2.5-flash` / `gemini-2.5-pro` (non-TTS), which return HTTP 404
  on the pinned project.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

PINNED_GCP_PROJECT = "project-79748e66-c07c-48d1-b0b"
DEFAULT_CMSGW_TOKEN_FILE = "/etc/baoserver/cmsgw.token"
DEFAULT_ENDPOINT_TEMPLATE = "{base_url}/v1/vertex/locations/{location}/models/{model}:generateContent"
DEFAULT_TIMEOUT_S = 30.0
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

HttpPostFn = Callable[[str, bytes, dict[str, str], float, int], tuple[int, bytes]]


class VertexTransportError(RuntimeError):
    """Typed error raised on Vertex transport, config, auth, or API failures (D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        mode: str = "",
        project: str = PINNED_GCP_PROJECT,
        location: str = "",
        model: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.mode = mode
        self.project = project
        self.location = location
        self.model = model

    def __str__(self) -> str:
        parts = [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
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


def _default_http_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    timeout_s: float,
    max_response_bytes: int,
) -> tuple[int, bytes]:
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
            return int(resp.status), _read_bounded_stream(resp, max_response_bytes)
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
        return int(e.code), err_body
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


class VertexGenerateContentClient:
    """Pluggable Vertex `generateContent` HTTP transport.

    Default `mode="cmsgw_relay"` talks to CMSAI's Mode A Vertex Relay using a
    Bearer token stored at `token_file` (`/etc/baoserver/cmsgw.token`).
    """

    pinned_project: str = PINNED_GCP_PROJECT

    def __init__(
        self,
        *,
        mode: str = "cmsgw_relay",
        base_url: str = "",
        endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE,
        token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        project: str = PINNED_GCP_PROJECT,
        location: str = "global",
        model: str = "gemini-3-flash-preview",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        headers: dict[str, str] | None = None,
        strict_model_check: bool = True,
        http_post: HttpPostFn | None = None,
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

        self.mode = norm_mode
        self.base_url = _validate_base_url(base_url)
        tpl = (endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()
        if not tpl:
            raise VertexTransportError("invalid_config", "endpoint_template must not be empty", mode=norm_mode)
        self.endpoint_template = tpl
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
                if key:
                    self.default_headers[key] = str(v)

        self._http_post = http_post or _default_http_post
        self._token_lock = threading.Lock()
        self._cached_token: str | None = None
        self._cached_stat: tuple[int, int] | None = None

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
        with self._token_lock:
            try:
                check_secret_file(self.token_file, required=True)
            except SecretPermissionError as e:
                self._cached_token = None
                self._cached_stat = None
                raise VertexTransportError(
                    "token_permission",
                    str(e),
                    mode=self.mode,
                ) from e
            except ConfigError as e:
                self._cached_token = None
                self._cached_stat = None
                raise VertexTransportError(
                    "token_missing",
                    str(e),
                    mode=self.mode,
                ) from e

            try:
                st = os.stat(self.token_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_stat == sig:
                    return self._cached_token
                with open(self.token_file, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as e:
                self._cached_token = None
                self._cached_stat = None
                raise VertexTransportError(
                    "token_read_error",
                    f"failed to read token file {self.token_file}: {e}",
                    mode=self.mode,
                ) from e

            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = None
                self._cached_stat = None
                raise VertexTransportError(
                    "token_invalid",
                    f"token file is empty or multi-line: {self.token_file}",
                    mode=self.mode,
                )

            self._cached_token = token
            self._cached_stat = sig
            return token

    def generate_content(
        self,
        payload: dict[str, Any],
        *,
        location: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a `generateContent` JSON payload and return the decoded JSON response."""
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
        token = self._load_bearer_token()

        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise VertexTransportError(
                "invalid_payload",
                f"failed to serialize generateContent payload as JSON: {e}",
                mode=self.mode,
                location=eff_loc,
                model=eff_model,
            ) from e

        req_headers: dict[str, str] = {}
        for k, v in self.default_headers.items():
            if k.lower() not in ("authorization", "content-type"):
                req_headers[k] = v
        if headers:
            for k, v in headers.items():
                key = str(k).strip()
                if key and key.lower() not in ("authorization", "content-type"):
                    req_headers[key] = str(v)
        req_headers["Authorization"] = f"Bearer {token}"
        req_headers["Content-Type"] = "application/json; charset=utf-8"
        req_headers.setdefault("Accept", "application/json")

        try:
            status, raw = self._http_post(url, body, req_headers, eff_timeout, self.max_response_bytes)
        except VertexTransportError as e:
            if not e.mode:
                e.mode = self.mode
            if not e.location:
                e.location = eff_loc
            if not e.model:
                e.model = eff_model
            raise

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
            # Never echo bearer token if somehow reflected
            if token and token in detail:
                detail = detail.replace(token, "<REDACTED>")
            raise VertexTransportError(
                f"http_{status}",
                f"Vertex generateContent failed HTTP {status}: {detail}",
                http_status=status,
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
            f"VertexGenerateContentClient(mode={self.mode!r}, project={self.pinned_project!r}, "
            f"location={self.location!r}, model={self.model!r}, timeout_s={self.timeout_s!r})"
        )


__all__ = [
    "ALLOWED_LOCATIONS",
    "DEFAULT_CMSGW_TOKEN_FILE",
    "DEFAULT_ENDPOINT_TEMPLATE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_TIMEOUT_S",
    "FORBIDDEN_MODELS",
    "MIN_MAX_RESPONSE_BYTES",
    "PINNED_GCP_PROJECT",
    "SUPPORTED_MODELS",
    "VertexGenerateContentClient",
    "VertexTransportError",
]
