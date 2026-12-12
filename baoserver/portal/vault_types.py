"""Validation helpers and slot dataclasses for multi-slot AES-256-GCM vault (A3)."""
from __future__ import annotations

import ipaddress
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable
import urllib.parse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from baoserver.portal.db import PortalValidationError

ALLOWED_PROVIDER_KINDS: tuple[str, ...] = (
    "vertex_oauth",
    "gemini_ai_studio",
    "openai",
    "openai_compat",
    "cmsgw_relay",
    "gcp_vertex",
)
ALLOWED_BYOK_PROVIDERS: tuple[str, ...] = ALLOWED_PROVIDER_KINDS
ALLOWED_ACCOUNT_MODES: tuple[str, ...] = ("pinned", "gemini_cli_pool", "n/a")

_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")
_CRED_MODEL_RX = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_PROJECT_ID_RX = re.compile(r"^[A-Za-z0-9.:_-]{1,128}$")
_CLIENT_ID_RX = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "169.254.169.254",
        "fd00:ec2::254",
        "metadata.google.internal",
        "metadata.goog",
    }
)


def default_vendor_base_url(provider_id: str) -> str:
    pid = (provider_id or "").strip().lower()
    if pid == "gemini_ai_studio":
        return "https://generativelanguage.googleapis.com"
    if pid == "openai":
        return "https://api.openai.com/v1"
    return ""


def redact_secret(text: str, secret: str) -> str:
    msg = str(text or "")
    sec = (secret or "").strip()
    if sec and sec in msg:
        msg = msg.replace(sec, "<REDACTED>")
    return msg


def mask_api_key(secret: str) -> str:
    """Return a non-reversible masked hint prefix/last-4 representation for UI display."""
    s = (secret or "").strip()
    if len(s) >= 10:
        return f"{s[:4]}...{s[-4:]}"
    if len(s) >= 5:
        return f"{s[:2]}...{s[-2:]}"
    return "****"


def _is_blocked_metadata_host(raw_host: str) -> bool:
    host = (raw_host or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host in _BLOCKED_METADATA_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if str(ip).lower() in _BLOCKED_METADATA_HOSTS:
        return True
    if isinstance(ip, ipaddress.IPv4Address) and ip.is_link_local:
        return True
    return False


def _validate_base_url(provider_id: str, raw_url: str) -> str:
    clean = (raw_url or "").strip().rstrip("/")
    if not clean:
        if provider_id in ("openai_compat", "cmsgw_relay"):
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"base_url is required for {provider_id}")
        return ""
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url must be a valid http:// or https:// URL")
    if parsed.username or parsed.password:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "base_url must not embed credentials")
    if _is_blocked_metadata_host(parsed.hostname or ""):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "base_url targets a blocked metadata or invalid host",
        )
    return clean


def _validate_label(raw_label: str) -> str:
    if raw_label is None:
        return ""
    if not isinstance(raw_label, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "label must be a string")
    clean = _CONTROL_CHARS_RX.sub("", raw_label).strip()
    if len(clean) > 64:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "label must be <= 64 characters")
    return clean


def _validate_default_model(raw_model: str) -> str:
    if raw_model is None:
        return ""
    if not isinstance(raw_model, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "default_model must be a string")
    clean = raw_model.strip()
    if not clean:
        return ""
    if not _CRED_MODEL_RX.match(clean):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "default_model must be <= 128 valid characters [A-Za-z0-9._:/-]",
        )
    return clean


def _validate_api_key(raw_key: str) -> str:
    if not isinstance(raw_key, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "api_key must be a string")
    clean = raw_key.strip()
    if len(clean) < 8 or len(clean) > 512 or any(ch in clean for ch in ("\r", "\n")):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "api_key must be 8..512 single-line characters")
    return clean


def _validate_client_id_value(raw_cid: str) -> str:
    clean = _CONTROL_CHARS_RX.sub("", (raw_cid or "")).strip()
    if not _CLIENT_ID_RX.match(clean):
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "client_id must be 1..64 characters [A-Za-z0-9._-]",
        )
    return clean


