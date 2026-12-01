"""cmsai_hook agent adapter: thin HTTP transport for cmsgw Mode B / plugin hook (P5.2, D-3/D-7/D-12).

Operates on the frozen TurnRequest -> TurnReply contract:
- Inbound POST to `ingress_url` (with optional `?wait=<ms>` for sync mode) authenticated
  via Bearer token loaded from `token_file` (`/etc/baoserver/cmsgw.token`).
- Supports sync HTTP 200 replies, async HTTP 202 + `/agent/reply` callback correlation
  via `TurnStore`, and optional polling via `poll_url_template`.
- Strict no-fallback discipline (D-7): all config, permission, auth, HTTP, timeout, and
  contract errors raise `CmsaiHookError`. Secrets are permission-checked via
  `check_secret_file` and never logged or echoed in error messages.
"""
from __future__ import annotations

from dataclasses import dataclass
import hmac
import http.client
import json
import os
import socket
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from baoserver.agent.base import AgentError, BaseAgent
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.core.turns import TurnContractError, TurnReply, TurnRequest, TurnStore

DEFAULT_CMSGW_TOKEN_FILE = "/etc/baoserver/cmsgw.token"
DEFAULT_TIMEOUT_S = 10.0
DEFAULT_POLL_INTERVAL_S = 0.25
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

HttpRequestFn = Callable[[str, str, bytes | None, dict[str, str], float, int], tuple[int, bytes]]


