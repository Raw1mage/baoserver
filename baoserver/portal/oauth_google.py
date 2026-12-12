"""Google OAuth 2.0 PKCE engine, state store, and thread-safe Vertex token refresher."""
from __future__ import annotations

import base64
from datetime import timedelta
import hashlib
import logging
import json
import os
import re
import secrets
import socket
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from baoserver.core.config import ConfigError, DEFAULT_GOOGLE_OAUTH_SCOPES, check_secret_file
from baoserver.portal.db import (
    PortalError,
    PortalNotFoundError,
    PortalValidationError,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)
from baoserver.portal.vault_types import DecryptedCredential, redact_secret

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_LOG = logging.getLogger(__name__)
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
OAUTH_STATE_TTL_S = 600
_PROJECT_ID_RX = re.compile(r"^[A-Za-z0-9.:_-]{1,128}$")
_CONTROL_CHARS_RX = re.compile(r"[\x00-\x1f\x7f]")

HttpFn = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]

_SLOT_LOCKS_GUARD = threading.Lock()
_SLOT_LOCKS: dict[str, threading.Lock] = {}


def _slot_lock(slot_id: str) -> threading.Lock:
    with _SLOT_LOCKS_GUARD:
        lk = _SLOT_LOCKS.get(slot_id)
        if lk is None:
            lk = threading.Lock()
            _SLOT_LOCKS[slot_id] = lk
        return lk