def _validate_ed25519_pem_value(raw_pem: str) -> str:
    if not isinstance(raw_pem, str):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "ed25519_private_key_pem must be a string")
    clean = raw_pem.strip()
    if not clean or len(clean) > 8192:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "ed25519_private_key_pem must be non-empty <= 8192 bytes")
    try:
        key_obj = serialization.load_pem_private_key(clean.encode("utf-8"), password=None)
    except Exception as exc:
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            f"invalid Ed25519 PEM private key: {type(exc).__name__}",
        ) from exc
    if not isinstance(key_obj, Ed25519PrivateKey):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "PEM key must be an Ed25519 private key")
    return clean


def _validate_sa_json_value(raw_sa: str) -> tuple[str, dict[str, Any]]:
    if not isinstance(raw_sa, str) or not raw_sa.strip():
        raise PortalValidationError("PORTAL_INVALID_INPUT", "sa_json is required for gcp_vertex")
    if len(raw_sa) > 65536:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "sa_json exceeds 64 KiB limit")
    try:
        parsed = json.loads(raw_sa)
    except Exception as exc:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"sa_json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict) or not str(parsed.get("client_email") or "").strip() or not str(parsed.get("private_key") or "").strip():
        raise PortalValidationError(
            "PORTAL_INVALID_INPUT",
            "sa_json must contain client_email and private_key",
        )
    return json.dumps(parsed, ensure_ascii=False), parsed


def validate_provider_kind(provider_id: str) -> str:
    clean = (provider_id or "").strip().lower()
    if clean not in ALLOWED_PROVIDER_KINDS:
        raise PortalValidationError(
            "PORTAL_INVALID_PROVIDER",
            f"unsupported credential provider_kind {provider_id!r}; allowed: {ALLOWED_PROVIDER_KINDS}",
        )
    return clean


