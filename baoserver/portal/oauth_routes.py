"""HTTP routes for Vertex AI Google OAuth 2.0 flow (/api/portal/oauth/google/*)."""
from __future__ import annotations

from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalAuthError, PortalError
from baoserver.portal.oauth_google import (
    build_authorize_url,
    consume_oauth_state,
    create_oauth_state,
    exchange_code_for_tokens,
    fetch_google_userinfo,
    is_google_oauth_configured,
    load_google_client_secret,
)
from baoserver.portal.sessions import SessionContext, require_session, verify_csrf
from baoserver.portal.views_shell import PortalHttpResponse, _redirect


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

        email, sub = fetch_google_userinfo(access_token=access_tok, http_fn=http_fn)
        import time
        exp_at = int(time.time()) + max(60, int(tok.get("expires_in") or 3600))
        granted_scopes = [s for s in str(tok.get("scope") or "").split() if s] or scopes
        saved = router.runtime.credentials.create_oauth_slot(
            user_id=ctx.user_id,
            gcp_project=str(st["project_id"]),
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
        },
    )
    resp = _redirect(_append_query(ret_url, {"oauth": "ok", "slot_id": saved.slot_id}))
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
        project_id = str(payload.get("project_id") or payload.get("gcp_project") or "").strip()
        state, _verifier, challenge = create_oauth_state(
            router.runtime.db,
            user_id=ctx.user_id,
            project_id=project_id,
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
                "project_id": project_id,
            },
        )
        return json_resp_fn(200, {"ok": True, "authorize_url": auth_url}, headers={"Cache-Control": "no-store"})

    return None


__all__ = ["handle_oauth_api", "handle_oauth_callback"]
