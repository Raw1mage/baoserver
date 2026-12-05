"""Owner-only SSR page & admin APIs for /portal/users and /api/portal/admin/users/* (A2)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalForbiddenError, PortalValidationError
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_pages import render_users_body_html

_USER_PATCH_RX = re.compile(r"^/api/portal/admin/users/([^/]+)$")
_ALLOWED_PATCH_KEYS = frozenset({"ytlite_entitled", "disabled"})
_RETIRED_PATCH_KEYS = frozenset({"host_quota_entitled"})


def require_owner(ctx: SessionContext) -> None:
    """Enforce owner-only RBAC before touching any user governance data."""
    if (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for user governance")


def handle_users_page(
    router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[..., Any],
) -> Any:
    """Render owner-only /portal/users SSR page."""
    del router
    require_owner(ctx)
    return html_resp_fn(
        200,
        render_shell_fn(
            title="家庭成員 · 小豹音箱管理",
            page="users",
            body_html=render_users_body_html(),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="users",
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        )
    )


def handle_users_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Handle /api/portal/admin/users* endpoints, returning None when path does not match."""
    del qparams
    if not (path == "/api/portal/admin/users" or path.startswith("/api/portal/admin/users/")):
        return None

    require_owner(ctx)

    if path == "/api/portal/admin/users" and method == "GET":
        users = router.runtime.auth.list_users(actor_user_id=ctx.user_id)
        return json_resp_fn(200, {"ok": True, "users": users})

    m = _USER_PATCH_RX.match(path)
    if m and method == "PATCH":
        target_user_id = urllib.parse.unquote(m.group(1))
        payload = parse_json_fn(body, headers, required=True)
        retired = [k for k in payload if k in _RETIRED_PATCH_KEYS]
        if retired:
            raise PortalValidationError(
                "PORTAL_INVALID_INPUT",
                f"PORTAL_RETIRED_FIELD: {', '.join(retired)} has been retired; configure per-user vault slots instead",
            )
        unknown = [k for k in payload if k not in _ALLOWED_PATCH_KEYS]
        if unknown:
            raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported user patch field(s): {', '.join(unknown)}")
        if not payload:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "at least one entitlement or disabled flag required")
        updated = router.runtime.auth.update_user_entitlements(
            actor_user_id=ctx.user_id,
            target_user_id=target_user_id,
            ytlite_entitled=payload.get("ytlite_entitled"),
            disabled=payload.get("disabled"),
        )
        return json_resp_fn(200, {"ok": True, "user": updated})

    return None
