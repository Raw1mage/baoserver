"""Post-consent GCP project listing for vertex_oauth slots (DD-6, Cloud Resource Manager v3)."""
from __future__ import annotations

import json
import time
from typing import Any, Callable
import urllib.parse

from baoserver.portal.db import PortalError
from baoserver.portal.oauth_google import _default_oauth_http, refresh_vertex_oauth_token
from baoserver.portal.vault_types import redact_secret

PROJECTS_SEARCH_URL = "https://cloudresourcemanager.googleapis.com/v3/projects:search"
MAX_PAGES = 5
PAGE_SIZE = 200
CALL_TIMEOUT_S = 10.0
TOTAL_DEADLINE_S = 30.0
_API_DISABLED_MARKERS = ("SERVICE_DISABLED", "accessNotConfigured", "has not been used in project")

HttpFn = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]]


class ProjectListUnauthorized(Exception):
    """Internal signal: Google answered 401 for the user's access token (caller may refresh once)."""


def _page_url(page_token: str) -> str:
    params = {"query": "state:ACTIVE", "pageSize": str(PAGE_SIZE)}
    if page_token:
        params["pageToken"] = page_token
    return f"{PROJECTS_SEARCH_URL}?{urllib.parse.urlencode(params)}"


def list_accessible_projects(
    *,
    access_token: str,
    http_fn: HttpFn | None = None,
    max_pages: int = MAX_PAGES,
    call_timeout_s: float = CALL_TIMEOUT_S,
    total_deadline_s: float = TOTAL_DEADLINE_S,
    now_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Return {projects:[{project_id, display_name}], count, truncated}; token never logged or returned."""
    fn = http_fn or _default_oauth_http
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
    started = now_fn()
    rows: list[dict[str, str]] = []
    token = ""
    truncated = False
    for page in range(max(1, int(max_pages))):
        remaining = total_deadline_s - (now_fn() - started)
        if remaining <= 0:
            raise PortalError("OAUTH_PROJECT_LIST_FAILED", "project listing deadline exceeded", http_status=502)
        try:
            status, raw = fn("GET", _page_url(token), headers, None, min(call_timeout_s, remaining))
        except Exception as exc:
            msg = redact_secret(str(exc), access_token)[:200]
            raise PortalError("OAUTH_PROJECT_LIST_FAILED", f"project listing failed: {msg}", http_status=502) from exc
        text = raw.decode("utf-8", "replace")
        if status == 401:
            raise ProjectListUnauthorized()
        if status == 403 and any(m in text for m in _API_DISABLED_MARKERS):
            raise PortalError(
                "OAUTH_PROJECT_API_DISABLED",
                "Cloud Resource Manager API 尚未在 OAuth 用戶端專案啟用，請聯絡管理員。",
                http_status=503,
            )
        if status != 200:
            detail = redact_secret(text[:160], access_token)
            raise PortalError("OAUTH_PROJECT_LIST_FAILED", f"project listing HTTP {status}: {detail}", http_status=502)
        try:
            parsed = json.loads(text)
        except Exception as exc:
            raise PortalError("OAUTH_PROJECT_LIST_FAILED", "project listing returned invalid JSON", http_status=502) from exc
        if not isinstance(parsed, dict):
            raise PortalError("OAUTH_PROJECT_LIST_FAILED", "project listing payload must be an object", http_status=502)
        for item in parsed.get("projects") or []:
            if not isinstance(item, dict) or str(item.get("state") or "") != "ACTIVE":
                continue
            pid = str(item.get("projectId") or "").strip()
            if pid:
                rows.append({"project_id": pid, "display_name": str(item.get("displayName") or "").strip()})
        token = str(parsed.get("nextPageToken") or "").strip()
        if not token:
            break
        if page + 1 >= max_pages:
            truncated = True
    return {"projects": rows, "count": len(rows), "truncated": truncated, "has_more": bool(token)}


def list_projects_for_slot(rt: Any, *, user_id: str, slot_id: str, http_fn: HttpFn | None = None) -> dict[str, Any]:
    """List projects with the slot owner's token: one forced refresh on 401, then OAUTH_TOKEN_REVOKED."""
    fn = http_fn or getattr(rt, "_byok_http_fn", None)
    cred = refresh_vertex_oauth_token(rt, user_id=user_id, slot_id=slot_id, cfg=getattr(rt, "cfg", None), http_fn=fn)
    try:
        return list_accessible_projects(access_token=cred.access_token, http_fn=fn)
    except ProjectListUnauthorized:
        pass
    cred = refresh_vertex_oauth_token(rt, user_id=user_id, slot_id=slot_id, cfg=getattr(rt, "cfg", None), force=True, http_fn=fn)
    try:
        return list_accessible_projects(access_token=cred.access_token, http_fn=fn)
    except ProjectListUnauthorized as exc:
        raise PortalError("OAUTH_TOKEN_REVOKED", "Google OAuth 授權已失效，請重新連結 Google 帳號。", http_status=401) from exc


__all__ = [
    "ProjectListUnauthorized",
    "list_accessible_projects",
    "list_projects_for_slot",
]
