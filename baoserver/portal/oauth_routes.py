"""HTTP routes for Vertex AI Google OAuth 2.0 flow (/api/portal/oauth/google/*)."""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalAuthError, PortalError, PortalNotFoundError, PortalValidationError
from baoserver.portal.oauth_google import (
    build_authorize_url,
    consume_oauth_state,
    create_oauth_state,
    exchange_code_for_tokens,
    fetch_google_userinfo,
    is_google_oauth_configured,
    load_google_client_secret,
)
from baoserver.portal.oauth_projects import (
    ProjectListUnauthorized,
    list_accessible_projects,
    list_projects_for_slot,
)
from baoserver.portal.sessions import SessionContext, require_session, verify_csrf
from baoserver.portal.vault_types import _PROJECT_ID_RX
from baoserver.portal.views_shell import PortalHttpResponse, _redirect


_SLOT_PROJECTS_RX = re.compile(r"^/api/portal/oauth/google/slots/([^/]+)/(projects|project)$")
_CALLBACK_LIST_TIMEOUT_S = 8.0


def _resolve_project_outcome(access_tok: str, http_fn: Any) -> tuple[str, str]:
    """DD-6: list ACTIVE projects once; return (gcp_project, outcome) with outcome auto|pick|none|error."""
    try:
        listed = list_accessible_projects(
            access_token=access_tok, http_fn=http_fn, max_pages=1, call_timeout_s=_CALLBACK_LIST_TIMEOUT_S
        )
    except (PortalError, ProjectListUnauthorized):
        return "", "error"
    rows = listed["projects"]
    if not rows:
        return "", "none"
    if len(rows) == 1 and not listed.get("has_more"):
        return str(rows[0]["project_id"]), "auto"
    return "", "pick"


def _owned_oauth_slot(router: Any, ctx: SessionContext, slot_id: str) -> Any:
    """Return the caller's vertex_oauth credential or 404 without leaking existence (DD-8)."""
    cred = router.runtime.credentials.resolve_slot(user_id=ctx.user_id, slot_id=slot_id)
    if cred is None or str(cred.provider_kind) != "vertex_oauth":
        raise PortalNotFoundError("PORTAL_CREDENTIAL_NOT_FOUND", "credential slot not found")
    return cred


def _handle_slot_projects(
    router: Any,
    ctx: SessionContext,
    method: str,
    slot_id: str,
    action: str,
    body: bytes,
    headers: Mapping[str, str],
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    no_store = {"Cache-Control": "no-store"}
    if action == "projects" and method == "GET":
        cred = _owned_oauth_slot(router, ctx, slot_id)
        listed = list_projects_for_slot(router.runtime, user_id=ctx.user_id, slot_id=slot_id)
        return json_resp_fn(
            200,
            {
                "ok": True,
                "projects": listed["projects"],
                "count": listed["count"],
                "truncated": listed["truncated"],
                "current_project": cred.gcp_project,
            },
            headers=no_store,
        )
    if action == "project" and method == "POST":
        verify_csrf(ctx, headers, log_fn=getattr(router, "_log_fn", None), route=f"/api/portal/oauth/google/slots/{slot_id}/project")
        _owned_oauth_slot(router, ctx, slot_id)
        payload = parse_json_fn(body, headers, required=True)
        pid = str(payload.get("project_id") or "").strip()
        if not _PROJECT_ID_RX.match(pid):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "project_id 格式無效或為空")
        listed = list_projects_for_slot(router.runtime, user_id=ctx.user_id, slot_id=slot_id)
        if pid not in {str(r["project_id"]) for r in listed["projects"]}:
            raise PortalError("OAUTH_PROJECT_NOT_ACCESSIBLE", "所選專案不在此 Google 帳號可用的專案清單中", http_status=400)
        updated = router.runtime.credentials.update_slot(user_id=ctx.user_id, slot_id=slot_id, gcp_project=pid)
        _emit(router, {"kind": "portal.oauth.project.selected", "user_id": ctx.user_id, "slot_id": slot_id, "project_id": pid})
        return json_resp_fn(200, {"ok": True, "slot": updated.to_dict()}, headers=no_store)
    return None


def _append_query(url: str, params: dict[str, str]) -> str:
    split = urllib.parse.urlsplit(url)
    cur = urllib.parse.parse_qs(split.query, keep_blank_values=False)
    for k, v in params.items():
        if v:
            cur[k] = [v]
    qs = urllib.parse.urlencode(cur, doseq=True)
    return urllib.parse.urlunsplit((split.scheme, split.netloc, split.path, qs, split.fragment))


def _emit(router: Any, event: dict[str, Any]) -> None:
    fn = getattr(router, "_log_fn", None) or getattr(getattr(router, "runtime", None), "_log_fn", None)
    if callable(fn):
        try:
            fn(event)
        except Exception:
            pass