def build_validated_slot_parts(
    *,
    provider_kind: str,
    label: str,
    base_url: str = "",
    default_model: str = "",
    account_mode: str | None = None,
    api_key: str = "",
    client_id: str = "",
    auth_mode: str = "ed25519",
    ed25519_private_key_pem: str = "",
    bearer_token: str = "",
    pinned_account_id: str = "",
    gcp_project: str = "",
    gcp_location: str = "",
    sa_json: str = "",
    refresh_token: str = "",
    access_token: str = "",
    access_token_expires_at: int = 0,
    token_uri: str = "https://oauth2.googleapis.com/token",
    scopes: list[str] | tuple[str, ...] = (),
    google_email: str = "",
    google_sub: str = "",
) -> dict[str, Any]:
    clean_kind = validate_provider_kind(provider_kind)
    clean_label = _validate_label(label) or clean_kind
    clean_url = _validate_base_url(clean_kind, base_url)
    clean_model = _validate_default_model(default_model)

    if clean_kind == "cmsgw_relay":
        clean_cid = _validate_client_id_value(client_id)
        norm_auth = (auth_mode or "ed25519").strip().lower()
        if norm_auth not in ("ed25519", "bearer"):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "auth_mode must be 'ed25519' or 'bearer'")
        norm_acc_mode = (account_mode or "pinned").strip().lower()
        if norm_acc_mode not in ("pinned", "gemini_cli_pool"):
            raise PortalValidationError(
                "PORTAL_INVALID_INPUT",
                "account_mode for cmsgw_relay must be 'pinned' or 'gemini_cli_pool'",
            )
        clean_pinned = _CONTROL_CHARS_RX.sub("", (pinned_account_id or "")).strip()
        if norm_acc_mode == "pinned" and not clean_pinned:
            raise PortalValidationError(
                "PORTAL_INVALID_INPUT",
                "pinned_account_id is required when account_mode='pinned'",
            )
        clean_proj = _CONTROL_CHARS_RX.sub("", (gcp_project or "")).strip()
        clean_loc = _CONTROL_CHARS_RX.sub("", (gcp_location or "")).strip() or "us-central1"
        clean_pem = ""
        clean_bearer = ""
        if norm_auth == "ed25519":
            clean_pem = _validate_ed25519_pem_value(ed25519_private_key_pem)
            masked = f"ed25519:{clean_cid}"
        else:
            clean_bearer = _validate_api_key(bearer_token or api_key)
            masked = mask_api_key(clean_bearer)
        secret_payload = {
            "_v7": 1,
            "client_id": clean_cid,
            "auth_mode": norm_auth,
            "ed25519_private_key_pem": clean_pem,
            "bearer_token": clean_bearer,
            "account_mode": norm_acc_mode,
            "pinned_account_id": clean_pinned,
            "gcp_project": clean_proj,
            "gcp_location": clean_loc,
        }
        return {
            "provider_kind": clean_kind,
            "label": clean_label,
            "account_mode": norm_acc_mode,
            "base_url": clean_url,
            "default_model": clean_model,
            "key_masked": masked,
            "secret_payload": secret_payload,
        }

    if clean_kind == "gcp_vertex":
        norm_sa, sa_obj = _validate_sa_json_value(sa_json or api_key)
        clean_proj = _CONTROL_CHARS_RX.sub("", (gcp_project or str(sa_obj.get("project_id") or ""))).strip()
        if not clean_proj:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "gcp_project is required for gcp_vertex")
        clean_loc = _CONTROL_CHARS_RX.sub("", (gcp_location or "")).strip() or "us-central1"
        email = str(sa_obj.get("client_email") or "")
        masked = mask_api_key(email) if email else "sa-json"
        secret_payload = {
            "_v7": 1,
            "sa_json": norm_sa,
            "gcp_project": clean_proj,
            "gcp_location": clean_loc,
        }
        return {
            "provider_kind": clean_kind,
            "label": clean_label,
            "account_mode": "n/a",
            "base_url": clean_url,
            "default_model": clean_model,
            "key_masked": masked,
            "secret_payload": secret_payload,
        }

    if clean_kind == "vertex_oauth":
        clean_proj = _CONTROL_CHARS_RX.sub("", (gcp_project or "")).strip()
        if clean_proj and not _PROJECT_ID_RX.match(clean_proj):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "gcp_project 格式無效")
        clean_loc = _CONTROL_CHARS_RX.sub("", (gcp_location or "")).strip() or "us-central1"
        clean_refresh = str(refresh_token or "").strip()
        if not clean_refresh:
            raise PortalValidationError("OAUTH_REFRESH_TOKEN_MISSING", "refresh_token is required for vertex_oauth")
        clean_email = _CONTROL_CHARS_RX.sub("", str(google_email or "")).strip()
        clean_sub = _CONTROL_CHARS_RX.sub("", str(google_sub or "")).strip()
        clean_tok_uri = str(token_uri or "https://oauth2.googleapis.com/token").strip() or "https://oauth2.googleapis.com/token"
        clean_scopes = [str(s).strip() for s in (scopes or ()) if str(s or "").strip()]
        masked = mask_api_key(clean_email) if clean_email else (f"oauth:{clean_proj}" if clean_proj else "oauth:pending")
        secret_payload = {
            "_v7": 1,
            "gcp_project": clean_proj,
            "gcp_location": clean_loc,
            "refresh_token": clean_refresh,
            "access_token": str(access_token or "").strip(),
            "access_token_expires_at": int(access_token_expires_at or 0),
            "token_uri": clean_tok_uri,
            "scopes": clean_scopes,
            "google_email": clean_email,
            "google_sub": clean_sub,
        }
        return {
            "provider_kind": clean_kind,
            "label": clean_label,
            "account_mode": "n/a",
            "base_url": clean_url,
            "default_model": clean_model,
            "key_masked": masked,
            "secret_payload": secret_payload,
        }

    clean_key = _validate_api_key(api_key)
    return {
        "provider_kind": clean_kind,
        "label": clean_label,
        "account_mode": "n/a",
        "base_url": clean_url,
        "default_model": clean_model,
        "key_masked": mask_api_key(clean_key),
        "secret_payload": {"_v7": 1, "api_key": clean_key},
    }


@dataclass(frozen=True)
class MaskedCredential:
    id: str
    user_id: str
    provider_id: str
    base_url: str
    key_masked: str
    created_at: str
    updated_at: str
    label: str = ""
    default_model: str = ""
    account_mode: str = "n/a"
    client_id: str = ""
    auth_mode: str = ""
    pinned_account_id: str = ""
    gcp_project: str = ""
    gcp_location: str = ""
    google_email: str = ""

    @property
    def slot_id(self) -> str:
        return self.id

    @property
    def provider_kind(self) -> str:
        return self.provider_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "slot_id": self.id,
            "user_id": self.user_id,
            "provider_id": self.provider_id,
            "provider_kind": self.provider_id,
            "label": self.label,
            "account_mode": self.account_mode,
            "default_model": self.default_model,
            "base_url": self.base_url,
            "key_masked": self.key_masked,
            "client_id": self.client_id,
            "auth_mode": self.auth_mode,
            "pinned_account_id": self.pinned_account_id,
            "gcp_project": self.gcp_project,
            "gcp_location": self.gcp_location,
            "google_email": self.google_email,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