def _default_oauth_http(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout_s: float
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read(65536)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read(65536)
        except Exception:
            pass
        return int(exc.code), raw
    except (TimeoutError, socket.timeout) as exc:
        raise RuntimeError(f"OAuth HTTP timeout after {timeout_s}s: {exc}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"OAuth HTTP failed: {getattr(exc, 'reason', exc)}") from exc


def _oauth_cfg(cfg: Any) -> Any:
    portal_cfg = getattr(cfg, "portal", None)
    return getattr(portal_cfg, "google_oauth", None) if portal_cfg is not None else None


def is_google_oauth_configured(cfg: Any) -> tuple[bool, str, str]:
    """Return (configured, redirect_uri, reason) without revealing client_secret."""
    gcfg = _oauth_cfg(cfg)
    if gcfg is None or not bool(getattr(gcfg, "enabled", False)):
        return False, "", "Google OAuth 未啟用（[portal.google_oauth].enabled = false）"
    cid = str(getattr(gcfg, "client_id", "") or "").strip()
    redir = str(getattr(gcfg, "redirect_uri", "") or "").strip()
    sfile = str(getattr(gcfg, "client_secret_file", "") or "").strip()
    if not cid:
        return False, redir, "缺少 portal.google_oauth.client_id"
    if not redir:
        return False, "", "缺少 portal.google_oauth.redirect_uri"
    if not sfile or not os.path.isfile(sfile):
        return False, redir, "OAUTH_NOT_CONFIGURED"
    try:
        check_secret_file(sfile, required=True)
        with open(sfile, encoding="utf-8") as f:
            if not f.read().strip():
                return False, redir, "portal.google_oauth.client_secret_file 內容為空"
    except (ConfigError, OSError) as exc:
        _LOG.warning("google oauth client_secret_file invalid: %s", exc)
        return False, redir, "OAUTH_NOT_CONFIGURED"
    return True, redir, ""


def load_google_client_secret(cfg: Any) -> tuple[str, str, str, list[str]]:
    """Load (client_id, client_secret, redirect_uri, scopes) or fail closed with 503."""
    ok, redir, reason = is_google_oauth_configured(cfg)
    if not ok:
        raise PortalError("OAUTH_NOT_CONFIGURED", reason, http_status=503)
    gcfg = _oauth_cfg(cfg)
    cid = str(gcfg.client_id).strip()
    sfile = check_secret_file(str(gcfg.client_secret_file).strip(), required=True)
    with open(sfile, encoding="utf-8") as f:
        secret = f.read().strip()
    if not secret:
        raise PortalError("OAUTH_NOT_CONFIGURED", "client_secret_file is empty", http_status=503)
    scopes = [str(s).strip() for s in (getattr(gcfg, "scopes", None) or DEFAULT_GOOGLE_OAUTH_SCOPES) if str(s).strip()]
    return cid, secret, redir, (scopes or list(DEFAULT_GOOGLE_OAUTH_SCOPES))


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    scopes: list[str] | tuple[str, ...],
    state: str,
    code_challenge: str,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"


def _sanitize_return_to(raw: str | None) -> str:
    clean = _CONTROL_CHARS_RX.sub("", str(raw or "")).strip()
    if clean.startswith("/portal/") and not clean.startswith("//"):
        return clean
    return "/portal/settings?section=ai"


def _assert_owned_oauth_slot(db: Any, *, user_id: str, slot_id: str) -> None:
    row = db.fetchone(
        "SELECT slot_id, user_id, provider_kind FROM user_credentials WHERE slot_id = ?",
        (slot_id,),
    )
    if row is None or str(row["user_id"]) != user_id or str(row["provider_kind"]) != "vertex_oauth":
        raise PortalError("OAUTH_STATE_INVALID", "slot_id ownership or provider mismatch", http_status=403)


def create_oauth_state(
    db: Any,
    *,
    user_id: str,
    project_id: str,
    gcp_location: str = "us-central1",
    label: str = "",
    slot_id: str = "",
    return_to: str = "/portal/settings?section=ai",
) -> tuple[str, str, str]:
    """Persist 600s PKCE state bound to user_id and return (state, code_verifier, code_challenge)."""
    clean_proj = _CONTROL_CHARS_RX.sub("", str(project_id or "")).strip()
    if not clean_proj or not _PROJECT_ID_RX.match(clean_proj):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "project_id 格式無效或為空")
    clean_loc = _CONTROL_CHARS_RX.sub("", str(gcp_location or "")).strip() or "us-central1"
    if not _PROJECT_ID_RX.match(clean_loc):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "gcp_location 格式無效")
    clean_lbl = _CONTROL_CHARS_RX.sub("", str(label or "")).strip()[:64]
    clean_sid = _CONTROL_CHARS_RX.sub("", str(slot_id or "")).strip()
    clean_ret = _sanitize_return_to(return_to)

    state = secrets.token_urlsafe(48)
    verifier, challenge = generate_pkce_pair()
    now_dt = utc_now()
    created_s = utc_now_iso(now_dt)
    expires_s = utc_now_iso(now_dt + timedelta(seconds=OAUTH_STATE_TTL_S))

    with db.transaction():
        if clean_sid:
            _assert_owned_oauth_slot(db, user_id=user_id, slot_id=clean_sid)
        db.execute(
            """
            INSERT INTO oauth_states (
                state, user_id, provider_kind, slot_id, pkce_verifier,
                project_id, gcp_location, label, return_to, created_at, expires_at, used_at
            ) VALUES (?, ?, 'vertex_oauth', ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (state, user_id, clean_sid, verifier, clean_proj, clean_loc, clean_lbl, clean_ret, created_s, expires_s),
        )
    return state, verifier, challenge


def consume_oauth_state(db: Any, *, state: str, user_id: str) -> dict[str, Any]:
    """Atomically validate and consume a single-use oauth_states record for user_id."""
    clean_state = _CONTROL_CHARS_RX.sub("", str(state or "")).strip()
    if not clean_state:
        raise PortalError("OAUTH_STATE_INVALID", "missing oauth state", http_status=400)
    now_dt = utc_now()
    now_s = utc_now_iso(now_dt)
    with db.transaction():
        row = db.fetchone("SELECT * FROM oauth_states WHERE state = ?", (clean_state,))
        if row is None:
            raise PortalError("OAUTH_STATE_INVALID", "unknown oauth state", http_status=400)
        if str(row["user_id"]) != user_id:
            raise PortalError("OAUTH_STATE_INVALID", "cross-user oauth state rejected", http_status=403)
        if row.get("used_at") is not None:
            raise PortalError("OAUTH_STATE_INVALID", "oauth state already used", http_status=400)
        exp_dt = parse_utc_iso(str(row["expires_at"]))
        if exp_dt <= now_dt:
            raise PortalError("OAUTH_STATE_EXPIRED", "oauth state expired", http_status=410)
        clean_sid = str(row.get("slot_id") or "").strip()
        if clean_sid:
            _assert_owned_oauth_slot(db, user_id=user_id, slot_id=clean_sid)
        cnt = db.execute(
            "UPDATE oauth_states SET used_at = ? WHERE state = ? AND user_id = ? AND used_at IS NULL",
            (now_s, clean_state, user_id),
        )
        if cnt != 1:
            raise PortalError("OAUTH_STATE_INVALID", "oauth state already consumed", http_status=400)
        return dict(row)


def _redact_all(msg: str, *secrets_list: str) -> str:
    out = str(msg or "")
    for sec in secrets_list:
        out = redact_secret(out, sec)
    return out


def exchange_code_for_tokens(
    *,
    code: str,
    code_verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    http_fn: HttpFn | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Exchange authorization code + PKCE verifier at Google token endpoint."""
    fn = http_fn or _default_oauth_http
    form_bytes = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": code_verifier,
        }
    ).encode("utf-8")
    hdrs = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    try:
        status, raw = fn("POST", GOOGLE_TOKEN_URL, hdrs, form_bytes, timeout_s)
    except Exception as exc:
        raise PortalError(
            "OAUTH_EXCHANGE_FAILED",
            f"token exchange failed: {_redact_all(str(exc), client_secret, code, code_verifier)}",
            http_status=502,
        ) from exc
    if status != 200:
        detail = _redact_all(raw.decode("utf-8", "replace")[:240], client_secret, code, code_verifier)
        raise PortalError("OAUTH_EXCHANGE_FAILED", f"Google token HTTP {status}: {detail}", http_status=502)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise PortalError("OAUTH_EXCHANGE_FAILED", f"invalid token JSON: {exc}", http_status=502) from exc
    if not isinstance(parsed, dict) or not str(parsed.get("access_token") or "").strip():
        raise PortalError("OAUTH_EXCHANGE_FAILED", "Google token response missing access_token", http_status=502)
    return parsed


