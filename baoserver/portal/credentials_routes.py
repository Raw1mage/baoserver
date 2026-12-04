"""HTTP routes for Layer 3 multi-slot user credential vault (/api/portal/credentials*)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalNotFoundError
from baoserver.portal.sessions import SessionContext

_SLOT_ITEM_RX = re.compile(r"^/api/portal/credentials/slots/([^/]+)$")
_LEGACY_PROVIDER_RX = re.compile(r"^/api/portal/credentials/([^/]+)$")


def handle_credentials_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Handle /api/portal/credentials* routes cleanly, returning None if unmatched."""
    if not (path == "/api/portal/credentials" or path.startswith("/api/portal/credentials/")):
        return None

    if path == "/api/portal/credentials" and method == "GET":
        items = [c.to_dict() for c in router.runtime.credentials.list_slots(ctx.user_id)]
        return json_resp_fn(200, {"ok": True, "slots": items, "credentials": items})

    if path == "/api/portal/credentials/slots":
        if method == "GET":
            items = [c.to_dict() for c in router.runtime.credentials.list_slots(ctx.user_id)]
            return json_resp_fn(200, {"ok": True, "slots": items})
        if method == "POST":
            payload = parse_json_fn(body, headers, required=True)
            pkind = str(payload.get("provider_kind") or payload.get("provider_id") or "")
            saved = router.runtime.credentials.create_slot(
                user_id=ctx.user_id,
                provider_kind=pkind,
                label=str(payload.get("label") or ""),
                base_url=str(payload.get("base_url") or ""),
                default_model=str(payload.get("default_model") or ""),
                account_mode=payload.get("account_mode"),
                api_key=str(payload.get("api_key") or ""),
                client_id=str(payload.get("client_id") or ""),
                auth_mode=str(payload.get("auth_mode") or "ed25519"),
                ed25519_private_key_pem=str(payload.get("ed25519_private_key_pem") or ""),
                bearer_token=str(payload.get("bearer_token") or ""),
                pinned_account_id=str(payload.get("pinned_account_id") or ""),
                gcp_project=str(payload.get("gcp_project") or ""),
                gcp_location=str(payload.get("gcp_location") or ""),
                sa_json=str(payload.get("sa_json") or ""),
            )
            return json_resp_fn(201, {"ok": True, "slot": saved.to_dict(), "credential": saved.to_dict()})

    m_slot = _SLOT_ITEM_RX.match(path)
    if m_slot:
        slot_id = urllib.parse.unquote(m_slot.group(1))
        if method == "GET":
            item = router.runtime.credentials.get_masked_slot(ctx.user_id, slot_id)
            if item is None:
                raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
            return json_resp_fn(200, {"ok": True, "slot": item.to_dict()})
        if method in ("PATCH", "PUT"):
            payload = parse_json_fn(body, headers, required=True)
            updated = router.runtime.credentials.update_slot(
                user_id=ctx.user_id,
                slot_id=slot_id,
                label=payload.get("label"),
                base_url=payload.get("base_url"),
                default_model=payload.get("default_model"),
                account_mode=payload.get("account_mode"),
                api_key=payload.get("api_key"),
                client_id=payload.get("client_id"),
                auth_mode=payload.get("auth_mode"),
                ed25519_private_key_pem=payload.get("ed25519_private_key_pem"),
                bearer_token=payload.get("bearer_token"),
                pinned_account_id=payload.get("pinned_account_id"),
                gcp_project=payload.get("gcp_project"),
                gcp_location=payload.get("gcp_location"),
                sa_json=payload.get("sa_json"),
            )
            return json_resp_fn(200, {"ok": True, "slot": updated.to_dict(), "credential": updated.to_dict()})
        if method == "DELETE":
            router.runtime.credentials.delete_slot(user_id=ctx.user_id, slot_id=slot_id)
            return json_resp_fn(200, {"ok": True, "deleted": True, "slot_id": slot_id})

    if path == "/api/portal/credentials/test" and method == "POST":
        router.cred_test_limiter.consume(f"cred-test:{ctx.user_id}")
        payload = parse_json_fn(body, headers, required=True)
        res = router.runtime.test_byok_credential(
            user_id=ctx.user_id,
            provider_id=str(payload.get("provider_kind") or payload.get("provider_id") or ""),
            api_key=str(payload.get("api_key") or ""),
            base_url=str(payload.get("base_url") or ""),
            model=str(payload.get("model") or payload.get("default_model") or ""),
            slot_id=str(payload.get("slot_id") or ""),
            client_id=str(payload.get("client_id") or ""),
            account_mode=payload.get("account_mode"),
            auth_mode=str(payload.get("auth_mode") or "ed25519"),
            ed25519_private_key_pem=str(payload.get("ed25519_private_key_pem") or ""),
            bearer_token=str(payload.get("bearer_token") or ""),
            pinned_account_id=str(payload.get("pinned_account_id") or ""),
            gcp_project=str(payload.get("gcp_project") or ""),
            gcp_location=str(payload.get("gcp_location") or ""),
            sa_json=str(payload.get("sa_json") or ""),
            inline_only=bool(payload.get("inline_only", False)),
        )
        return json_resp_fn(200, res)

    m_leg = _LEGACY_PROVIDER_RX.match(path)
    if m_leg:
        provider_id = urllib.parse.unquote(m_leg.group(1))
        if method == "PUT":
            payload = parse_json_fn(body, headers, required=True)
            saved = router.runtime.credentials.save_credential(
                user_id=ctx.user_id,
                provider_id=provider_id,
                api_key=str(payload.get("api_key") or ""),
                base_url=str(payload.get("base_url") or ""),
                label=str(payload.get("label") or ""),
                default_model=str(payload.get("default_model") or ""),
            )
            return json_resp_fn(200, {"ok": True, "slot": saved.to_dict(), "credential": saved.to_dict()})
        if method == "DELETE":
            router.runtime.credentials.delete_credential(user_id=ctx.user_id, provider_id=provider_id)
            return json_resp_fn(200, {"ok": True, "deleted": True, "provider_id": provider_id})

    return None
