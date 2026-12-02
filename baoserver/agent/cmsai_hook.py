"""cmsai_hook agent adapter: cmsgw Wave 1B Mode B External Agent Binding (P5, D-3/D-7/D-12).

Wave 1B Planned Contract:
- Outbound Auth: reuses `baoserver` Assume-Breach Ed25519 keypair
  (`/etc/baoserver/cmsgw-ed25519.key`) via `X-Ext-Client`, `X-Ext-Ts`,
  `X-Ext-Nonce`, `X-Ext-Sig` on BOTH `POST` turn ingress and `GET` turn polling.
  `Cookie` headers are strictly stripped/forbidden (`400 EXT_COOKIE_FORBIDDEN`).
  Optional `auth_mode="bearer"` remains supported only when explicitly requested.
- Ingress: `POST {base_url}/api/v2/ext/{client_id}/turns` (or configurable alias)
  with flat JSON body `{device, session, transcript, context, turn_id}` plus
  optional `wait_ms` (0..15000, in JSON body — never URL query string) and strict
  guard against forbidden override fields (`EXT_FIELD_FORBIDDEN`).
- Responses: inline `200` (`BaoReply` with canonical Wave 1B command kinds
  `volume` / `bluetooth` / `playback`), async `202` (`{status, turn_id, poll_url,
  effective_wait_ms}`) + `TurnStore` callback / optional signed `GET` polling,
  and typed Wave 1B error mapping (`EXT_REQUEST_IN_FLIGHT`, `EXT_TURN_CONFLICT`,
  `EXT_QUEUE_FULL`, `EXT_QUOTA_EXCEEDED` + `Retry-After`, `EXT_SOURCE_UNBOUND`,
  `EXT_TURN_NOT_FOUND`, `EXT_AGENT_TIMEOUT`, `EXT_NO_REPLY`).
- Inbound Callback (`handle_callback`): HMAC-SHA256 verification via
  `X-Ext-Signature` (or compat alias `X-Hook-Signature`) against raw body bytes,
  handling `{"kind": "reply", ...}` idempotently (including late arrivals) and
  `{"kind": "binding", ...}` acknowledgements.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from baoserver.agent.base import AgentError, BaseAgent
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.core.turns import (
    CommandAction,
    TurnContractError,
    TurnReply,
    TurnRequest,
    TurnStore,
)
from baoserver.providers.vertex_transport import (
    ALLOWED_AUTH_MODES,
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    Ed25519KeySigner,
    VertexTransportError,
    _headers_to_dict,
    _parse_retry_after,
    sign_ext_ed25519_headers,
)

DEFAULT_INGRESS_PATH_TEMPLATE = "/api/v2/ext/{client_id}/turns"
DEFAULT_POLL_URL_TEMPLATE = "{base_url}/api/v2/ext/{client_id}/turns/{turn_id}"
DEFAULT_TIMEOUT_S = 15.0
DEFAULT_POLL_INTERVAL_S = 0.25
DEFAULT_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_WAIT_MS = 15000

FORBIDDEN_OVERRIDE_FIELDS: frozenset[str] = frozenset(
    {
        "agent",
        "model",
        "tools",
        "system",
        "sessionID",
        "directory",
        "noReply",
    }
)
CANONICAL_COMMAND_KINDS: frozenset[str] = frozenset({"volume", "bluetooth", "playback"})
_RESERVED_OUTBOUND_HEADERS: frozenset[str] = frozenset(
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
_SAFE_CLIENT_RX = re.compile(r"^[A-Za-z0-9._-]+$")

HttpRequestFn = Callable[
    [str, str, bytes | None, dict[str, str], float, int],
    tuple[int, bytes] | tuple[int, bytes, dict[str, str]],
]

_KNOWN_EXT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "EXT_COOKIE_FORBIDDEN",
        "EXT_FIELD_FORBIDDEN",
        "EXT_REQUEST_IN_FLIGHT",
        "EXT_TURN_CONFLICT",
        "EXT_QUEUE_FULL",
        "EXT_QUOTA_EXCEEDED",
        "EXT_SOURCE_UNBOUND",
        "EXT_TURN_NOT_FOUND",
        "EXT_AGENT_TIMEOUT",
        "EXT_PROVIDER_TIMEOUT",
        "EXT_NO_REPLY",
    }
)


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


@dataclass(frozen=True)
class CallbackResult:
    """Structured result returned by `CmsaiHookAgent.handle_callback`."""

    status: int
    body: dict[str, Any]
    turn_id: str = ""
    kind: str = ""
    duplicate: bool = False
    late_reply: bool = False


def _redact_text(text: str, secrets_to_mask: tuple[str, ...]) -> str:
    out = text
    for sec in secrets_to_mask:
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


def _validate_client_id(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or not _SAFE_CLIENT_RX.match(cid):
        raise CmsaiHookError("invalid_config", f"invalid client_id: {client_id!r}")
    return cid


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
            return int(resp.status), _read_bounded_stream(resp, max_bytes), _headers_to_dict(resp.headers)
    except CmsaiHookError:
        raise
    except urllib.error.HTTPError as e:
        err_body = b""
        try:
            err_body = _read_bounded_stream(e, min(max_bytes, 65536))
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


def _normalize_command_entry(cmd: Any) -> CommandAction:
    """Map either frozen CommandAction dicts or Wave 1B canonical kind commands."""
    if isinstance(cmd, CommandAction):
        return cmd
    if not isinstance(cmd, dict):
        raise TurnContractError(f"invalid command entry: {cmd!r}")

    kind = cmd.get("kind")
    if kind is None:
        return CommandAction.from_dict(cmd)

    norm_kind = str(kind).strip().lower()
    if norm_kind not in CANONICAL_COMMAND_KINDS:
        raise TurnContractError(f"unsupported command kind: {kind!r}")

    raw_action = cmd.get("action")
    raw_name = cmd.get("name")
    act = str(raw_action).strip().lower() if raw_action is not None else ""
    explicit_name = str(raw_name).strip() if raw_name is not None else ""

    if norm_kind == "volume":
        val = cmd.get("value")
        if val is None and "steps" in cmd:
            val = cmd.get("steps")
        if val is None and "level" in cmd:
            val = cmd.get("level")
        vol_action_map = {
            "set": "volume_set",
            "volume_set": "volume_set",
            "up": "volume_up",
            "volume_up": "volume_up",
            "down": "volume_down",
            "volume_down": "volume_down",
            "max": "volume_max",
            "volume_max": "volume_max",
            "min": "volume_min",
            "volume_min": "volume_min",
            "mute": "mute",
            "unmute": "unmute",
            "ask": "ask_volume",
            "ask_volume": "ask_volume",
        }
        target_name = vol_action_map.get(act or explicit_name.lower())
        if not target_name:
            raise TurnContractError(f"unsupported volume command action/name: {cmd!r}")
        if act and explicit_name and vol_action_map.get(explicit_name.lower()) != target_name:
            raise TurnContractError(f"mismatched volume command name {explicit_name!r} vs action {act!r}")
        return CommandAction(name=target_name, value=val)

    if norm_kind == "bluetooth":
        bt_map = {
            "open": "bt_open",
            "bt_open": "bt_open",
            "close": "bt_close",
            "bt_close": "bt_close",
            "connect": "bt_connect",
            "bt_connect": "bt_connect",
        }
        target_name = bt_map.get(act or explicit_name.lower())
        if not target_name:
            raise TurnContractError(f"unsupported bluetooth command action/name: {cmd!r}")
        if act and explicit_name and bt_map.get(explicit_name.lower()) != target_name:
            raise TurnContractError(f"mismatched bluetooth command name {explicit_name!r} vs action {act!r}")
        return CommandAction(name=target_name, value=None)

    # norm_kind == "playback"
    pb_map = {
        "play": "play",
        "pause": "pause",
        "stop": "stop",
        "next": "next",
        "previous": "previous",
        "prev": "previous",
    }
    target_name = pb_map.get(act or explicit_name.lower())
    if not target_name:
        raise TurnContractError(f"unsupported playback command action/name: {cmd!r}")
    if act and explicit_name and pb_map.get(explicit_name.lower()) != target_name:
        raise TurnContractError(f"mismatched playback command name {explicit_name!r} vs action {act!r}")
    return CommandAction(name=target_name, value=None)


def _normalize_reply_dict(reply_dict: dict[str, Any]) -> TurnReply:
    if not isinstance(reply_dict, dict):
        raise TurnContractError("AgentReply must be an object")
    for req_key in ("speak_text", "commands", "session"):
        if req_key not in reply_dict:
            raise TurnContractError(f"missing required AgentReply field: {req_key}")
    raw_cmds = reply_dict["commands"]
    if not isinstance(raw_cmds, list):
        raise TurnContractError("reply.commands must be a list")
    norm_cmds = [_normalize_command_entry(c) for c in raw_cmds]
    return TurnReply(
        speak_text=reply_dict["speak_text"],
        commands=norm_cmds,
        session=str(reply_dict["session"]),
        audio_url=reply_dict.get("audio_url"),
        domain=str(reply_dict.get("domain") or ""),
        intent=str(reply_dict.get("intent") or ""),
    )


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

    return tid, _normalize_reply_dict(reply_dict)


def _extract_ext_error(status: int, raw: bytes, redact: tuple[str, ...]) -> tuple[str, str]:
    """Extract Wave 1B `EXT_*` error code and safe detail from an HTTP error response."""
    text = raw.decode("utf-8", "replace")
    parsed: Any = None
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = None

    ext_code = ""
    msg = ""
    if isinstance(parsed, dict):
        err_obj = parsed.get("error")
        if isinstance(err_obj, dict):
            if isinstance(err_obj.get("code"), str):
                ext_code = err_obj["code"].strip()
            if isinstance(err_obj.get("message"), str):
                msg = err_obj["message"].strip()
        elif isinstance(err_obj, str) and err_obj.strip():
            if err_obj.strip().startswith("EXT_"):
                ext_code = err_obj.strip()
            else:
                msg = err_obj.strip()
        if not ext_code and isinstance(parsed.get("code"), str):
            ext_code = parsed["code"].strip()
        if not msg and isinstance(parsed.get("message"), str):
            msg = parsed["message"].strip()

    if not ext_code:
        for known in _KNOWN_EXT_ERROR_CODES:
            if known in text:
                ext_code = known
                break

    code = ext_code if ext_code else f"http_{status}"
    detail = _redact_text((msg or text)[:240], redact)
    return code, detail


class _SecretTokenReader:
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


def _validate_wait_ms(wait_ms: Any) -> int | None:
    if wait_ms is None:
        return None
    if isinstance(wait_ms, bool) or not isinstance(wait_ms, int):
        raise CmsaiHookError(
            "invalid_config",
            f"wait_ms must be a non-negative integer <= {MAX_WAIT_MS}, got {wait_ms!r}",
        )
    if wait_ms < 0 or wait_ms > MAX_WAIT_MS:
        raise CmsaiHookError(
            "invalid_config",
            f"wait_ms must be within 0..{MAX_WAIT_MS}, got {wait_ms!r}",
        )
    return wait_ms


def _assert_no_forbidden_fields(payload: Mapping[str, Any]) -> None:
    found = sorted(k for k in payload.keys() if k in FORBIDDEN_OVERRIDE_FIELDS)
    if found:
        raise CmsaiHookError(
            "EXT_FIELD_FORBIDDEN",
            f"request body contains forbidden override field(s): {', '.join(found)}",
        )


def _extract_known_code_prefix(text: str | None) -> str | None:
    if not text:
        return None
    for known in _KNOWN_EXT_ERROR_CODES:
        if text == known or text.startswith(f"{known}:") or known in text:
            return known
    return None


class CmsaiHookAgent(BaseAgent):
    """HTTP adapter for cmsgw Wave 1B Mode B External Agent Binding (`ext_type = bao`)."""

    name = "cmsai_hook"

    def __init__(
        self,
        *,
        base_url: str = "",
        ingress_url: str = "",
        ingress_path_template: str = DEFAULT_INGRESS_PATH_TEMPLATE,
        client_id: str = DEFAULT_CLIENT_ID,
        auth_mode: str = DEFAULT_AUTH_MODE,
        ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE,
        token_file: str = DEFAULT_CMSGW_TOKEN_FILE,
        callback_secret_file: str | None = None,
        callback_token_file: str | None = None,
        reply_to: str = "",
        wait_ms: int | None = None,
        sync_wait_ms: int | None = None,
        enable_polling: bool | None = None,
        poll_url_template: str = "",
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        headers: dict[str, str] | None = None,
        store: TurnStore | None = None,
        http_request: HttpRequestFn | None = None,
        clock: Callable[[], float] | None = None,
        epoch_clock: Callable[[], float] | None = None,
        nonce_fn: Callable[[], str] | None = None,
    ):
        self.client_id = _validate_client_id(client_id)

        norm_auth = (auth_mode or "").strip().lower()
        if norm_auth not in ALLOWED_AUTH_MODES:
            raise CmsaiHookError(
                "invalid_config",
                f"unsupported auth_mode {auth_mode!r}; expected one of {ALLOWED_AUTH_MODES}",
            )
        self.auth_mode = norm_auth

        raw_ingress = (ingress_url or "").strip()
        raw_base = (base_url or "").strip()
        if raw_ingress:
            if "{client_id}" in raw_ingress:
                raw_ingress = raw_ingress.format(client_id=self.client_id)
            self.ingress_url = _validate_http_url(raw_ingress, "ingress_url")
            if raw_base:
                self.base_url = _validate_http_url(raw_base, "base_url").rstrip("/")
            else:
                parts = urllib.parse.urlsplit(self.ingress_url)
                self.base_url = f"{parts.scheme}://{parts.netloc}"
        elif raw_base:
            self.base_url = _validate_http_url(raw_base, "base_url").rstrip("/")
            tpl = (ingress_path_template or DEFAULT_INGRESS_PATH_TEMPLATE).strip()
            if not tpl:
                raise CmsaiHookError("invalid_config", "ingress_path_template must not be empty")
            if not tpl.startswith("/"):
                tpl = "/" + tpl
            try:
                path = tpl.format(client_id=self.client_id)
            except KeyError as e:
                raise CmsaiHookError(
                    "invalid_config",
                    f"ingress_path_template has unknown placeholder {e}",
                ) from e
            self.ingress_url = _validate_http_url(f"{self.base_url}{path}", "ingress_url")
        else:
            raise CmsaiHookError("invalid_config", "either base_url or ingress_url must be provided")

        self.ed25519_key_file = (ed25519_key_file or "").strip() or DEFAULT_ED25519_KEY_FILE
        self.token_file = (token_file or "").strip() or DEFAULT_CMSGW_TOKEN_FILE

        if (
            callback_secret_file is not None
            and callback_token_file is not None
            and callback_secret_file.strip() != callback_token_file.strip()
        ):
            raise CmsaiHookError(
                "invalid_config",
                "callback_secret_file and callback_token_file must match if both are supplied",
            )
        cb_raw = callback_secret_file if callback_secret_file is not None else (callback_token_file or "")
        self.callback_secret_file = cb_raw.strip() or None

        self.reply_to = (reply_to or "").strip()
        if self.reply_to:
            self.reply_to = _validate_http_url(self.reply_to, "reply_to")

        if wait_ms is not None and sync_wait_ms is not None and wait_ms != sync_wait_ms:
            raise CmsaiHookError(
                "invalid_config",
                "wait_ms and sync_wait_ms must match if both are supplied",
            )
        eff_wait = wait_ms if wait_ms is not None else sync_wait_ms
        self.wait_ms = _validate_wait_ms(eff_wait)
        self.sync_wait_ms = self.wait_ms

        self.poll_url_template = (poll_url_template or "").strip()
        self.enable_polling = bool(self.poll_url_template) if enable_polling is None else bool(enable_polling)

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
                if key and key.lower() not in _RESERVED_OUTBOUND_HEADERS:
                    self.default_headers[key] = str(v)

        self.store = store if store is not None else TurnStore()
        self._http_request = http_request or _default_http_request
        self._clock = clock or time.monotonic
        self._epoch_clock = epoch_clock or time.time
        self._nonce_fn = nonce_fn or (lambda: secrets.token_urlsafe(18))

        self._ed25519_signer = Ed25519KeySigner(self.ed25519_key_file, mode="cmsai_hook")
        self._bearer_token_reader = _SecretTokenReader(self.token_file, "token")
        self._callback_secret_reader = (
            _SecretTokenReader(self.callback_secret_file, "callback_secret", error_prefix="callback_secret")
            if self.callback_secret_file
            else None
        )

    def _build_poll_url(self, turn_id: str, *, poll_url_override: str | None = None) -> str:
        if poll_url_override:
            resolved = urllib.parse.urljoin(self.base_url + "/", poll_url_override.strip())
            return _validate_http_url(resolved, "poll_url")
        tpl = self.poll_url_template or DEFAULT_POLL_URL_TEMPLATE
        try:
            url = tpl.format(
                base_url=self.base_url,
                client_id=self.client_id,
                turn_id=urllib.parse.quote(turn_id, safe=""),
            )
        except KeyError as e:
            raise CmsaiHookError("invalid_config", f"poll_url_template has unknown placeholder {e}") from e
        resolved = urllib.parse.urljoin(self.base_url + "/", url)
        return _validate_http_url(resolved, "poll_url")

    def _build_outbound_headers(
        self,
        method: str,
        url: str,
        raw_body: bytes,
        *,
        include_content_type: bool,
    ) -> tuple[dict[str, str], tuple[str, ...]]:
        hdrs: dict[str, str] = {}
        for k, v in self.default_headers.items():
            if k.lower() not in _RESERVED_OUTBOUND_HEADERS:
                hdrs[k] = v
        hdrs.setdefault("Accept", "application/json")
        if include_content_type:
            hdrs["Content-Type"] = "application/json; charset=utf-8"

        if self.auth_mode == "ed25519":
            ts = str(int(self._epoch_clock()))
            nonce = str(self._nonce_fn()).strip()
            if not nonce or any(ch in nonce for ch in ("\r", "\n")):
                raise CmsaiHookError("auth_sign_error", "generated nonce is invalid")
            try:
                sig_hdrs = sign_ext_ed25519_headers(
                    client_id=self.client_id,
                    method=method,
                    url=url,
                    raw_body=raw_body,
                    key_file=self.ed25519_key_file,
                    ts=ts,
                    nonce=nonce,
                    signer=self._ed25519_signer,
                )
            except VertexTransportError as e:
                raise CmsaiHookError(e.code, e.message) from e
            hdrs.update(sig_hdrs)
            return hdrs, ()

        token = self._bearer_token_reader.load()
        hdrs["Authorization"] = f"Bearer {token}"
        return hdrs, (token,)

    def _invoke_http(
        self,
        method: str,
        url: str,
        body: bytes | None,
        headers: dict[str, str],
    ) -> tuple[int, bytes, dict[str, str]]:
        # Belt-and-suspenders guard: Wave 1B rejects any Cookie header (400 EXT_COOKIE_FORBIDDEN).
        clean_headers = {k: v for k, v in headers.items() if k.lower() != "cookie"}
        res = self._http_request(method, url, body, clean_headers, self.timeout_s, self.max_response_bytes)
        if isinstance(res, tuple) and len(res) == 3:
            status, raw, resp_headers = res
        elif isinstance(res, tuple) and len(res) == 2:
            status, raw = res
            resp_headers = {}
        else:
            raise CmsaiHookError(
                "bad_payload",
                f"unexpected http_request return type: {type(res).__name__}",
            )
        if len(raw) > self.max_response_bytes:
            raise CmsaiHookError(
                "response_too_large",
                f"cmsai_hook response exceeded max_response_bytes ({self.max_response_bytes} bytes)",
            )
        return int(status), raw, _headers_to_dict(resp_headers)

    def _decode_json_body(self, raw: bytes, *, status: int, redact: tuple[str, ...]) -> Any:
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            detail = _redact_text(raw.decode("utf-8", "replace")[:200], redact)
            raise CmsaiHookError(
                "bad_payload",
                f"cmsai_hook returned invalid JSON: {e}",
                http_status=status,
                detail=detail,
            ) from e

    def _make_http_error(
        self,
        status: int,
        raw: bytes,
        resp_headers: dict[str, str],
        redact: tuple[str, ...],
        *,
        context: str = "ingress",
    ) -> CmsaiHookError:
        code, detail = _extract_ext_error(status, raw, redact)
        retry_after = (
            _parse_retry_after(resp_headers, now_epoch=self._epoch_clock())
            if status == 429
            else None
        )
        return CmsaiHookError(
            code,
            f"cmsai_hook {context} failed HTTP {status}: {detail}",
            http_status=status,
            retry_after=retry_after,
            detail=detail,
        )

    def build_request_payload(
        self,
        request: TurnRequest,
        *,
        wait_ms: int | None = None,
        extra_fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build Wave 1B flat JSON body (`ext_type = bao`) and reject forbidden override fields."""
        eff_wait = _validate_wait_ms(wait_ms if wait_ms is not None else self.wait_ms)
        payload = request.to_dict()
        if eff_wait is not None:
            payload["wait_ms"] = eff_wait
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        if extra_fields:
            for k, v in extra_fields.items():
                payload[str(k)] = v
        _assert_no_forbidden_fields(payload)
        return payload

    def _send_ingress(
        self,
        request: TurnRequest,
        *,
        wait_ms: int | None = None,
        extra_fields: Mapping[str, Any] | None = None,
    ) -> tuple[int, bytes, dict[str, str], tuple[str, ...]]:
        payload = self.build_request_payload(request, wait_ms=wait_ms, extra_fields=extra_fields)
        _assert_no_forbidden_fields(payload)
        raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers, redact = self._build_outbound_headers(
            "POST",
            self.ingress_url,
            raw_body,
            include_content_type=True,
        )
        status, raw, resp_headers = self._invoke_http("POST", self.ingress_url, raw_body, headers)
        return status, raw, resp_headers, redact

    def _check_ext_no_reply_dict(self, obj: Mapping[str, Any], *, status: int, redact: tuple[str, ...]) -> None:
        st = str(obj.get("status") or "").strip()
        code = str(obj.get("code") or "").strip()
        err_obj = obj.get("error")
        err_code = err_obj.get("code") if isinstance(err_obj, dict) else (err_obj if isinstance(err_obj, str) else "")
        if st == "EXT_NO_REPLY" or st.lower() == "no_reply" or code == "EXT_NO_REPLY" or str(err_code).strip() == "EXT_NO_REPLY":
            detail = _redact_text(str(obj.get("message") or "agent returned EXT_NO_REPLY")[:240], redact)
            raise CmsaiHookError("EXT_NO_REPLY", f"cmsai_hook turn produced EXT_NO_REPLY: {detail}", http_status=status, detail=detail)

    def _parse_sync_reply(
        self,
        raw: bytes,
        *,
        status: int,
        redact: tuple[str, ...],
        turn_id: str,
    ) -> TurnReply:
        decoded = self._decode_json_body(raw, status=status, redact=redact)
        if isinstance(decoded, dict):
            self._check_ext_no_reply_dict(decoded, status=status, redact=redact)
        try:
            _, reply = _extract_reply_payload(decoded, expected_turn_id=turn_id)
            return reply
        except TurnContractError as e:
            raise CmsaiHookError(
                "bad_payload",
                f"cmsai_hook reply violated frozen contract: {e}",
                http_status=status,
            ) from e

    def _parse_async_ack(
        self,
        raw: bytes,
        *,
        status: int,
        redact: tuple[str, ...],
        expected_turn_id: str,
    ) -> str | None:
        if not raw.strip():
            return None
        ack = self._decode_json_body(raw, status=status, redact=redact)
        if not isinstance(ack, dict):
            raise CmsaiHookError(
                "bad_payload",
                "cmsai_hook 202 ack must be a JSON object",
                http_status=status,
            )
        self._check_ext_no_reply_dict(ack, status=status, redact=redact)

        if ack.get("turn_id") is not None:
            ack_tid = str(ack["turn_id"]).strip()
            if ack_tid and ack_tid != expected_turn_id:
                raise CmsaiHookError(
                    "turn_id_mismatch",
                    f"202 ack turn_id mismatch: expected {expected_turn_id!r}, got {ack_tid!r}",
                    http_status=status,
                )

        if "effective_wait_ms" in ack and ack["effective_wait_ms"] is not None:
            ew = ack["effective_wait_ms"]
            if isinstance(ew, bool) or not isinstance(ew, int) or ew < 0:
                raise CmsaiHookError(
                    "bad_payload",
                    f"202 ack effective_wait_ms must be a non-negative integer, got {ew!r}",
                    http_status=status,
                )

        raw_poll = ack.get("poll_url")
        if raw_poll is not None:
            if not isinstance(raw_poll, str):
                raise CmsaiHookError("bad_payload", "202 ack poll_url must be a string", http_status=status)
            cleaned = raw_poll.strip()
            if cleaned:
                return cleaned
        return None

    def _poll_once(self, turn_id: str, poll_url: str) -> tuple[str, TurnReply | None, str, str | None]:
        headers, redact = self._build_outbound_headers(
            "GET",
            poll_url,
            b"",
            include_content_type=False,
        )
        status, raw, resp_headers = self._invoke_http("GET", poll_url, None, headers)
        if status == 202:
            return "pending", None, "", None
        if status != 200:
            raise self._make_http_error(status, raw, resp_headers, redact, context="poll")

        decoded = self._decode_json_body(raw, status=status, redact=redact)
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
            code, detail = _extract_ext_error(status, raw, redact)
            if code.startswith("http_"):
                code = "EXT_AGENT_TIMEOUT" if state_low in ("timed_out", "timeout") else "remote_failed"
            return "failed", None, detail or state, code

        self._check_ext_no_reply_dict(decoded, status=status, redact=redact)
        try:
            _, reply = _extract_reply_payload(decoded, expected_turn_id=turn_id)
            return "completed", reply, "", None
        except TurnContractError as e:
            raise CmsaiHookError(
                "bad_payload",
                f"poll reply violated frozen contract: {e}",
                http_status=status,
            ) from e

    def _raise_from_failed_record(self, error_text: str | None) -> None:
        msg = error_text or "cmsai_hook turn failed"
        ext_code = _extract_known_code_prefix(msg)
        raise CmsaiHookError(ext_code or "remote_failed", msg, detail=msg)

    def _await_async_turn(
        self,
        request: TurnRequest,
        active_store: TurnStore,
        *,
        poll_url_override: str | None = None,
    ) -> TurnReply:
        deadline_s = max(0.0, float(request.context.deadline_ms) / 1000.0)
        if not self.enable_polling:
            rec = active_store.get(request.turn_id)
            if rec is not None:
                if rec.status == "completed" and rec.reply is not None:
                    return rec.reply
                if rec.status == "failed":
                    self._raise_from_failed_record(rec.error)
                rec.completed_event.wait(timeout=deadline_s)
                rec_after = active_store.get(request.turn_id)
                if rec_after is not None:
                    if rec_after.status == "completed" and rec_after.reply is not None:
                        return rec_after.reply
                    if rec_after.status == "failed":
                        self._raise_from_failed_record(rec_after.error)
            active_store.mark_timed_out(request.turn_id)
            raise CmsaiHookError(
                "deadline_exceeded",
                f"cmsai_hook turn {request.turn_id} exceeded deadline ({request.context.deadline_ms}ms)",
            )

        poll_url = self._build_poll_url(request.turn_id, poll_url_override=poll_url_override)
        deadline_at = self._clock() + deadline_s
        while True:
            rec = active_store.get(request.turn_id)
            if rec is not None and rec.status == "completed" and rec.reply is not None:
                return rec.reply
            if rec is not None and rec.status == "failed":
                self._raise_from_failed_record(rec.error)

            state, reply, detail, err_code = self._poll_once(request.turn_id, poll_url)
            if state == "completed" and reply is not None:
                active_store.complete(request.turn_id, reply)
                return reply
            if state == "failed":
                code = err_code or "remote_failed"
                active_store.fail(request.turn_id, f"{code}: {detail}" if detail and detail != code else code)
                raise CmsaiHookError(code, detail or code, detail=detail)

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
                        self._raise_from_failed_record(rec_after.error)
            else:
                time.sleep(wait_step)

    def handle(
        self,
        request: TurnRequest,
        *,
        store: TurnStore | None = None,
        wait_ms: int | None = None,
        extra_fields: Mapping[str, Any] | None = None,
    ) -> TurnReply:
        """Execute a TurnRequest against cmsgw Wave 1B Mode B synchronously or via 202 + TurnStore."""
        active_store = store if store is not None else self.store
        if active_store.get(request.turn_id) is None:
            active_store.create_pending(request, adapter=self.name)

        try:
            status, raw, resp_headers, redact = self._send_ingress(
                request,
                wait_ms=wait_ms,
                extra_fields=extra_fields,
            )
        except CmsaiHookError as exc:
            active_store.fail(request.turn_id, str(exc))
            raise
        except Exception as exc:
            err = CmsaiHookError("transport_error", f"{type(exc).__name__}: {exc}")
            active_store.fail(request.turn_id, str(err))
            raise err from exc

        if status == 200:
            try:
                reply = self._parse_sync_reply(raw, status=status, redact=redact, turn_id=request.turn_id)
            except CmsaiHookError as exc:
                active_store.fail(request.turn_id, str(exc))
                raise
            active_store.complete(request.turn_id, reply)
            return reply

        if status == 202:
            try:
                poll_url_override = self._parse_async_ack(
                    raw,
                    status=status,
                    redact=redact,
                    expected_turn_id=request.turn_id,
                )
            except CmsaiHookError as exc:
                active_store.fail(request.turn_id, str(exc))
                raise
            try:
                return self._await_async_turn(
                    request,
                    active_store,
                    poll_url_override=poll_url_override,
                )
            except CmsaiHookError as exc:
                if exc.code != "deadline_exceeded":
                    active_store.fail(request.turn_id, str(exc))
                raise

        err = self._make_http_error(status, raw, resp_headers, redact, context="ingress")
        active_store.fail(request.turn_id, str(err))
        raise err

    def submit(
        self,
        request: TurnRequest,
        store: TurnStore,
        *,
        wait_ms: int | None = None,
        extra_fields: Mapping[str, Any] | None = None,
    ) -> str:
        """Create a pending turn in `store` and dispatch ingress asynchronously."""
        if store.get(request.turn_id) is None:
            store.create_pending(request, adapter=self.name)

        def _run() -> None:
            try:
                status, raw, resp_headers, redact = self._send_ingress(
                    request,
                    wait_ms=wait_ms,
                    extra_fields=extra_fields,
                )
            except Exception as exc:
                store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                return

            if status == 200:
                try:
                    reply = self._parse_sync_reply(raw, status=status, redact=redact, turn_id=request.turn_id)
                except Exception as exc:
                    store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                    return
                store.complete(request.turn_id, reply)
                return

            if status == 202:
                try:
                    poll_url_override = self._parse_async_ack(
                        raw,
                        status=status,
                        redact=redact,
                        expected_turn_id=request.turn_id,
                    )
                except Exception as exc:
                    store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")
                    return
                if self.enable_polling:
                    try:
                        self._await_async_turn(
                            request,
                            store,
                            poll_url_override=poll_url_override,
                        )
                    except CmsaiHookError as exc:
                        if exc.code != "deadline_exceeded":
                            store.fail(request.turn_id, str(exc))
                return

            err = self._make_http_error(status, raw, resp_headers, redact, context="ingress")
            store.fail(request.turn_id, str(err))

        t = threading.Thread(
            target=_run,
            name=f"baoserver-agent-{self.name}-{request.turn_id[:8]}",
            daemon=True,
        )
        t.start()
        return request.turn_id

    def _verify_callback_hmac(self, headers: Mapping[str, str] | None, raw_bytes: bytes) -> bool:
        if self._callback_secret_reader is None:
            raise CmsaiHookError("callback_secret_missing", "callback_secret_file is not configured")
        secret = self._callback_secret_reader.load()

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

        if raw_sig.lower().startswith("sha256="):
            hex_part = raw_sig[7:].strip()
        else:
            hex_part = raw_sig

        if not _HEX64_RX.match(hex_part):
            return False

        expected_hex = hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest().lower()
        return hmac.compare_digest(hex_part.lower().encode("ascii"), expected_hex.encode("ascii"))

    def handle_callback(
        self,
        headers: Mapping[str, str] | None,
        body: bytes | bytearray | str | dict[str, Any],
        store: TurnStore | None = None,
    ) -> CallbackResult:
        """Process an inbound HMAC-SHA256-signed callback event against `store`."""
        active_store = store if store is not None else self.store

        if isinstance(body, (bytes, bytearray)):
            raw_bytes = bytes(body)
        elif isinstance(body, str):
            raw_bytes = body.encode("utf-8")
        elif isinstance(body, dict):
            raw_bytes = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        else:
            return CallbackResult(status=400, body={"ok": False, "error": "unsupported callback body type"})

        if not self._verify_callback_hmac(headers, raw_bytes):
            return CallbackResult(status=401, body={"ok": False, "error": "unauthorized"})

        if isinstance(body, dict):
            payload_obj: Any = body
        else:
            try:
                payload_obj = json.loads(raw_bytes.decode("utf-8"))
            except Exception as e:
                return CallbackResult(status=400, body={"ok": False, "error": f"invalid JSON: {e}"})

        if not isinstance(payload_obj, dict):
            return CallbackResult(status=400, body={"ok": False, "error": "callback payload must be a JSON object"})

        raw_kind = payload_obj.get("kind")
        norm_kind = str(raw_kind).strip().lower() if raw_kind is not None else ""

        if norm_kind == "binding":
            tid = str(payload_obj.get("turn_id") or "").strip()
            return CallbackResult(
                status=200,
                kind="binding",
                turn_id=tid,
                body={
                    "ok": True,
                    "kind": "binding",
                    "acknowledged": True,
                },
            )

        if norm_kind and norm_kind != "reply":
            return CallbackResult(
                status=400,
                kind=norm_kind,
                body={"ok": False, "error": f"unsupported callback kind: {raw_kind!r}"},
            )

        st_val = str(payload_obj.get("status") or "").strip()
        code_val = str(payload_obj.get("code") or "").strip()
        err_val = payload_obj.get("error")
        err_code = err_val.get("code") if isinstance(err_val, dict) else (err_val if isinstance(err_val, str) else "")
        if st_val == "EXT_NO_REPLY" or st_val.lower() == "no_reply" or code_val == "EXT_NO_REPLY" or str(err_code).strip() == "EXT_NO_REPLY":
            tid_raw = payload_obj.get("turn_id")
            if not isinstance(tid_raw, str) or not tid_raw.strip():
                return CallbackResult(status=400, kind="reply", body={"ok": False, "error": "missing required turn_id"})
            turn_id = tid_raw.strip()
            existing = active_store.get(turn_id)
            if existing is None:
                return CallbackResult(
                    status=404,
                    kind="reply",
                    turn_id=turn_id,
                    body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id},
                )
            active_store.fail(turn_id, "EXT_NO_REPLY")
            return CallbackResult(
                status=200,
                kind="reply",
                turn_id=turn_id,
                body={"ok": True, "kind": "reply", "turn_id": turn_id, "status": "failed", "error": "EXT_NO_REPLY"},
            )

        try:
            turn_id, reply = _extract_reply_payload(
                payload_obj,
                expected_turn_id=None,
            )
        except TurnContractError as e:
            return CallbackResult(status=400, kind="reply", body={"ok": False, "error": f"invalid contract: {e}"})

        if not turn_id:
            return CallbackResult(status=400, kind="reply", body={"ok": False, "error": "missing required turn_id"})

        existing = active_store.get(turn_id)
        if existing is None:
            return CallbackResult(
                status=404,
                kind="reply",
                turn_id=turn_id,
                body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id},
            )

        was_completed = existing.status == "completed" and existing.reply is not None
        rec = active_store.complete(turn_id, reply)
        if rec is None:
            return CallbackResult(
                status=404,
                kind="reply",
                turn_id=turn_id,
                body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id},
            )

        return CallbackResult(
            status=200,
            kind="reply",
            turn_id=turn_id,
            duplicate=was_completed,
            late_reply=rec.late_reply,
            body={
                "ok": True,
                "kind": "reply",
                "turn_id": turn_id,
                "status": rec.status,
                "duplicate": was_completed,
                "late_reply": rec.late_reply,
            },
        )

    def probe(self) -> tuple[bool, str | None]:
        """Verify local auth key/token and optional callback secret readiness without network I/O."""
        try:
            _validate_http_url(self.ingress_url, "ingress_url")
            if self.auth_mode == "ed25519":
                self._ed25519_signer.validate_ready()
            else:
                self._bearer_token_reader.load()
            if self._callback_secret_reader is not None:
                self._callback_secret_reader.load()
            return True, None
        except Exception as e:
            return False, str(e)


__all__ = [
    "CANONICAL_COMMAND_KINDS",
    "CallbackResult",
    "CmsaiHookAgent",
    "CmsaiHookError",
    "DEFAULT_AUTH_MODE",
    "DEFAULT_CLIENT_ID",
    "DEFAULT_CMSGW_TOKEN_FILE",
    "DEFAULT_ED25519_KEY_FILE",
    "DEFAULT_INGRESS_PATH_TEMPLATE",
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_POLL_URL_TEMPLATE",
    "DEFAULT_TIMEOUT_S",
    "FORBIDDEN_OVERRIDE_FIELDS",
    "MAX_WAIT_MS",
]