MaskedSlot = MaskedCredential


@dataclass(frozen=True)
class DecryptedCredential:
    id: str
    user_id: str
    provider_id: str
    base_url: str
    api_key: str = ""
    label: str = ""
    default_model: str = ""
    account_mode: str = "n/a"
    client_id: str = ""
    auth_mode: str = "ed25519"
    ed25519_private_key_pem: str = ""
    bearer_token: str = ""
    pinned_account_id: str = ""
    gcp_project: str = ""
    gcp_location: str = ""
    sa_json: str = ""
    refresh_token: str = ""
    access_token: str = ""
    access_token_expires_at: int = 0
    token_uri: str = "https://oauth2.googleapis.com/token"
    scopes: tuple[str, ...] = ()
    google_email: str = ""
    google_sub: str = ""

    @property
    def slot_id(self) -> str:
        return self.id

    @property
    def provider_kind(self) -> str:
        return self.provider_id

    def __repr__(self) -> str:
        return (
            f"DecryptedCredential(slot_id={self.id!r}, user_id={self.user_id!r}, "
            f"provider_kind={self.provider_id!r}, label={self.label!r}, account_mode={self.account_mode!r}, "
            f"default_model={self.default_model!r}, base_url={self.base_url!r}, secrets='<REDACTED>')"
        )


DecryptedSlot = DecryptedCredential


def probe_byok_http_endpoint(
    *,
    provider_id: str,
    api_key: str,
    base_url: str,
    model: str,
    http_fn: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]],
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Probe Gemini AI Studio or OpenAI / OpenAI-compatible HTTP endpoint with secret redaction."""
    t0 = time.monotonic()
    status_code = 0
    ok = False
    message = ""

    if provider_id == "gemini_ai_studio":
        base = (base_url or default_vendor_base_url("gemini_ai_studio")).rstrip("/")
        endpoint = f"{base}/models" if base.endswith("/v1beta") else f"{base}/v1beta/models"
        headers = {"x-goog-api-key": api_key, "Accept": "application/json"}
        try:
            status_code, raw = http_fn("GET", endpoint, headers, None, timeout_s)
            if 200 <= status_code < 300:
                ok = True
                message = "連線成功，Gemini AI Studio API 金鑰有效。"
            else:
                detail = redact_secret(raw.decode("utf-8", "replace")[:200], api_key)
                message = f"HTTP {status_code}: {detail}"
        except Exception as exc:
            message = redact_secret(str(exc), api_key)
    else:
        base = (base_url or default_vendor_base_url("openai")).rstrip("/")
        if base.endswith("/chat/completions"):
            models_ep = base[: -len("/chat/completions")] + "/models"
            chat_ep = base
        elif base.endswith("/v1"):
            models_ep = f"{base}/models"
            chat_ep = f"{base}/chat/completions"
        else:
            models_ep = f"{base}/v1/models"
            chat_ep = f"{base}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        endpoint = models_ep
        try:
            status_code, raw = http_fn("GET", models_ep, headers, None, timeout_s)
            if status_code in (404, 405) and model:
                endpoint = chat_ep
                chat_hdrs = {**headers, "Content-Type": "application/json; charset=utf-8"}
                chat_body = json.dumps(
                    {
                        "model": model,
                        "messages": [{"role": "user", "content": "ping"}],
                        "max_tokens": 1,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                status_code, raw = http_fn("POST", chat_ep, chat_hdrs, chat_body, timeout_s)
            if 200 <= status_code < 300:
                ok = True
                message = "連線成功，OpenAI / 相容端點與金鑰驗證通過。"
            else:
                detail = redact_secret(raw.decode("utf-8", "replace")[:200], api_key)
                message = f"HTTP {status_code}: {detail}"
        except Exception as exc:
            message = redact_secret(str(exc), api_key)

    latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
    redacted_msg = redact_secret(message, api_key)
    res: dict[str, Any] = {
        "ok": ok,
        "provider_id": provider_id,
        "endpoint": redact_secret(endpoint, api_key),
        "model": model,
        "latency_ms": latency_ms,
        "status_code": status_code,
        "message": redacted_msg,
    }
    if not ok:
        res["detail"] = redacted_msg
    return res
