"""Pluggable Vertex AI generateContent transport facade (A32, D-7, D-13, cmsgw Wave 1A)."""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from typing import Any, Callable
import urllib.parse

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.providers.vertex_auth import Ed25519KeySigner, build_ed25519_signing_string, sign_ext_ed25519_headers
from baoserver.providers.vertex_errors import (
    DEFAULT_AUTH_MODE,
    DEFAULT_CLIENT_ID,
    DEFAULT_ED25519_KEY_FILE,
    PINNED_GCP_PROJECT,
    VertexTransportError,
)
from baoserver.providers.vertex_http import (
    ALLOWED_AUTH_MODES,
    ALLOWED_LOCATIONS,
    DEFAULT_CMSGW_TOKEN_FILE,
    DEFAULT_ENDPOINT_TEMPLATE,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_TIMEOUT_S,
    FORBIDDEN_MODELS,
    HttpPostFn,
    MIN_MAX_RESPONSE_BYTES,
    SUPPORTED_MODELS,
    _RESERVED_HEADER_NAMES,
    _b64url,
    _default_http_post,
    _headers_to_dict,
    _parse_retry_after,
    _read_bounded_stream,
    _validate_base_url,
    _validate_client_id,
    _validate_location,
    _validate_model,
    build_vertex_generate_content_url,
    is_gemini3_model,
    resolve_vertex_location,
)


