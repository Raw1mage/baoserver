"""Bounded HTTP client, URL validation, and 202-poll transport for CMSAI hook (A41)."""
from __future__ import annotations

import http.client
import json
import re
import socket
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.agent.cmsai_auth import CmsaiHookError, redact_text
from baoserver.agent.cmsai_normalize import (
    check_ext_no_reply_dict,
    extract_ext_error,
    extract_known_code_prefix,
    extract_reply_payload,
)
from baoserver.core.turns import TurnContractError, TurnReply, TurnRequest, TurnStore
from baoserver.providers.vertex_transport import _headers_to_dict, _parse_retry_after

DEFAULT_INGRESS_PATH_TEMPLATE = "/api/v2/ext/{client_id}/turns"
DEFAULT_POLL_URL_TEMPLATE = "{base_url}/api/v2/ext/{client_id}/turns/{turn_id}"
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_POLL_INTERVAL_S = 0.25
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_SAFE_CLIENT_RX = re.compile(r"^[A-Za-z0-9._-]+$")

HttpRequestFn = Callable[
    [str, str, bytes | None, dict[str, str], float, int],
    tuple[int, bytes] | tuple[int, bytes, dict[str, str]],
]


def validate_http_url(url: str, label: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise CmsaiHookError("invalid_config", f"{label} must not be empty")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CmsaiHookError("invalid_config", f"{label} must be a valid http(s) URL, got {url!r}")
    return cleaned


def validate_client_id(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or not _SAFE_CLIENT_RX.match(cid):
        raise CmsaiHookError("invalid_config", f"invalid client_id: {client_id!r}")
    return cid


def read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    chunk_size = min(65536, max_bytes + 1)
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise CmsaiHookError(
                "response_too_large",
                f"cmsai_hook response exceeded max_response_bytes ({max_bytes} bytes)",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def default_http_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    timeout_s: float,
    max_bytes: int,
) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl_hdr = resp.headers.get("Content-Length") if resp.headers else None
            if cl_hdr is not None:
                try:
                    if int(cl_hdr) > max_bytes:
                        raise CmsaiHookError(
                            "response_too_large",
                            f"cmsai_hook Content-Length {cl_hdr} exceeds cap {max_bytes}",
                        )
                except ValueError:
                    pass
            return int(resp.status), read_bounded_stream(resp, max_bytes), _headers_to_dict(resp.headers)
    except CmsaiHookError:
        raise
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = read_bounded_stream(e, min(max_bytes, 65536))
        except CmsaiHookError:
            err_body = b"<error body exceeded cap>"
        except Exception:
            pass
        return int(e.code), err_body, _headers_to_dict(getattr(e, "headers", None))
    except (TimeoutError, socket.timeout) as e:
        raise CmsaiHookError("timeout", f"cmsai_hook HTTP timeout after {timeout_s}s: {e}") from e
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise CmsaiHookError("timeout", f"cmsai_hook HTTP timeout after {timeout_s}s: {reason}") from e
        raise CmsaiHookError("network_error", f"cmsai_hook HTTP request failed: {reason}") from e
    except (http.client.HTTPException, OSError) as e:
        raise CmsaiHookError(
            "network_error",
            f"cmsai_hook HTTP connection failed: {type(e).__name__}: {e}",
        ) from e


def invoke_http(
    http_request: HttpRequestFn,
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    *,
    timeout_s: float,
    max_response_bytes: int,
) -> tuple[int, bytes, dict[str, str]]:
    """Strip any Cookie header and invoke the bounded HTTP callable."""
    clean_headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
    res = http_request(method, url, body, clean_headers, timeout_s, max_response_bytes)
    if isinstance(res, tuple) and len(res) == 3:
        status, raw, resp_headers = res
    elif isinstance(res, tuple) and len(res) == 2:
        status, raw = res
        resp_headers = {}
    else:
        raise CmsaiHookError("bad_payload", f"unexpected http_request return type: {type(res).__name__}")
    if len(raw) > max_response_bytes:
        raise CmsaiHookError(
            "response_too_large",
            f"cmsai_hook response exceeded max_response_bytes ({max_response_bytes} bytes)",
        )
    return int(status), raw, _headers_to_dict(resp_headers)


def decode_json_body(raw: bytes, *, status: int, redact: tuple[str, ...]) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        detail = redact_text(raw.decode("utf-8", "replace")[:200], redact)
        raise CmsaiHookError(
            "bad_payload",
            f"cmsai_hook returned invalid JSON: {e}",
            http_status=status,
            detail=detail,
        ) from e


def make_http_error(
    status: int,
    raw: bytes,
    resp_headers: dict[str, str],
    redact: tuple[str, ...],
    *,
    now_epoch: float,
    context: str = "ingress",
) -> CmsaiHookError:
    code, detail = extract_ext_error(status, raw, redact)
    retry_after = _parse_retry_after(resp_headers, now_epoch=now_epoch) if status == 429 else None
    return CmsaiHookError(
        code,
        f"cmsai_hook {context} failed HTTP {status}: {detail}",
        http_status=status,
        retry_after=retry_after,
        detail=detail,
    )


def build_poll_url(
    *,
    base_url: str,
    client_id: str,
    poll_url_template: str,
    turn_id: str,
    poll_url_override: str | None = None,
) -> str:
    if poll_url_override:
        resolved = urllib.parse.urljoin(base_url + "/", poll_url_override.strip())
        return validate_http_url(resolved, "poll_url")
    tpl = poll_url_template or DEFAULT_POLL_URL_TEMPLATE
    try:
        url = tpl.format(
            base_url=base_url,
            client_id=client_id,
            turn_id=urllib.parse.quote(turn_id, safe=""),
        )
    except KeyError as e:
        raise CmsaiHookError("invalid_config", f"poll_url_template has unknown placeholder {e}") from e
    resolved = urllib.parse.urljoin(base_url + "/", url)
    return validate_http_url(resolved, "poll_url")


def parse_poll_response(
    turn_id: str,
    status: int,
    raw: bytes,
    resp_headers: dict[str, str],
    redact: tuple[str, ...],
    *,
    now_epoch: float,
) -> tuple[str, TurnReply | None, str, str | None]:
    if status == 202:
        return "pending", None, "", None
    if status != 200:
        raise make_http_error(status, raw, resp_headers, redact, now_epoch=now_epoch, context="poll")

    decoded = decode_json_body(raw, status=status, redact=redact)
    if not isinstance(decoded, dict):
        raise CmsaiHookError("bad_payload", "poll response must be a JSON object", http_status=status)

    raw_tid = decoded.get("turn_id")
    if raw_tid is not None and str(raw_tid).strip() and str(raw_tid).strip() != turn_id:
        raise CmsaiHookError(
            "turn_id_mismatch",
            f"poll turn_id mismatch: expected {turn_id!r}, got {raw_tid!r}",
            http_status=status,
        )

    state = str(decoded.get("status") or "").strip()
    state_low = state.lower()
    if state_low in ("pending", "accepted", "queued", "in_progress", "processing"):
        return "pending", None, "", None
    if state == "EXT_NO_REPLY" or state_low == "no_reply":
        return "failed", None, "EXT_NO_REPLY", "EXT_NO_REPLY"
    if state_low in ("failed", "error", "timed_out", "timeout"):
        code, detail = extract_ext_error(status, raw, redact)
        if code.startswith("http_"):
            code = "EXT_AGENT_TIMEOUT" if state_low in ("timed_out", "timeout") else "remote_failed"
        return "failed", None, detail or state, code

    check_ext_no_reply_dict(decoded, status=status, redact=redact)
    try:
        _, reply = extract_reply_payload(decoded, expected_turn_id=turn_id)
        return "completed", reply, "", None
    except TurnContractError as e:
        raise CmsaiHookError(
            "bad_payload",
            f"poll reply violated frozen contract: {e}",
            http_status=status,
        ) from e


def raise_from_failed_record(error_text: str | None) -> None:
    msg = error_text or "cmsai_hook turn failed"
    ext_code = extract_known_code_prefix(msg)
    raise CmsaiHookError(ext_code or "remote_failed", msg, detail=msg)


def await_async_turn(
    *,
    request: TurnRequest,
    active_store: TurnStore,
    enable_polling: bool,
    poll_interval_s: float,
    clock: Callable[[], float],
    poll_url: str | None,
    poll_once_fn: Callable[[str, str], tuple[str, TurnReply | None, str, str | None]],
) -> TurnReply:
    """Await completion via TurnStore event, polling GET endpoint when enabled."""
    deadline_s = max(0.0, float(request.context.deadline_ms) / 1000.0)
    if not enable_polling:
        rec = active_store.get(request.turn_id)
        if rec is not None:
            if rec.status == "completed" and rec.reply is not None:
                return rec.reply
            if rec.status == "failed":
                raise_from_failed_record(rec.error)
            rec.completed_event.wait(timeout=deadline_s)
            rec_after = active_store.get(request.turn_id)
            if rec_after is not None:
                if rec_after.status == "completed" and rec_after.reply is not None:
                    return rec_after.reply
                if rec_after.status == "failed":
                    raise_from_failed_record(rec_after.error)
        active_store.mark_timed_out(request.turn_id)
        raise CmsaiHookError(
            "deadline_exceeded",
            f"cmsai_hook turn {request.turn_id} exceeded deadline ({request.context.deadline_ms}ms)",
        )

    assert poll_url is not None
    deadline_at = clock() + deadline_s
    while True:
        rec = active_store.get(request.turn_id)
        if rec is not None and rec.status == "completed" and rec.reply is not None:
            return rec.reply
        if rec is not None and rec.status == "failed":
            raise_from_failed_record(rec.error)

        state, reply, detail, err_code = poll_once_fn(request.turn_id, poll_url)
        if state == "completed" and reply is not None:
            active_store.complete(request.turn_id, reply)
            return reply
        if state == "failed":
            code = err_code or "remote_failed"
            active_store.fail(request.turn_id, f"{code}: {detail}" if detail and detail != code else code)
            raise CmsaiHookError(code, detail or code, detail=detail)

        remaining = deadline_at - clock()
        if remaining <= 0:
            active_store.mark_timed_out(request.turn_id)
            raise CmsaiHookError(
                "deadline_exceeded",
                f"cmsai_hook turn {request.turn_id} exceeded deadline ({request.context.deadline_ms}ms)",
            )

        wait_step = min(poll_interval_s, remaining)
        if rec is not None:
            if rec.completed_event.wait(timeout=wait_step):
                rec_after = active_store.get(request.turn_id)
                if rec_after is not None and rec_after.status == "completed" and rec_after.reply is not None:
                    return rec_after.reply
                if rec_after is not None and rec_after.status == "failed":
                    raise_from_failed_record(rec_after.error)
        else:
            time.sleep(wait_step)


__all__ = [
    "DEFAULT_INGRESS_PATH_TEMPLATE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_POLL_URL_TEMPLATE",
    "DEFAULT_TIMEOUT_S",
    "HttpRequestFn",
    "await_async_turn",
    "build_poll_url",
    "decode_json_body",
    "default_http_request",
    "invoke_http",
    "make_http_error",
    "parse_poll_response",
    "raise_from_failed_record",
    "read_bounded_stream",
    "validate_client_id",
    "validate_http_url",
]
