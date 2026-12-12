"""Live BYOK credential connection tester for PortalRuntime (A53)."""
from __future__ import annotations

import json
import socket
import time
from typing import Any
import urllib.error
import urllib.request

from baoserver.portal.crypto import (
    _validate_api_key,
    _validate_base_url,
    _validate_default_model,
    build_validated_slot_parts,
)
from baoserver.portal.db import PortalError, PortalNotFoundError, PortalValidationError
from baoserver.portal.oauth_google import refresh_vertex_oauth_token
from baoserver.portal.vault_types import probe_byok_http_endpoint, redact_secret
from baoserver.providers.vertex_transport import build_vertex_generate_content_url, resolve_vertex_location


def default_byok_http(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout_s: float,
) -> tuple[int, bytes]:
    """Bounded HTTP client used by BYOK connectivity probes."""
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
        raise RuntimeError(f"connection timeout after {timeout_s}s: {exc}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"connection failed: {getattr(exc, 'reason', exc)}") from exc


def _slot_vertex_ok(clean_pid: str, cred: Any, raw_url: str, clean_model: str, raw_loc: str, msg: str) -> dict[str, Any]:
    eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
    eff_model = clean_model or cred.default_model
    eff_loc = resolve_vertex_location(eff_model, raw_loc or cred.gcp_location, default_location="us-central1")
    return {
        "ok": True,
        "provider_id": clean_pid,
        "slot_id": cred.slot_id,
        "endpoint": eff_url or "vertex-sa",
        "model": eff_model,
        "location": eff_loc,
        "latency_ms": 0,
        "status_code": 200,
        "message": msg,
    }


def _probe_vertex_oauth_slot(rt: Any, *, user_id: str, cred: Any, clean_model: str, raw_loc: str) -> dict[str, Any]:
    if not str(cred.gcp_project or "").strip():
        raise PortalError("OAUTH_PROJECT_REQUIRED", "Vertex AI 槽位尚未選定 GCP 專案", http_status=409)
    t0 = time.monotonic()
    refreshed = refresh_vertex_oauth_token(rt, user_id=user_id, slot_id=cred.slot_id, cfg=rt.cfg, http_fn=rt._byok_http_fn)
    eff_model = clean_model or cred.default_model or "gemini-2.5-flash"
    url, eff_loc = build_vertex_generate_content_url(
        cred.gcp_project, eff_model, raw_loc or cred.gcp_location, default_location="us-central1"
    )
    body = json.dumps(
        {"contents": [{"role": "user", "parts": [{"text": "ping"}]}], "generationConfig": {"maxOutputTokens": 1}},
        ensure_ascii=False,
    ).encode("utf-8")
    tok = refreshed.access_token
    status_code, raw = 0, b""
    for attempt in range(2):
        hdrs = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=utf-8", "Accept": "application/json"}
        status_code, raw = rt._byok_http_fn("POST", url, hdrs, body, 10.0)
        if status_code == 401 and attempt == 0:
            refreshed = refresh_vertex_oauth_token(rt, user_id=user_id, slot_id=cred.slot_id, cfg=rt.cfg, force=True, http_fn=rt._byok_http_fn)
            tok = refreshed.access_token
            continue
        break
    latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
    ok = 200 <= status_code < 300
    detail = redact_secret(redact_secret(raw.decode("utf-8", "replace")[:200], tok), refreshed.refresh_token)
    msg = f"Vertex AI OAuth 連線成功（{cred.google_email or cred.gcp_project}）。" if ok else f"HTTP {status_code}: {detail}"
    res: dict[str, Any] = {
        "ok": ok,
        "provider_id": "vertex_oauth",
        "slot_id": cred.slot_id,
        "endpoint": url,
        "model": eff_model,
        "location": eff_loc,
        "latency_ms": latency_ms,
        "status_code": status_code,
        "message": msg,
    }
    if not ok:
        res["detail"] = msg
    return res


def test_byok_credential(
    rt: Any,
    *,
    user_id: str,
    provider_id: str,
    api_key: str = "",
    base_url: str = "",
    model: str = "",
    slot_id: str = "",
    client_id: str = "",
    account_mode: str | None = None,
    auth_mode: str = "ed25519",
    ed25519_private_key_pem: str = "",
    bearer_token: str = "",
    pinned_account_id: str = "",
    gcp_project: str = "",
    gcp_location: str = "",
    sa_json: str = "",
    inline_only: bool = False,
) -> dict[str, Any]:
    """Run a lightweight, secret-redacted connectivity probe (<= 10s) for a saved or unsaved slot."""
    raw_slot_id = str(slot_id or "").strip()
    raw_key, raw_url = str(api_key or "").strip(), str(base_url or "").strip()
    raw_pem, raw_bearer, raw_sa = str(ed25519_private_key_pem or "").strip(), str(bearer_token or "").strip(), str(sa_json or "").strip()
    raw_cid, raw_pinned = str(client_id or "").strip(), str(pinned_account_id or "").strip()
    raw_proj, raw_loc = str(gcp_project or "").strip(), str(gcp_location or "").strip()
    clean_model = _validate_default_model(str(model or ""))
    has_inline_secret = bool(raw_key or raw_pem or raw_bearer or raw_sa)
    has_inline_meta = bool(raw_url or raw_cid or raw_pinned or raw_proj)

    if raw_slot_id and not has_inline_secret and not inline_only:
        cred = rt.credentials.resolve_slot(user_id=user_id, slot_id=raw_slot_id)
        if cred is None:
            raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
        clean_pid = cred.provider_kind
        eff_key = cred.api_key
        eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
        eff_model = clean_model or cred.default_model
        if clean_pid == "vertex_oauth":
            return _probe_vertex_oauth_slot(rt, user_id=user_id, cred=cred, clean_model=clean_model, raw_loc=raw_loc)
        if clean_pid in ("cmsgw_relay", "gcp_vertex"):
            return _slot_vertex_ok(
                clean_pid, cred, raw_url, clean_model, raw_loc,
                f"憑證槽位 {cred.label}（{cred.provider_kind} / {cred.account_mode}）格式與解密驗證通過。",
            )
    else:
        clean_pid = rt.credentials._validate_provider_id(provider_id)
        if clean_pid == "vertex_oauth":
            if inline_only:
                raise PortalValidationError("OAUTH_NOT_CONFIGURED", "vertex_oauth 需先完成 Google 帳號授權連結")
            cred = rt.credentials.resolve_decrypted_credential(user_id=user_id, preferred_provider_id="vertex_oauth")
            if cred is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
            return _probe_vertex_oauth_slot(rt, user_id=user_id, cred=cred, clean_model=clean_model, raw_loc=raw_loc)
        if clean_pid in ("cmsgw_relay", "gcp_vertex"):
            if not inline_only and not has_inline_secret and not has_inline_meta:
                cred = rt.credentials.resolve_decrypted_credential(user_id=user_id, preferred_provider_id=clean_pid)
                if cred is not None:
                    return _slot_vertex_ok(clean_pid, cred, raw_url, clean_model, raw_loc, f"憑證槽位 {cred.label} 解密驗證通過。")
            built = build_validated_slot_parts(
                provider_kind=clean_pid, label=clean_pid, base_url=raw_url, default_model=clean_model,
                account_mode=account_mode, api_key=raw_key, client_id=raw_cid, auth_mode=auth_mode,
                ed25519_private_key_pem=raw_pem, bearer_token=raw_bearer, pinned_account_id=raw_pinned,
                gcp_project=raw_proj, gcp_location=raw_loc, sa_json=raw_sa,
            )
            eff_loc = resolve_vertex_location(
                built["default_model"], str(built["secret_payload"].get("gcp_location") or ""), default_location="us-central1"
            )
            return {
                "ok": True, "provider_id": clean_pid, "endpoint": built["base_url"] or "vertex-sa",
                "model": built["default_model"], "location": eff_loc, "latency_ms": 0, "status_code": 200,
                "message": f"{clean_pid} 憑證與設定格式驗證通過。",
            }
        if raw_key or inline_only:
            eff_key = _validate_api_key(raw_key)
            eff_url = _validate_base_url(clean_pid, raw_url)
            eff_model = clean_model
        else:
            cred = rt.credentials.resolve_decrypted_credential(user_id=user_id, preferred_provider_id=clean_pid)
            if cred is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential not found")
            eff_key = cred.api_key
            eff_url = _validate_base_url(clean_pid, raw_url) if raw_url else cred.base_url
            eff_model = clean_model or cred.default_model

    return probe_byok_http_endpoint(
        provider_id=clean_pid, api_key=eff_key, base_url=eff_url, model=eff_model, http_fn=rt._byok_http_fn, timeout_s=10.0
    )


__all__ = ["default_byok_http", "test_byok_credential"]