class VertexGenerateContentClient:
    """Pluggable Vertex `generateContent` HTTP transport (cmsgw Wave 1A / Ed25519)."""

    pinned_project: str = PINNED_GCP_PROJECT

    def __init__(
        self, *, mode: str = "cmsgw_relay", base_url: str = "", endpoint_template: str = DEFAULT_ENDPOINT_TEMPLATE,
        client_id: str = DEFAULT_CLIENT_ID, auth_mode: str = DEFAULT_AUTH_MODE,
        ed25519_key_file: str = DEFAULT_ED25519_KEY_FILE, ed25519_private_key_pem: str = "",
        token_file: str = DEFAULT_CMSGW_TOKEN_FILE, bearer_token: str = "", account_mode: str = "pinned",
        pinned_account_id: str = "", strict_project_pin: bool = True, project: str = PINNED_GCP_PROJECT,
        location: str = "global", model: str = "gemini-3-flash-preview", timeout_s: float = DEFAULT_TIMEOUT_S,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES, headers: dict[str, str] | None = None,
        strict_model_check: bool = True, http_post: HttpPostFn | None = None,
        clock: Callable[[], float] | None = None, nonce_fn: Callable[[], str] | None = None,
    ) -> None:
        if (norm_mode := (mode or "").strip()) != "cmsgw_relay":
            raise VertexTransportError("unsupported_mode", f"unsupported Vertex transport mode {mode!r}; expected 'cmsgw_relay'", mode=norm_mode)
        eff_project = (project or "").strip()
        if strict_project_pin and eff_project != PINNED_GCP_PROJECT:
            raise VertexTransportError("project_not_pinned", f"GCP project must remain pinned to {PINNED_GCP_PROJECT!r} per D-13 (got {eff_project!r})", mode=norm_mode, project=eff_project)
        if (norm_auth := (auth_mode or "").strip().lower()) not in ALLOWED_AUTH_MODES:
            raise VertexTransportError("invalid_config", f"unsupported auth_mode {auth_mode!r}; expected one of {ALLOWED_AUTH_MODES}", mode=norm_mode)

        self.mode, self.base_url = norm_mode, _validate_base_url(base_url)
        if not (tpl := (endpoint_template or DEFAULT_ENDPOINT_TEMPLATE).strip()):
            raise VertexTransportError("invalid_config", "endpoint_template must not be empty", mode=norm_mode)
        self.endpoint_template, self.client_id, self.auth_mode = tpl, _validate_client_id(client_id), norm_auth
        self.ed25519_private_key_pem = (ed25519_private_key_pem or "").strip()
        self.ed25519_key_file = (ed25519_key_file or "").strip() or ("" if self.ed25519_private_key_pem else DEFAULT_ED25519_KEY_FILE)
        self._inline_bearer_token = (bearer_token or "").strip()
        self.token_file = (token_file or "").strip() or ("" if self._inline_bearer_token else DEFAULT_CMSGW_TOKEN_FILE)
        self.account_mode = (account_mode or "pinned").strip().lower() or "pinned"
        self.pinned_account_id = (pinned_account_id or "").strip()
        self.project = eff_project if not strict_project_pin else PINNED_GCP_PROJECT
        self.strict_model_check = bool(strict_model_check)
        self.location, self.model = _validate_location(location), _validate_model(model, strict_model_check=self.strict_model_check)
        if float(timeout_s) <= 0:
            raise VertexTransportError("invalid_config", f"timeout_s must be > 0, got {timeout_s}", mode=norm_mode)
        self.timeout_s = float(timeout_s)
        if (cap := int(max_response_bytes)) < MIN_MAX_RESPONSE_BYTES:
            raise VertexTransportError("invalid_config", f"max_response_bytes must be >= {MIN_MAX_RESPONSE_BYTES} (16 MiB), got {cap}", mode=norm_mode)
        self.max_response_bytes = cap
        self.default_headers: dict[str, str] = {
            str(k).strip(): str(v) for k, v in (headers or {}).items()
            if str(k).strip() and str(k).strip().lower() not in _RESERVED_HEADER_NAMES
        }
        self._http_post = http_post or _default_http_post
        self._clock = clock or time.time
        self._nonce_fn = nonce_fn or (lambda: secrets.token_urlsafe(18))
        self._auth_lock, self._cached_token, self._cached_token_stat = threading.Lock(), None, None
        self._ed25519_signer = Ed25519KeySigner(self.ed25519_key_file, mode=self.mode, inline_pem=self.ed25519_private_key_pem)

    def endpoint_url(self, *, location: str | None = None, model: str | None = None) -> str:
        eff_model = _validate_model(model if model is not None else self.model, strict_model_check=self.strict_model_check)
        raw_loc = _validate_location(location if location is not None else self.location)
        eff_loc = _validate_location(resolve_vertex_location(eff_model, raw_loc, default_location=self.location))
        try:
            url = self.endpoint_template.format(base_url=self.base_url, client_id=self.client_id, project=self.project or self.pinned_project, location=eff_loc, model=eff_model)
        except KeyError as e:
            raise VertexTransportError("invalid_config", f"endpoint_template has unknown placeholder {e}", mode=self.mode, location=eff_loc, model=eff_model) from e
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise VertexTransportError("invalid_config", f"resolved endpoint URL is invalid: {url!r}", mode=self.mode, location=eff_loc, model=eff_model)
        return url

    def _load_bearer_token(self) -> str:
        if self._inline_bearer_token:
            return self._inline_bearer_token
        with self._auth_lock:
            try:
                check_secret_file(self.token_file, required=True)
            except SecretPermissionError as e:
                self._cached_token = self._cached_token_stat = None
                raise VertexTransportError("token_permission", str(e), mode=self.mode) from e
            except ConfigError as e:
                self._cached_token = self._cached_token_stat = None
                raise VertexTransportError("token_missing", str(e), mode=self.mode) from e
            try:
                st = os.stat(self.token_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_token_stat == sig:
                    return self._cached_token
                with open(self.token_file, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as e:
                self._cached_token = self._cached_token_stat = None
                raise VertexTransportError("token_read_error", f"failed to read token file {self.token_file}: {e}", mode=self.mode) from e
            if not token or any(ch in token for ch in ("\r", "\n")):
                self._cached_token = self._cached_token_stat = None
                raise VertexTransportError("token_invalid", f"token file is empty or multi-line: {self.token_file}", mode=self.mode)
            self._cached_token, self._cached_token_stat = token, sig
            return token

    def _sign_ed25519(self, signing_bytes: bytes) -> bytes:
        return self._ed25519_signer.sign_bytes(signing_bytes)

    def probe(self) -> tuple[bool, str | None]:
        """Verify local transport configuration and auth key/token readiness without network I/O."""
        try:
            self.endpoint_url()
            self._ed25519_signer.validate_ready() if self.auth_mode == "ed25519" else self._load_bearer_token()
            return True, None
        except Exception as e:
            return False, str(e)

    def generate_content(
        self, payload: dict[str, Any], *, location: str | None = None, model: str | None = None,
        timeout_s: float | None = None, headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise VertexTransportError("invalid_payload", f"generateContent payload must be a dict, got {type(payload).__name__}", mode=self.mode)
        eff_model = _validate_model(model if model is not None else self.model, strict_model_check=self.strict_model_check)
        eff_loc = _validate_location(resolve_vertex_location(eff_model, _validate_location(location if location is not None else self.location), default_location=self.location))
        eff_timeout = self.timeout_s if timeout_s is None else float(timeout_s)
        if eff_timeout <= 0:
            raise VertexTransportError("invalid_config", f"timeout_s must be > 0, got {eff_timeout}", mode=self.mode, location=eff_loc, model=eff_model)
        url = self.endpoint_url(location=eff_loc, model=eff_model)
        url_path = urllib.parse.urlsplit(url).path or "/"
        try:
            body = json.dumps({"model": eff_model, "location": eff_loc, "body": payload}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise VertexTransportError("invalid_payload", f"failed to serialize generateContent envelope as JSON: {e}", mode=self.mode, location=eff_loc, model=eff_model) from e

        req_headers: dict[str, str] = {k: v for k, v in self.default_headers.items() if k.lower() not in _RESERVED_HEADER_NAMES}
        for k, v in (headers or {}).items():
            if (key := str(k).strip()) and key.lower() not in _RESERVED_HEADER_NAMES:
                req_headers[key] = str(v)
        req_headers["Content-Type"] = "application/json; charset=utf-8"
        req_headers.setdefault("Accept", "application/json")
        if self.account_mode == "gemini_cli_pool":
            req_headers.setdefault("X-Ext-Account-Mode", "gemini_cli_pool")
        elif self.pinned_account_id:
            req_headers.setdefault("X-Ext-Account", self.pinned_account_id)

        bearer_token: str | None = None
        if self.auth_mode == "ed25519":
            ts, nonce = str(int(self._clock())), str(self._nonce_fn()).strip()
            if not nonce or any(ch in nonce for ch in ("\r", "\n")):
                raise VertexTransportError("auth_sign_error", "generated nonce is invalid", mode=self.mode, location=eff_loc, model=eff_model)
            sig_bytes = self._sign_ed25519(build_ed25519_signing_string("POST", url_path, ts, nonce, body))
            req_headers.update({"X-Ext-Client": self.client_id, "X-Ext-Ts": ts, "X-Ext-Nonce": nonce, "X-Ext-Sig": _b64url(sig_bytes)})
        else:
            bearer_token = self._load_bearer_token()
            req_headers["Authorization"] = f"Bearer {bearer_token}"

        try:
            post_res = self._http_post(url, body, req_headers, eff_timeout, self.max_response_bytes)
        except VertexTransportError as e:
            e.mode, e.location, e.model = e.mode or self.mode, e.location or eff_loc, e.model or eff_model
            raise
        if isinstance(post_res, tuple) and len(post_res) == 3:
            status, raw, resp_headers = post_res
        elif isinstance(post_res, tuple) and len(post_res) == 2:
            status, raw, resp_headers = post_res[0], post_res[1], {}
        else:
            raise VertexTransportError("bad_payload", f"unexpected http_post return type: {type(post_res).__name__}", mode=self.mode, location=eff_loc, model=eff_model)
        if len(raw) > self.max_response_bytes:
            raise VertexTransportError("response_too_large", f"Vertex response exceeded max_response_bytes ({self.max_response_bytes} bytes)", mode=self.mode, location=eff_loc, model=eff_model)
        if status != 200:
            detail = raw.decode("utf-8", "replace")[:240]
            if bearer_token and bearer_token in detail:
                detail = detail.replace(bearer_token, "<REDACTED>")
            retry_after = _parse_retry_after(_headers_to_dict(resp_headers), now_epoch=self._clock()) if status == 429 else None
            raise VertexTransportError(f"http_{status}", f"Vertex generateContent failed HTTP {status}: {detail}", http_status=status, retry_after=retry_after, mode=self.mode, location=eff_loc, model=eff_model)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise VertexTransportError("bad_payload", f"Vertex generateContent response is not valid JSON: {e}", http_status=status, mode=self.mode, location=eff_loc, model=eff_model) from e
        if not isinstance(decoded, dict):
            raise VertexTransportError("bad_payload", f"Vertex generateContent response must be a JSON object, got {type(decoded).__name__}", http_status=status, mode=self.mode, location=eff_loc, model=eff_model)
        return decoded

    def __repr__(self) -> str:
        return f"VertexGenerateContentClient(mode={self.mode!r}, auth_mode={self.auth_mode!r}, client_id={self.client_id!r}, project={self.pinned_project!r}, location={self.location!r}, model={self.model!r}, timeout_s={self.timeout_s!r})"


__all__ = [
    "ALLOWED_AUTH_MODES", "ALLOWED_LOCATIONS", "DEFAULT_AUTH_MODE", "DEFAULT_CLIENT_ID",
    "DEFAULT_CMSGW_TOKEN_FILE", "DEFAULT_ED25519_KEY_FILE", "DEFAULT_ENDPOINT_TEMPLATE",
    "DEFAULT_MAX_RESPONSE_BYTES", "DEFAULT_TIMEOUT_S", "Ed25519KeySigner", "FORBIDDEN_MODELS",
    "MIN_MAX_RESPONSE_BYTES", "PINNED_GCP_PROJECT", "SUPPORTED_MODELS", "VertexGenerateContentClient",
    "VertexTransportError", "build_ed25519_signing_string", "build_vertex_generate_content_url",
    "is_gemini3_model", "resolve_vertex_location", "sign_ext_ed25519_headers",
]