def handle_oauth_callback(
    router: Any,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    headers: Mapping[str, str],
) -> PortalHttpResponse | None:
    """Handle GET /api/portal/oauth/google/callback before require_session so missing cookie redirects to /portal/login."""
    if path != "/api/portal/oauth/google/callback" or method != "GET":
        return None
    try:
        ctx = require_session(router.runtime.sessions, headers)
    except PortalAuthError:
        return _redirect("/portal/login")

    def _err_redirect(base_ret: str, code: str, detail: str = "") -> PortalHttpResponse:
        _emit(router, {"kind": "portal.oauth.callback.error", "user_id": ctx.user_id, "error_code": code, "detail_redacted": detail[:200]})
        return _redirect(_append_query(base_ret, {"oauth": "error", "error_code": code}))

    ret_default = "/portal/settings?section=ai"
    raw_err = str((qparams.get("error") or [""])[0] or "").strip()
    raw_state = str((qparams.get("state") or [""])[0] or "").strip()
    raw_code = str((qparams.get("code") or [""])[0] or "").strip()

    if raw_err:
        if raw_state:
            try:
                consume_oauth_state(router.runtime.db, state=raw_state, user_id=ctx.user_id)
            except PortalError:
                pass
        code_mapped = "OAUTH_ACCESS_DENIED" if raw_err == "access_denied" else "OAUTH_EXCHANGE_FAILED"
        return _err_redirect(ret_default, code_mapped, raw_err)

    if not raw_state or not raw_code:
        return _err_redirect(ret_default, "OAUTH_STATE_INVALID", "missing state or code")

    try:
        st = consume_oauth_state(router.runtime.db, state=raw_state, user_id=ctx.user_id)
    except PortalError as exc:
        return _err_redirect(ret_default, exc.code, exc.message)

    ret_url = str(st.get("return_to") or ret_default)
    try:
        cid, csec, redir, scopes = load_google_client_secret(router.runtime.cfg)
        http_fn = getattr(router.runtime, "_byok_http_fn", None)
        tok = exchange_code_for_tokens(
            code=raw_code,
            code_verifier=str(st["pkce_verifier"]),
            client_id=cid,
            client_secret=csec,
            redirect_uri=redir,
            http_fn=http_fn,
        )
        access_tok = str(tok["access_token"]).strip()
        refresh_tok = str(tok.get("refresh_token") or "").strip()
        slot_id = str(st.get("slot_id") or "").strip()
        if not slot_id and not refresh_tok:
            return _err_redirect(ret_url, "OAUTH_REFRESH_TOKEN_MISSING", "Google did not return refresh_token")
        kept = router.runtime.credentials.resolve_slot(user_id=ctx.user_id, slot_id=slot_id) if slot_id else None
        if kept is not None and str(kept.gcp_project or "").strip():
            project_id, outcome = "", ""  # DD-9: re-auth keeps the existing project, no list call
        else:
            project_id, outcome = _resolve_project_outcome(access_tok, http_fn)

        email, sub = fetch_google_userinfo(access_token=access_tok, http_fn=http_fn)
        exp_at = int(time.time()) + max(60, int(tok.get("expires_in") or 3600))
        granted_scopes = [s for s in str(tok.get("scope") or "").split() if s] or scopes
        saved = router.runtime.credentials.create_oauth_slot(
            user_id=ctx.user_id,
            gcp_project=project_id,
            gcp_location=str(st.get("gcp_location") or "us-central1"),
            label=str(st.get("label") or ""),
            refresh_token=refresh_tok,
            access_token=access_tok,
            access_token_expires_at=exp_at,
            scopes=granted_scopes,
            google_email=email,
            google_sub=sub,
            slot_id=slot_id,
        )
    except PortalError as exc:
        return _err_redirect(ret_url, exc.code, exc.message)

    _emit(
        router,
        {
            "kind": "portal.oauth.callback.ok",
            "user_id": ctx.user_id,
            "slot_id": saved.slot_id,
            "provider_kind": "vertex_oauth",
            "key_masked": saved.key_masked,
            "project_outcome": outcome or "kept",
        },
    )
    resp = _redirect(_append_query(ret_url, {"oauth": "ok", "slot_id": saved.slot_id, "project": outcome}))
    resp.headers["Cache-Control"] = "no-store"
    return resp


def handle_oauth_api(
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
    """Handle authenticated /api/portal/oauth/google/{status,start} routes."""
    if path == "/api/portal/oauth/google/status" and method == "GET":
        configured, redirect_uri, reason = is_google_oauth_configured(router.runtime.cfg)
        return json_resp_fn(
            200,
            {"ok": True, "configured": configured, "redirect_uri": redirect_uri, "reason": reason},
        )

    if path == "/api/portal/oauth/google/start" and method == "POST":
        verify_csrf(ctx, headers, log_fn=getattr(router, "_log_fn", None), route=path)
        payload = parse_json_fn(body, headers, required=True)
        cid, _csec, redir, scopes = load_google_client_secret(router.runtime.cfg)
        slot_id = str(payload.get("slot_id") or "").strip()
        state, _verifier, challenge = create_oauth_state(
            router.runtime.db,
            user_id=ctx.user_id,
            gcp_location=str(payload.get("gcp_location") or "us-central1"),
            label=str(payload.get("label") or ""),
            slot_id=slot_id,
            return_to=str(payload.get("return_to") or "/portal/settings?section=ai"),
        )
        auth_url = build_authorize_url(
            client_id=cid,
            redirect_uri=redir,
            scopes=scopes,
            state=state,
            code_challenge=challenge,
        )
        _emit(
            router,
            {
                "kind": "portal.oauth.start",
                "user_id": ctx.user_id,
                "provider_kind": "vertex_oauth",
                "slot_id": slot_id,
            },
        )
        return json_resp_fn(200, {"ok": True, "authorize_url": auth_url}, headers={"Cache-Control": "no-store"})

    m = _SLOT_PROJECTS_RX.match(path)
    if m is not None:
        return _handle_slot_projects(router, ctx, method, urllib.parse.unquote(m.group(1)), m.group(2), body, headers, parse_json_fn, json_resp_fn)
    return None


__all__ = ["handle_oauth_api", "handle_oauth_callback"]
