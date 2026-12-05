"""Owner-only SSR page and admin JSON APIs for /portal/ytlite & /api/portal/admin/ytlite/* (A1)."""
from __future__ import annotations

import html
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalForbiddenError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs import CHANNEL_ID_RX
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_pages import render_ytlite_body_html

_YTLITE_QUEUE_CLEAR_RX = re.compile(r"^/api/portal/admin/ytlite/queues/([^/]+)/clear$")


def require_owner(ctx: SessionContext) -> None:
    """Enforce owner-only RBAC before touching configuration, encrypted keys, or upstream probes."""
    if (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for ytlite admin")


def handle_ytlite_page(
    _router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[[int, str], Any],
) -> Any:
    """Serve /portal/ytlite SSR admin page strictly for owner accounts."""
    require_owner(ctx)
    return html_resp_fn(
        200,
        render_shell_fn(
            title="媒體服務維護 · 小豹音箱管理",
            page="ytlite",
            body_html=render_ytlite_body_html(),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="ytlite",
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        ),
    )


def handle_ytlite_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[[int, dict[str, Any]], Any],
) -> Any | None:
    """Handle owner-only /api/portal/admin/ytlite/* endpoints, returning None if route doesn't match."""
    if not path.startswith("/api/portal/admin/ytlite"):
        return None
    require_owner(ctx)
    coord = router.runtime.ytlite_coordinator
    store = router.runtime.ytlite_store

    if path == "/api/portal/admin/ytlite/config":
        if method == "GET":
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "config": store.resolve().to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )
        if method in ("PUT", "PATCH"):
            payload = parse_json_fn(body, headers, required=True)
            eff = coord.update_and_reload(actor_user_id=ctx.user_id, payload=payload)
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "config": eff.to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )
        if method == "DELETE":
            eff = coord.reset_and_reload(actor_user_id=ctx.user_id)
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "reset": True,
                    "config": eff.to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )

    if path in ("/api/portal/admin/ytlite/test", "/api/portal/admin/ytlite/probe") and method == "POST":
        payload = parse_json_fn(body, headers, required=False)
        query = str(payload.get("query") or "理財達人秀")
        check_stream = bool(payload.get("check_stream", True))
        rss_cid = str(payload.get("rss_channel_id") or "").strip()
        if rss_cid and not CHANNEL_ID_RX.fullmatch(rss_cid):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "rss_channel_id must match UC[A-Za-z0-9_-]{22}")
        res = coord.run_probe(
            actor_user_id=ctx.user_id,
            query=query,
            check_stream=check_stream,
            rss_channel_id=rss_cid,
        )
        return json_resp_fn(200, {**res, "probe": res})

    if path in ("/api/portal/admin/ytlite/status", "/api/portal/admin/ytlite/queues") and method == "GET":
        return json_resp_fn(200, {"ok": True, **coord.get_status()})

    if path == "/api/portal/admin/ytlite/queues/clear" and method == "POST":
        return json_resp_fn(200, {"ok": True, **coord.clear_all_queues(actor_user_id=ctx.user_id)})

    m = _YTLITE_QUEUE_CLEAR_RX.match(path)
    if m and method == "POST":
        devid = urllib.parse.unquote(m.group(1)).strip()
        if not devid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devid must not be empty")
        return json_resp_fn(200, {"ok": True, **coord.clear_device_queue(actor_user_id=ctx.user_id, devid=devid)})

    if path == "/api/portal/admin/ytlite/audit" and method == "GET":
        try:
            limit = int((qparams.get("limit") or ["30"])[0])
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer") from exc
        return json_resp_fn(200, {"ok": True, "items": store.list_audit(limit=limit)})

    raise PortalNotFoundError("PORTAL_NOT_FOUND", "ytlite admin endpoint not found")


__all__ = ["handle_ytlite_api", "handle_ytlite_page", "require_owner"]