class CmsaiHookError(AgentError):
    """Typed error raised on cmsai_hook transport, auth, config, or contract failures."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        detail: str = "",
        adapter: str = "cmsai_hook",
    ):
        super().__init__(code, message, adapter=adapter)
        self.http_status = http_status
        self.detail = detail

    def __str__(self) -> str:
        parts = [self.adapter, self.code] if self.adapter else [self.code]
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        return f"[{':'.join(parts)}] {self.message}"


@dataclass(frozen=True)
class CallbackResult:
    """Structured result returned by `CmsaiHookAgent.handle_callback` for POST /agent/reply."""

    status: int
    body: dict[str, Any]
    turn_id: str = ""
    duplicate: bool = False
    late_reply: bool = False


def _redact_text(text: str, secrets: tuple[str, ...]) -> str:
    out = text
    for sec in secrets:
        if sec and sec in out:
            out = out.replace(sec, "<REDACTED>")
    return out


def _validate_http_url(url: str, label: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise CmsaiHookError("invalid_config", f"{label} must not be empty")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise CmsaiHookError("invalid_config", f"{label} must be a valid http(s) URL, got {url!r}")
    return cleaned


def _read_bounded_stream(stream: Any, max_bytes: int) -> bytes:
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


def _default_http_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    timeout_s: float,
    max_response_bytes: int,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl_hdr = resp.headers.get("Content-Length") if resp.headers else None
            if cl_hdr is not None:
                try:
                    if int(cl_hdr) > max_response_bytes:
                        raise CmsaiHookError(
                            "response_too_large",
                            f"cmsai_hook Content-Length {cl_hdr} exceeds cap {max_response_bytes}",
                        )
                except ValueError:
                    pass
            return int(resp.status), _read_bounded_stream(resp, max_response_bytes)
    except CmsaiHookError:
        raise
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = _read_bounded_stream(e, min(max_response_bytes, 65536))
        except CmsaiHookError:
            err_body = b"<error body exceeded cap>"
        except Exception:
            pass
        return int(e.code), err_body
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


def _extract_reply_payload(
    obj: Any,
    *,
    expected_turn_id: str | None = None,
) -> tuple[str | None, TurnReply]:
    if not isinstance(obj, dict):
        raise TurnContractError("response payload must be a JSON object")

    raw_tid = obj.get("turn_id")
    tid: str | None = None
    if raw_tid is not None:
        if not isinstance(raw_tid, str) or not raw_tid.strip():
            raise TurnContractError("turn_id must be a non-empty string")
        tid = raw_tid.strip()
        if expected_turn_id is not None and tid != expected_turn_id:
            raise TurnContractError(f"turn_id mismatch: expected {expected_turn_id!r}, got {tid!r}")

    if "payload" in obj and isinstance(obj["payload"], dict):
        reply_dict = obj["payload"]
    elif "reply" in obj and isinstance(obj["reply"], dict):
        reply_dict = obj["reply"]
    elif all(k in obj for k in ("speak_text", "commands", "session")):
        reply_dict = obj
    else:
        raise TurnContractError("missing TurnReply object ('payload', 'reply', or direct TurnReply fields)")

    return tid, TurnReply.from_dict(reply_dict)


class _SecretTokenReader:
    """Thread-safe stat-cached secret token file reader guarded by `check_secret_file`."""

    def __init__(self, path: str, label: str):
        self.path = path
        self.label = label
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
                raise CmsaiHookError("token_permission", str(e)) from e
            except ConfigError as e:
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError("token_missing", str(e)) from e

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
                    "token_read_error",
                    f"failed to read {self.label} file {self.path}: {e}",
                ) from e

            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = None
                self._cached_stat = None
                raise CmsaiHookError(
                    "token_invalid",
                    f"{self.label} file is empty or multi-line: {self.path}",
                )

            self._cached_token = token
            self._cached_stat = sig
            return token


class CmsaiHookAgent(BaseAgent):
    """Thin configurable HTTP adapter for CMSAI generic plugin-hook / cmsgw Mode B."""

    name = "cmsai_hook"

    def __init__(
        self,
        *,
        ingress_url: str,
        token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        callback_token_file: str | None = None,
        reply_to: str = "",
        sync_wait_ms: int | None = None,
        poll_url_template: str = "",
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        headers: dict[str, str] | None = None,
        store: TurnStore | None = None,
        http_request: HttpRequestFn | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.ingress_url = _validate_http_url(ingress_url, "ingress_url")
        self.token_file = (token_file or "").strip() or DEFAULT_CMSGW_TOKEN_FILE
        self.callback_token_file = (callback_token_file or "").strip() or None
        self.reply_to = (reply_to or "").strip()
        if self.reply_to:
            self.reply_to = _validate_http_url(self.reply_to, "reply_to")

        if sync_wait_ms is not None:
            if isinstance(sync_wait_ms, bool) or not isinstance(sync_wait_ms, int) or sync_wait_ms < 0:
                raise CmsaiHookError(
                    "invalid_config",
                    f"sync_wait_ms must be a non-negative integer, got {sync_wait_ms!r}",
                )
        self.sync_wait_ms = sync_wait_ms

        self.poll_url_template = (poll_url_template or "").strip()
        if float(poll_interval_s) <= 0:
            raise CmsaiHookError(
                "invalid_config",
                f"poll_interval_s must be > 0, got {poll_interval_s!r}",
            )
        self.poll_interval_s = float(poll_interval_s)

        if float(timeout_s) <= 0:
            raise CmsaiHookError("invalid_config", f"timeout_s must be > 0, got {timeout_s!r}")
        self.timeout_s = float(timeout_s)

        if int(max_response_bytes) < 1024:
            raise CmsaiHookError(
                "invalid_config",
                f"max_response_bytes must be >= 1024, got {max_response_bytes!r}",
            )
        self.max_response_bytes = int(max_response_bytes)

        self.default_headers: dict[str, str] = {}
        if headers:
            for k, v in headers.items():
                key = str(k).strip()
                if key:
                    self.default_headers[key] = str(v)

        self.store = store if store is not None else TurnStore()
        self._http_request = http_request or _default_http_request
        self._clock = clock or time.monotonic

        self._ingress_token_reader = _SecretTokenReader(self.token_file, "token")
        if self.callback_token_file:
            self._callback_token_reader = _SecretTokenReader(self.callback_token_file, "callback_token")
        else:
            self._callback_token_reader = self._ingress_token_reader

    def _build_ingress_url(self) -> str:
        if self.sync_wait_ms is None:
            return self.ingress_url
        parts = urllib.parse.urlsplit(self.ingress_url)
        q = [(k, v) for (k, v) in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k != "wait"]
        q.append(("wait", str(self.sync_wait_ms)))
        new_query = urllib.parse.urlencode(q)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, new_query, parts.fragment))

    def _build_poll_url(self, turn_id: str) -> str:
        parts = urllib.parse.urlsplit(self.ingress_url)
        base_url = f"{parts.scheme}://{parts.netloc}"
        try:
            url = self.poll_url_template.format(
                base_url=base_url,
                turn_id=urllib.parse.quote(turn_id, safe=""),
            )
        except KeyError as e:
            raise CmsaiHookError("invalid_config", f"poll_url_template has unknown placeholder {e}") from e
        return _validate_http_url(url, "poll_url")

    def _build_headers(self, token: str, *, include_content_type: bool) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        for k, v in self.default_headers.items():
            if k.lower() not in ("authorization", "content-type"):
                hdrs[k] = v
        hdrs["Authorization"] = f"Bearer {token}"
        hdrs.setdefault("Accept", "application/json")
        if include_content_type:
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        return hdrs

    def _decode_json_body(self, raw: bytes, *, status: int, token: str) -> Any:
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            detail = _redact_text(raw.decode("utf-8", "replace")[:200], (token,))
            raise CmsaiHookError(
                "bad_payload",
                f"cmsai_hook returned invalid JSON: {e}",
                http_status=status,
                detail=detail,
            ) from e

    def _send_ingress(self, request: TurnRequest) -> tuple[int, bytes, str]:
        token = self._ingress_token_reader.load()
        url = self._build_ingress_url()
        payload = request.to_dict()
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = self._build_headers(token, include_content_type=True)

        eff_timeout = self.timeout_s
        if self.sync_wait_ms is not None:
            eff_timeout = max(eff_timeout, (self.sync_wait_ms / 1000.0) + 1.0)

        status, raw = self._http_request(
            "POST",
            url,
            body,
            headers,
            eff_timeout,
            self.max_response_bytes,
        )
        if len(raw) > self.max_response_bytes:
            raise CmsaiHookError(
                "response_too_large",
                f"cmsai_hook response exceeded max_response_bytes ({self.max_response_bytes} bytes)",
            )
        return status, raw, token

    def _parse_sync_reply(self, raw: bytes, *, status: int, token: str, turn_id: str) -> TurnReply:
        obj = self._decode_json_body(raw, status=status, token=token)
        try:
            _, reply = _extract_reply_payload(obj, expected_turn_id=turn_id)
            return reply
        except TurnContractError as e:
            raise CmsaiHookError(
                "invalid_reply",
                f"cmsai_hook sync reply violated TurnReply contract: {e}",
                http_status=status,
            ) from e

    def _poll_once(self, turn_id: str, token: str) -> tuple[str, TurnReply | None, str]:
        """Poll `poll_url_template` once. Returns (state, reply_or_none, detail)."""
        url = self._build_poll_url(turn_id)
        headers = self._build_headers(token, include_content_type=False)
        status, raw = self._http_request(
            "GET",
            url,
            None,
            headers,
            self.timeout_s,
            self.max_response_bytes,
        )
        if len(raw) > self.max_response_bytes:
            raise CmsaiHookError(
                "response_too_large",
                f"cmsai_hook poll response exceeded max_response_bytes ({self.max_response_bytes} bytes)",
            )
        if status in (202, 204):
            return "pending", None, ""
        if status != 200:
            detail = _redact_text(raw.decode("utf-8", "replace")[:240], (token,))
            raise CmsaiHookError(
                f"http_{status}",
                f"cmsai_hook poll failed HTTP {status}: {detail}",
                http_status=status,
                detail=detail,
            )

        obj = self._decode_json_body(raw, status=status, token=token)
        if not isinstance(obj, dict):
            raise CmsaiHookError("invalid_reply", "poll response must be a JSON object", http_status=status)

        remote_status = str(obj.get("status") or "").strip().lower()
        if remote_status in ("pending", "submitted", "running", "processing"):
            return "pending", None, ""
        if remote_status in ("failed", "error"):
            err_msg = _redact_text(str(obj.get("error") or obj.get("message") or "remote turn failed")[:240], (token,))
            return "failed", None, err_msg

        try:
            _, reply = _extract_reply_payload(obj, expected_turn_id=turn_id)
            return "completed", reply, ""
        except TurnContractError as e:
            raise CmsaiHookError(
                "invalid_reply",
                f"cmsai_hook poll reply violated TurnReply contract: {e}",
                http_status=status,
            ) from e

    def _await_async_turn(self, request: TurnRequest, active_store: TurnStore, token: str) -> TurnReply:
        deadline_s = max(0.0, float(request.context.deadline_ms) / 1000.0)
        if not self.poll_url_template:
            rec = active_store.await_reply(request.turn_id, deadline_s)
            if rec is not None and rec.status == "completed" and rec.reply is not None:
                return rec.reply
            if rec is not None and rec.status == "failed":
                raise CmsaiHookError("remote_failed", rec.error or "cmsai_hook turn failed")
            active_store.mark_timed_out(request.turn_id)
            raise CmsaiHookError(
                "deadline_exceeded",
                f"cmsai_hook turn {request.turn_id} exceeded deadline ({request.context.deadline_ms}ms)",
            )

        deadline_at = self._clock() + deadline_s
        while True:
            rec = active_store.get(request.turn_id)
            if rec is not None and rec.status == "completed" and rec.reply is not None:
                return rec.reply
            if rec is not None and rec.status == "failed":
                raise CmsaiHookError("remote_failed", rec.error or "cmsai_hook turn failed")

            state, reply, detail = self._poll_once(request.turn_id, token)
            if state == "completed" and reply is not None:
                active_store.complete(request.turn_id, reply)
                return reply
            if state == "failed":
                active_store.fail(request.turn_id, detail)
                raise CmsaiHookError("remote_failed", detail, detail=detail)

            remaining = deadline_at - self._clock()
            if remaining <= 0:
                active_store.mark_timed_out(request.turn_id)
                raise CmsaiHookError(
                    "deadline_exceeded",
                    f"cmsai_hook turn {request.turn_id} exceeded deadline ({request.context.deadline_ms}ms)",
                )

            wait_step = min(self.poll_interval_s, remaining)
            if rec is not None:
                if rec.completed_event.wait(timeout=wait_step):
                    rec_after = active_store.get(request.turn_id)
                    if rec_after is not None and rec_after.status == "completed" and rec_after.reply is not None:
                        return rec_after.reply
                    if rec_after is not None and rec_after.status == "failed":
                        raise CmsaiHookError("remote_failed", rec_after.error or "cmsai_hook turn failed")
            else:
                time.sleep(wait_step)

    def handle(self, request: TurnRequest, *, store: TurnStore | None = None) -> TurnReply:
        """Execute a TurnRequest against cmsai_hook synchronously or via 202 + TurnStore."""
        active_store = store if store is not None else self.store
        if active_store.get(request.turn_id) is None:
            active_store.create_pending(request, adapter=self.name)

        try:
            status, raw, token = self._send_ingress(request)
        except CmsaiHookError as exc:
            active_store.fail(request.turn_id, str(exc))
            raise
        except Exception as exc:
            err = CmsaiHookError("transport_error", f"{type(exc).__name__}: {exc}")
            active_store.fail(request.turn_id, str(err))
            raise err from exc

        if status == 200:
            try:
                reply = self._parse_sync_reply(raw, status=status, token=token, turn_id=request.turn_id)
            except CmsaiHookError as exc:
                active_store.fail(request.turn_id, str(exc))
                raise
            active_store.complete(request.turn_id, reply)
            return reply

        if status == 202:
            if raw.strip():
                ack = self._decode_json_body(raw, status=status, token=token)
                if isinstance(ack, dict) and ack.get("turn_id") is not None:
                    ack_tid = str(ack["turn_id"]).strip()
                    if ack_tid and ack_tid != request.turn_id:
                        err = CmsaiHookError(
                            "turn_id_mismatch",
                            f"202 ack turn_id mismatch: expected {request.turn_id!r}, got {ack_tid!r}",
                            http_status=status,
                        )
                        active_store.fail(request.turn_id, str(err))
                        raise err
            return self._await_async_turn(request, active_store, token)

        detail = _redact_text(raw.decode("utf-8", "replace")[:240], (token,))
        err = CmsaiHookError(
            f"http_{status}",
            f"cmsai_hook ingress failed HTTP {status}: {detail}",
            http_status=status,
            detail=detail,
        )
        active_store.fail(request.turn_id, str(err))
        raise err

    def submit(self, request: TurnRequest, store: TurnStore) -> str:
        """Create a pending turn in `store` and dispatch ingress asynchronously."""
        store.create_pending(request, adapter=self.name)

        def _run() -> None:
            try:
                status, raw, token = self._send_ingress(request)
            except Exception as exc:
                store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                return

            if status == 200:
                try:
                    reply = self._parse_sync_reply(raw, status=status, token=token, turn_id=request.turn_id)
                except Exception as exc:
                    store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                    return
                store.complete(request.turn_id, reply)
                return

            if status == 202:
                if raw.strip():
                    try:
                        ack = self._decode_json_body(raw, status=status, token=token)
                    except Exception as exc:
                        store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                        return
                    if isinstance(ack, dict) and ack.get("turn_id") is not None:
                        ack_tid = str(ack["turn_id"]).strip()
                        if ack_tid and ack_tid != request.turn_id:
                            store.fail(
                                request.turn_id,
                                f"202 ack turn_id mismatch: expected {request.turn_id!r}, got {ack_tid!r}",
                            )
                            return
                if self.poll_url_template:
                    try:
                        self._await_async_turn(request, store, token)
                    except CmsaiHookError as exc:
                        if exc.code != "deadline_exceeded":
                            store.fail(request.turn_id, str(exc))
                # Without polling, turn remains pending in `store` until callback arrives
                return

            detail = _redact_text(raw.decode("utf-8", "replace")[:240], (token,))
            store.fail(request.turn_id, f"HTTP {status}: {detail}")

        t = threading.Thread(
            target=_run,
            name=f"baoserver-agent-{self.name}-{request.turn_id[:8]}",
            daemon=True,
        )
        t.start()
        return request.turn_id

    def handle_callback(
        self,
        headers: Mapping[str, str] | None,
        body: bytes | bytearray | str | dict[str, Any],
        store: TurnStore | None = None,
    ) -> CallbackResult:
        """Process an inbound `POST /agent/reply` callback against `store`."""
        active_store = store if store is not None else self.store
        expected_token = self._callback_token_reader.load()

        auth_header = ""
        if headers:
            for k, v in headers.items():
                if str(k).lower() == "authorization":
                    auth_header = str(v).strip()
                    break

        parts = auth_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return CallbackResult(status=401, body={"ok": False, "error": "unauthorized"})
        presented = parts[1].strip()
        if not presented or not hmac.compare_digest(
            presented.encode("utf-8"),
            expected_token.encode("utf-8"),
        ):
            return CallbackResult(status=401, body={"ok": False, "error": "unauthorized"})

        if isinstance(body, dict):
            payload_obj: Any = body
        elif isinstance(body, (bytes, bytearray)):
            try:
                payload_obj = json.loads(bytes(body).decode("utf-8"))
            except Exception as e:
                return CallbackResult(status=400, body={"ok": False, "error": f"invalid JSON: {e}"})
        elif isinstance(body, str):
            try:
                payload_obj = json.loads(body)
            except Exception as e:
                return CallbackResult(status=400, body={"ok": False, "error": f"invalid JSON: {e}"})
        else:
            return CallbackResult(status=400, body={"ok": False, "error": "unsupported callback body type"})

        try:
            turn_id, reply = _extract_reply_payload(
                payload_obj,
                expected_turn_id=None,
            )
        except TurnContractError as e:
            return CallbackResult(status=400, body={"ok": False, "error": f"invalid contract: {e}"})

        if not turn_id:
            return CallbackResult(status=400, body={"ok": False, "error": "missing required turn_id"})

        existing = active_store.get(turn_id)
        if existing is None:
            return CallbackResult(
                status=404,
                turn_id=turn_id,
                body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id},
            )

        was_completed = existing.status == "completed" and existing.reply is not None
        rec = active_store.complete(turn_id, reply)
        if rec is None:
            return CallbackResult(
                status=404,
                turn_id=turn_id,
                body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id},
            )

        return CallbackResult(
            status=200,
            turn_id=turn_id,
            duplicate=was_completed,
            late_reply=rec.late_reply,
            body={
                "ok": True,
                "turn_id": turn_id,
                "status": rec.status,
                "duplicate": was_completed,
                "late_reply": rec.late_reply,
            },
        )

    def probe(self) -> tuple[bool, str | None]:
        try:
            self._ingress_token_reader.load()
            if self.callback_token_file:
                self._callback_token_reader.load()
            return True, None
        except Exception as e:
            return False, str(e)


__all__ = [
    "CallbackResult",
    "CmsaiHookAgent",
    "CmsaiHookError",
    "DEFAULT_CMSGW_TOKEN_FILE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_TIMEOUT_S",
]
