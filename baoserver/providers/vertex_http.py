"""Bounded HTTP/TLS request & Vertex URL/validation primitives (A32)."""
from __future__ import annotations

import base64
from datetime import timezone
import email.utils
import http.client
import re
import socket
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.providers.vertex_errors import PINNED_GCP_PROJECT, VertexTransportError

ALLOWED_AUTH_MODES: tuple[str, ...] = ("ed25519", "bearer")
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
FORBIDDEN_MODELS: tuple[str, ...] = ("gemini-2.5-flash", "gemini-2.5-pro")

_SAFE_SEGMENT_RX = re.compile(r"^[A-Za-z0-9._-]+$")
_RESERVED_HEADER_NAMES = frozenset({"cookie", "authorization", "content-type", "x-ext-client", "x-ext-ts", "x-ext-nonce", "x-ext-sig"})

HttpPostFn = Callable[
    [str, bytes, dict[str, str], float, int],
    tuple[int, bytes] | tuple[int, bytes, dict[str, str]],
]


def _read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
    """Read HTTP response stream incrementally without exceeding `max_bytes`."""
    chunks, total = [], 0
    chunk_size = min(65536, max_bytes + 1)
    while chunk := stream.read(chunk_size):
        total += len(chunk)
        if total > max_bytes:
            raise VertexTransportError("response_too_large", f"Vertex response exceeded max_response_bytes ({max_bytes} bytes)")
        chunks.append(chunk)
    return b"".join(chunks)


def _headers_to_dict(hdrs: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in hdrs.items()} if (isinstance(hdrs, dict) or hasattr(hdrs, "items")) else {}


def _parse_retry_after(headers: dict[str, str] | None, *, now_epoch: float | None = None) -> float | None:
    raw = next((str(v).strip() for k, v in (headers or {}).items() if str(k).strip().lower() == "retry-after"), "")
    if not raw:
        return None
    try:
        secs = float(raw)
        if secs >= 0 and secs != float("inf"):
            return secs
    except ValueError:
        pass
    try:
        if (dt := email.utils.parsedate_to_datetime(raw)) is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = time.time() if now_epoch is None else float(now_epoch)
            return max(0.0, round(dt.timestamp() - now, 3))
    except Exception:
        pass
    return None


def _default_http_post(url: str, body: bytes, headers: dict[str, str], timeout_s: float, max_response_bytes: int) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl_hdr = resp.headers.get("Content-Length") if resp.headers else None
            if cl_hdr is not None:
                try:
                    if int(cl_hdr) > max_response_bytes:
                        raise VertexTransportError("response_too_large", f"Vertex Content-Length {cl_hdr} exceeds cap {max_response_bytes}")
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
        raise VertexTransportError("timeout", f"Vertex HTTP request timed out after {timeout_s}s: {e}") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise VertexTransportError("timeout", f"Vertex HTTP request timed out after {timeout_s}s: {reason}") from e
        raise VertexTransportError("network_error", f"Vertex HTTP request failed: {reason}") from e
    except (http.client.HTTPException, OSError) as e:
        raise VertexTransportError("network_error", f"Vertex HTTP connection failed: {type(e).__name__}: {e}") from e


def _validate_base_url(base_url: str) -> str:
    cleaned = (base_url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned) if cleaned else None
    if not cleaned or parsed is None or parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise VertexTransportError("invalid_config", f"base_url must be a valid http(s) URL, got {base_url!r}")
    return cleaned


def _validate_client_id(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or not _SAFE_SEGMENT_RX.match(cid):
        raise VertexTransportError("invalid_config", f"invalid client_id: {client_id!r}")
    return cid


def _validate_location(location: str) -> str:
    loc = (location or "").strip()
    if loc not in ALLOWED_LOCATIONS:
        raise VertexTransportError("unsupported_location", f"location {loc!r} is not supported; expected one of {ALLOWED_LOCATIONS}", location=loc)
    return loc


def _validate_model(model: str, *, strict_model_check: bool = True) -> str:
    m = (model or "").strip()
    if not m or not _SAFE_SEGMENT_RX.match(m):
        raise VertexTransportError("unsupported_model", f"invalid Vertex model name: {model!r}", model=m)
    if m in FORBIDDEN_MODELS:
        raise VertexTransportError("forbidden_model", f"model {m!r} is forbidden on {PINNED_GCP_PROJECT} (returns HTTP 404 per D-13)", model=m)
    if strict_model_check and m not in SUPPORTED_MODELS:
        raise VertexTransportError("unsupported_model", f"model {m!r} is not in supported models {SUPPORTED_MODELS}", model=m)
    return m


def is_gemini3_model(model: str) -> bool:
    """Return True when `model` targets Gemini 3 (requires Vertex `location='global'`)."""
    clean = (model or "").strip().lower()
    return (clean.rsplit("/", 1)[-1] if "/" in clean else clean).startswith("gemini-3")


def resolve_vertex_location(model: str, configured_location: str = "", *, default_location: str = "us-central1") -> str:
    """Resolve effective Vertex location (`global` for Gemini 3, configured region otherwise)."""
    return "global" if is_gemini3_model(model) else ((configured_location or "").strip() or (default_location or "us-central1").strip())


def build_vertex_generate_content_url(
    project: str, model: str, configured_location: str = "", *, default_location: str = "us-central1",
) -> tuple[str, str]:
    """Build direct Vertex AI `:generateContent` URL and return `(url, resolved_location)`."""
    eff_model = (model or "").strip()
    loc = resolve_vertex_location(eff_model, configured_location, default_location=default_location)
    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    url = (
        f"https://{host}/v1beta1/projects/{urllib.parse.quote((project or '').strip(), safe='')}"
        f"/locations/{urllib.parse.quote(loc, safe='')}/publishers/google/models/"
        f"{urllib.parse.quote(eff_model, safe='')}:generateContent"
    )
    return url, loc


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
