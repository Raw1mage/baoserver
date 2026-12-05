"""cmsai_hook agent adapter facade: cmsgw Wave 1B Mode B External Agent Binding (A41)."""
from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.agent.base import BaseAgent
from baoserver.agent.cmsai_auth import (
    ALLOWED_AUTH_MODES,
    CmsaiHookError,
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ED25519_KEY_FILE,
    Ed25519KeySigner,
    RESERVED_OUTBOUND_HEADERS,
    SecretTokenReader,
    build_outbound_headers,
    verify_callback_hmac,
)
from baoserver.agent.cmsai_normalize import (
    CANONICAL_COMMAND_KINDS,
    CallbackResult,
    FORBIDDEN_OVERRIDE_FIELDS,
    MAX_WAIT_MS,
    assert_no_forbidden_fields,
    parse_async_ack,
    parse_sync_reply,
    process_callback_payload,
    validate_wait_ms,
)
from baoserver.agent.cmsai_transport import (
    DEFAULT_INGRESS_PATH_TEMPLATE,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_POLL_INTERVAL_S,
    DEFAULT_POLL_URL_TEMPLATE,
    DEFAULT_TIMEOUT_S,
    HttpRequestFn,
    await_async_turn,
    build_poll_url,
    default_http_request,
    invoke_http,
    make_http_error,
    parse_poll_response,
    validate_client_id,
    validate_http_url,
)
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore


def _resolve_ingress_urls(
    *, client_id: str, base_url: str, ingress_url: str, ingress_path_template: str
) -> tuple[str, str]:
    raw_ingress, raw_base = (ingress_url or "").strip(), (base_url or "").strip()
    if raw_ingress:
        if "{client_id}" in raw_ingress:
            raw_ingress = raw_ingress.format(client_id=client_id)
        eff_ingress = validate_http_url(raw_ingress, "ingress_url")
        if raw_base:
            return validate_http_url(raw_base, "base_url").rstrip("/"), eff_ingress
        parts = urllib.parse.urlsplit(eff_ingress)
        return f"{parts.scheme}://{parts.netloc}", eff_ingress
    if raw_base:
        eff_base = validate_http_url(raw_base, "base_url").rstrip("/")
        tpl = (ingress_path_template or DEFAULT_INGRESS_PATH_TEMPLATE).strip()
        if not tpl:
            raise CmsaiHookError("invalid_config", "ingress_path_template must not be empty")
        if not tpl.startswith("/"):
            tpl = "/" + tpl
        try:
            path = tpl.format(client_id=client_id)
        except KeyError as e:
            raise CmsaiHookError("invalid_config", f"ingress_path_template has unknown placeholder {e}") from e
        return eff_base, validate_http_url(f"{eff_base}{path}", "ingress_url")
    raise CmsaiHookError("invalid_config", "either base_url or ingress_url must be provided")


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
        self.client_id = validate_client_id(client_id)
        norm_auth = (auth_mode or "").strip().lower()
        if norm_auth not in ALLOWED_AUTH_MODES:
            raise CmsaiHookError("invalid_config", f"unsupported auth_mode {auth_mode!r}; expected one of {ALLOWED_AUTH_MODES}")
        self.auth_mode = norm_auth
        self.base_url, self.ingress_url = _resolve_ingress_urls(
            client_id=self.client_id, base_url=base_url, ingress_url=ingress_url, ingress_path_template=ingress_path_template
        )
        self.ed25519_key_file = (ed25519_key_file or "").strip() or DEFAULT_ED25519_KEY_FILE
        self.token_file = (token_file or "").strip() or DEFAULT_CMSGW_TOKEN_FILE

        if callback_secret_file is not None and callback_token_file is not None and callback_secret_file.strip() != callback_token_file.strip():
            raise CmsaiHookError("invalid_config", "callback_secret_file and callback_token_file must match if both are supplied")
        cb_raw = callback_secret_file if callback_secret_file is not None else (callback_token_file or "")
        self.callback_secret_file = cb_raw.strip() or None
        self.reply_to = validate_http_url(reply_to, "reply_to") if (reply_to or "").strip() else ""
        if wait_ms is not None and sync_wait_ms is not None and wait_ms != sync_wait_ms:
            raise CmsaiHookError("invalid_config", "wait_ms and sync_wait_ms must match if both are supplied")
        self.wait_ms = validate_wait_ms(wait_ms if wait_ms is not None else sync_wait_ms)
        self.sync_wait_ms = self.wait_ms
        self.poll_url_template = (poll_url_template or "").strip()
        self.enable_polling = bool(self.poll_url_template) if enable_polling is None else bool(enable_polling)
        if float(poll_interval_s) <= 0:
            raise CmsaiHookError("invalid_config", f"poll_interval_s must be > 0, got {poll_interval_s!r}")
        if float(timeout_s) <= 0:
            raise CmsaiHookError("invalid_config", f"timeout_s must be > 0, got {timeout_s!r}")
        if int(max_response_bytes) < 1024:
            raise CmsaiHookError("invalid_config", f"max_response_bytes must be >= 1024, got {max_response_bytes!r}")
        self.poll_interval_s, self.timeout_s, self.max_response_bytes = float(poll_interval_s), float(timeout_s), int(max_response_bytes)

        self.default_headers: dict[str, str] = {}
        for k, v in (headers or {}).items():
            key = str(k).strip()
            if key and key.lower() not in RESERVED_OUTBOUND_HEADERS:
                self.default_headers[key] = str(v)

        self.store = store if store is not None else TurnStore()
        self._http_request = http_request or default_http_request
        self._clock = clock or time.monotonic
        self._epoch_clock = epoch_clock or time.time
        self._nonce_fn = nonce_fn or (lambda: secrets.token_urlsafe(18))
        self._ed25519_signer = Ed25519KeySigner(self.ed25519_key_file, mode="cmsai_hook")
        self._bearer_token_reader = SecretTokenReader(self.token_file, "token")
        self._callback_secret_reader = (
            SecretTokenReader(self.callback_secret_file, "callback_secret", error_prefix="callback_secret")
            if self.callback_secret_file else None
        )

    def _outbound_headers(
        self, method: str, url: str, raw_body: bytes, *, include_content_type: bool
    ) -> tuple[dict[str, str], tuple[str, ...]]:
        return build_outbound_headers(
            default_headers=self.default_headers, auth_mode=self.auth_mode, client_id=self.client_id,
            ed25519_key_file=self.ed25519_key_file, ed25519_signer=self._ed25519_signer,
            bearer_token_reader=self._bearer_token_reader, epoch_clock=self._epoch_clock, nonce_fn=self._nonce_fn,
            method=method, url=url, raw_body=raw_body, include_content_type=include_content_type,
        )

    def build_request_payload(
        self, request: TurnRequest, *, wait_ms: int | None = None, extra_fields: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Build Wave 1B flat JSON body (`ext_type = bao`) and reject forbidden override fields."""
        eff_wait = validate_wait_ms(wait_ms if wait_ms is not None else self.wait_ms)
        payload = request.to_dict()
        if eff_wait is not None:
            payload["wait_ms"] = eff_wait
        if self.reply_to:
            payload["reply_to"] = self.reply_to
        for k, v in (extra_fields or {}).items():
            payload[str(k)] = v
        assert_no_forbidden_fields(payload)
        return payload

    def _send_ingress(
        self, request: TurnRequest, *, wait_ms: int | None = None, extra_fields: Mapping[str, Any] | None = None
    ) -> tuple[int, bytes, dict[str, str], tuple[str, ...]]:
        payload = self.build_request_payload(request, wait_ms=wait_ms, extra_fields=extra_fields)
        assert_no_forbidden_fields(payload)
        raw_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers, redact = self._outbound_headers("POST", self.ingress_url, raw_body, include_content_type=True)
        status, raw, resp_headers = invoke_http(
            self._http_request, "POST", self.ingress_url, raw_body, headers,
            timeout_s=self.timeout_s, max_response_bytes=self.max_response_bytes,
        )
        return status, raw, resp_headers, redact

    def _poll_once(self, turn_id: str, poll_url: str) -> tuple[str, TurnReply | None, str, str | None]:
        headers, redact = self._outbound_headers("GET", poll_url, b"", include_content_type=False)
        status, raw, resp_headers = invoke_http(
            self._http_request, "GET", poll_url, None, headers,
            timeout_s=self.timeout_s, max_response_bytes=self.max_response_bytes,
        )
        return parse_poll_response(turn_id, status, raw, resp_headers, redact, now_epoch=self._epoch_clock())

    def _await_async(self, request: TurnRequest, active_store: TurnStore, *, poll_url_override: str | None = None) -> TurnReply:
        poll_url = (
            build_poll_url(
                base_url=self.base_url, client_id=self.client_id,
                poll_url_template=self.poll_url_template, turn_id=request.turn_id, poll_url_override=poll_url_override,
            ) if self.enable_polling else None
        )
        return await_async_turn(
            request=request, active_store=active_store, enable_polling=self.enable_polling,
            poll_interval_s=self.poll_interval_s, clock=self._clock, poll_url=poll_url, poll_once_fn=self._poll_once,
        )

    def handle(
        self, request: TurnRequest, *, store: TurnStore | None = None, wait_ms: int | None = None, extra_fields: Mapping[str, Any] | None = None
    ) -> TurnReply:
        """Execute a TurnRequest against cmsgw Wave 1B Mode B synchronously or via 202 + TurnStore."""
        active_store = store if store is not None else self.store
        if active_store.get(request.turn_id) is None:
            active_store.create_pending(request, adapter=self.name)
        try:
            status, raw, resp_headers, redact = self._send_ingress(request, wait_ms=wait_ms, extra_fields=extra_fields)
        except CmsaiHookError as exc:
            active_store.fail(request.turn_id, str(exc))
            raise
        except Exception as exc:
            err = CmsaiHookError("transport_error", f"{type(exc).__name__}: {exc}")
            active_store.fail(request.turn_id, str(err))
            raise err from exc

        if status == 200:
            try:
                reply = parse_sync_reply(raw, status=status, redact=redact, turn_id=request.turn_id)
            except CmsaiHookError as exc:
                active_store.fail(request.turn_id, str(exc))
                raise
            active_store.complete(request.turn_id, reply)
            return reply
        if status == 202:
            try:
                poll_url_override = parse_async_ack(raw, status=status, redact=redact, expected_turn_id=request.turn_id)
                return self._await_async(request, active_store, poll_url_override=poll_url_override)
            except CmsaiHookError as exc:
                if exc.code != "deadline_exceeded":
                    active_store.fail(request.turn_id, str(exc))
                raise
        err = make_http_error(status, raw, resp_headers, redact, now_epoch=self._epoch_clock(), context="ingress")
        active_store.fail(request.turn_id, str(err))
        raise err

    def submit(
        self, request: TurnRequest, store: TurnStore, *, wait_ms: int | None = None, extra_fields: Mapping[str, Any] | None = None
    ) -> str:
        """Create a pending turn in `store` and dispatch ingress asynchronously."""
        if store.get(request.turn_id) is None:
            store.create_pending(request, adapter=self.name)

        def _run() -> None:
            try:
                status, raw, resp_headers, redact = self._send_ingress(request, wait_ms=wait_ms, extra_fields=extra_fields)
                if status == 200:
                    store.complete(request.turn_id, parse_sync_reply(raw, status=status, redact=redact, turn_id=request.turn_id))
                    return
                if status == 202:
                    poll_url_override = parse_async_ack(raw, status=status, redact=redact, expected_turn_id=request.turn_id)
                    if self.enable_polling:
                        self._await_async(request, store, poll_url_override=poll_url_override)
                    return
                store.fail(request.turn_id, str(make_http_error(status, raw, resp_headers, redact, now_epoch=self._epoch_clock(), context="ingress")))
            except CmsaiHookError as exc:
                if exc.code != "deadline_exceeded":
                    store.fail(request.turn_id, str(exc))
            except Exception as exc:
                store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")

        threading.Thread(target=_run, name=f"baoserver-agent-{self.name}-{request.turn_id[:8]}", daemon=True).start()
        return request.turn_id

    def handle_callback(
        self, headers: Mapping[str, str] | None, body: bytes | bytearray | str | dict[str, Any], store: TurnStore | None = None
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

        if not verify_callback_hmac(self._callback_secret_reader, headers, raw_bytes):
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
        return process_callback_payload(payload_obj, active_store)

    def probe(self) -> tuple[bool, str | None]:
        """Verify local auth key/token and optional callback secret readiness without network I/O."""
        try:
            validate_http_url(self.ingress_url, "ingress_url")
            self._ed25519_signer.validate_ready() if self.auth_mode == "ed25519" else self._bearer_token_reader.load()
            if self._callback_secret_reader is not None:
                self._callback_secret_reader.load()
            return True, None
        except Exception as e:
            return False, str(e)


__all__ = [
    "CANONICAL_COMMAND_KINDS", "CallbackResult", "CmsaiHookAgent", "CmsaiHookError",
    "DEFAULT_AUTH_MODE", "DEFAULT_CLIENT_ID", "DEFAULT_CMSGW_TOKEN_FILE", "DEFAULT_ED25519_KEY_FILE",
    "DEFAULT_INGRESS_PATH_TEMPLATE", "DEFAULT_MAX_RESPONSE_BYTES", "DEFAULT_POLL_INTERVAL_S",
    "DEFAULT_POLL_URL_TEMPLATE", "DEFAULT_TIMEOUT_S", "FORBIDDEN_OVERRIDE_FIELDS", "MAX_WAIT_MS",
]