def fetch_google_userinfo(
    *,
    access_token: str,
    http_fn: HttpFn | None = None,
    timeout_s: float = 10.0,
) -> tuple[str, str]:
    """Fetch (email, sub) from Google OIDC userinfo endpoint."""
    fn = http_fn or _default_oauth_http
    hdrs = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    try:
        status, raw = fn("GET", GOOGLE_USERINFO_URL, hdrs, None, timeout_s)
    except Exception as exc:
        raise PortalError(
            "OAUTH_EXCHANGE_FAILED",
            f"userinfo failed: {redact_secret(str(exc), access_token)}",
            http_status=502,
        ) from exc
    if status != 200:
        detail = redact_secret(raw.decode("utf-8", "replace")[:200], access_token)
        raise PortalError("OAUTH_EXCHANGE_FAILED", f"userinfo HTTP {status}: {detail}", http_status=502)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise PortalError("OAUTH_EXCHANGE_FAILED", f"invalid userinfo JSON: {exc}", http_status=502) from exc
    if not isinstance(parsed, dict):
        raise PortalError("OAUTH_EXCHANGE_FAILED", "userinfo payload must be an object", http_status=502)
    return str(parsed.get("email") or "").strip(), str(parsed.get("sub") or "").strip()


def refresh_vertex_oauth_token(
    vault_or_rt: Any,
    *,
    user_id: str,
    slot_id: str,
    cfg: Any = None,
    force: bool = False,
    http_fn: HttpFn | None = None,
    now_ts: float | None = None,
    timeout_s: float = 10.0,
) -> DecryptedCredential:
    """Thread-safely return valid vertex_oauth access_token or fail closed on invalid_grant."""
    vault = getattr(vault_or_rt, "credentials", vault_or_rt)
    eff_cfg = cfg if cfg is not None else getattr(vault_or_rt, "cfg", None)
    log_fn = getattr(vault, "_log_fn", None) or getattr(vault_or_rt, "_log_fn", None)
    fn = http_fn or getattr(vault_or_rt, "_byok_http_fn", None) or _default_oauth_http
    clean_sid = str(slot_id or "").strip()
    if not clean_sid:
        raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "slot_id is required")

    with _slot_lock(clean_sid):
        cred = vault.resolve_slot(user_id=user_id, slot_id=clean_sid)
        if cred is None:
            raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
        now = float(now_ts) if now_ts is not None else time.time()
        if not force and cred.access_token and now < (float(cred.access_token_expires_at or 0) - 60.0):
            return cred
        if not (cred.refresh_token or "").strip():
            raise PortalError("OAUTH_TOKEN_REVOKED", "OAuth refresh_token is missing; relink required", http_status=401)
        cid, csec, _redir, _scopes = load_google_client_secret(eff_cfg)
        tok_url = GOOGLE_TOKEN_URL  # never trust a DB-stored token_uri with client_secret
        body = urllib.parse.urlencode(
            {
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": cred.refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode("utf-8")
        hdrs = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        try:
            status, raw = fn("POST", tok_url, hdrs, body, timeout_s)
        except Exception as exc:
            msg = _redact_all(str(exc), csec, cred.refresh_token)
            raise PortalError("OAUTH_EXCHANGE_FAILED", f"Google token refresh failed: {msg}", http_status=502) from exc

        parsed: dict[str, Any] | None = None
        try:
            maybe = json.loads(raw.decode("utf-8"))
            if isinstance(maybe, dict):
                parsed = maybe
        except Exception:
            parsed = None

        err_code = str((parsed or {}).get("error") or "").strip().lower()
        if err_code == "invalid_grant":
            if callable(log_fn):
                try:
                    log_fn({"kind": "portal.oauth.refresh.revoked", "user_id": user_id, "slot_id": clean_sid, "error_code": "OAUTH_TOKEN_REVOKED"})
                except Exception:
                    pass
            raise PortalError("OAUTH_TOKEN_REVOKED", "Google OAuth 授權已失效（invalid_grant），請重新連結 Google 帳號。", http_status=401)

        if status != 200 or not parsed or not str(parsed.get("access_token") or "").strip():
            detail = _redact_all(raw.decode("utf-8", "replace")[:240], csec, cred.refresh_token)
            raise PortalError("OAUTH_EXCHANGE_FAILED", f"Google token refresh HTTP {status}: {detail}", http_status=502)

        new_access = str(parsed["access_token"]).strip()
        exp_in = int(parsed.get("expires_in") or 3600)
        new_exp = int(now) + max(60, exp_in)
        new_refresh = str(parsed.get("refresh_token") or "").strip() or None
        updated = vault.update_oauth_tokens(
            user_id=user_id,
            slot_id=clean_sid,
            access_token=new_access,
            access_token_expires_at=new_exp,
            refresh_token=new_refresh,
        )
        if callable(log_fn):
            try:
                log_fn({"kind": "portal.oauth.refresh.ok", "user_id": user_id, "slot_id": clean_sid, "expires_at": new_exp})
            except Exception:
                pass
        return updated


__all__ = [
    "GOOGLE_AUTH_URL",
    "GOOGLE_TOKEN_URL",
    "GOOGLE_USERINFO_URL",
    "OAUTH_STATE_TTL_S",
    "build_authorize_url",
    "consume_oauth_state",
    "create_oauth_state",
    "exchange_code_for_tokens",
    "fetch_google_userinfo",
    "generate_pkce_pair",
    "is_google_oauth_configured",
    "load_google_client_secret",
    "refresh_vertex_oauth_token",
]
