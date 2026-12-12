"""Slim PortalRouter SSR dispatcher & tenant-isolated REST entrypoint (A61)."""
from __future__ import annotations

import re
from typing import Any, Mapping
import urllib.parse

from baoserver.agent.llm_direct import ALLOWED_VERTEX_LLM_MODELS
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.agent_routes import _resolve_origin_url, handle_agents_api
from baoserver.portal.admin_page import render_admin_body_html
from baoserver.portal.alarms_page import render_alarms_body_html
from baoserver.portal.box_controls_routes import handle_box_controls_api
from baoserver.portal.mcp_auth import is_mcp_route, reject_bearer_on_web_route
from baoserver.portal.credentials_routes import (
    _LEGACY_PROVIDER_RX as _CREDS_PROVIDER_RX,
    _SLOT_ITEM_RX as _CREDS_SLOT_RX,
    handle_credentials_api,
)
from baoserver.portal.crypto import ALLOWED_BYOK_PROVIDERS, ALLOWED_PROVIDER_KINDS
from baoserver.portal.db import PortalAuthError, PortalError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs_routes import handle_media_api, handle_media_page
from baoserver.portal.mqtt_routes import handle_mqtt_api, try_push_dnd
from baoserver.portal.oauth_routes import handle_oauth_api, handle_oauth_callback
from baoserver.portal.playlist_routes import handle_playlist_api
from baoserver.portal.proxy import ClientOriginContext, resolve_client_context
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.sessions import (
    SessionContext,
    format_clear_pre_csrf_cookies,
    format_clear_session_cookies,
    format_pre_csrf_cookie,
    format_session_cookie,
    require_session,
    resolve_pre_csrf_token,
    verify_csrf,
    verify_pre_login_csrf,
)
from baoserver.portal.settings import ALLOWED_LOCALES, ALLOWED_SETTINGS_PROVIDERS, ALLOWED_TTS_PROVIDERS, GEMINI_TTS_VOICES, ZERO_AI_CONTROL_KEYS
from baoserver.portal.info_page import render_info_body_html
from baoserver.portal.settings_page import render_settings_body_html
from baoserver.portal.users_routes import handle_users_api
from baoserver.portal.views_pages import (
    LOGIN_BODY_HTML,
    REGISTER_BODY_HTML,
    device_select_html,
    render_dashboard_body_html,
    render_history_body_html,
)
from baoserver.portal.views_shell import (
    MAX_JSON_BODY_BYTES,
    PortalHttpResponse,
    _ALLOWED_STATIC,
    _STATIC_DIR,
    _error_response,
    _esc,
    _html_response,
    _json_response,
    _parse_json_body,
    _redirect,
    build_csp_header,
    render_shell,
    serve_portal_static,
)
from baoserver.portal.ytlite_routes import handle_ytlite_api, require_owner

_PROTECTED_HTML_PATHS = frozenset(
    {
        "/portal", "/portal/", "/portal/alarms", "/portal/remote", "/portal/settings",
        "/portal/info", "/portal/agents", "/portal/history", "/portal/media",
        "/portal/admin", "/portal/users", "/portal/ytlite",
    }
)
_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PATCH", "DELETE"})

_DEV_STATUS_RX = re.compile(r"^/api/portal/devices/([^/]+)/status$")
_DEV_SETTINGS_RX = re.compile(r"^/api/portal/devices/([^/]+)/settings$")
_DEV_TRANSFER_RX = re.compile(r"^/api/portal/devices/([^/]+)/transfer-window$")
_DEV_UNBIND_RX = re.compile(r"^/api/portal/devices/([^/]+)/unbind$")
_DEV_HISTORY_RX = re.compile(r"^/api/portal/devices/([^/]+)/history$")
_DEV_HISTORY_TURN_RX = re.compile(r"^/api/portal/devices/([^/]+)/history/([^/]+)$")


class PortalRouter:
    """Framework-free request dispatcher for Portal SSR UI and tenant-isolated JSON APIs."""

    def __init__(
        self,
        runtime: PortalRuntime,
        *,
        api_rate_limiter: SlidingWindowRateLimiter | None = None,
        tts_preview_limiter: SlidingWindowRateLimiter | None = None,
        cred_test_limiter: SlidingWindowRateLimiter | None = None,
        media_resolve_limiter: SlidingWindowRateLimiter | None = None,
        log_fn=None,
    ) -> None:
        self.runtime = runtime
        self.api_rate_limiter = api_rate_limiter or SlidingWindowRateLimiter(max_attempts=240, window_s=60.0)
        self.tts_preview_limiter = tts_preview_limiter or SlidingWindowRateLimiter(max_attempts=15, window_s=60.0)
        self.cred_test_limiter = cred_test_limiter or SlidingWindowRateLimiter(max_attempts=10, window_s=60.0)
        self.media_resolve_limiter = media_resolve_limiter or SlidingWindowRateLimiter(max_attempts=20, window_s=60.0)
        self._log_fn = log_fn

    def _resolve_origin(
        self,
        headers: Mapping[str, str],
        *,
        remote_ip: str = "127.0.0.1",
        is_tls_conn: bool = False,
        origin_ctx: ClientOriginContext | None = None,
    ) -> ClientOriginContext:
        if origin_ctx is not None:
            return origin_ctx
        return resolve_client_context(
            headers,
            remote_ip=remote_ip,
            is_tls_conn=is_tls_conn,
            trusted_proxy_ips=self.runtime.cfg.portal.trusted_proxy_ips,
            allow_insecure_http_dev=self.runtime.cfg.portal.allow_insecure_http_dev,
            log_fn=self._log_fn,
        )

    def _render_preauth_page(
        self, origin: ClientOriginContext, headers: Mapping[str, str], *, title: str, page: str, body_html: str
    ) -> PortalHttpResponse:
        sec = origin.cookie_secure
        pre_csrf = resolve_pre_csrf_token(headers, secure=sec)
        p_cfg = self.runtime.cfg.portal
        return _html_response(
            200,
            render_shell(title=title, page=page, body_html=body_html, csrf_token=pre_csrf, portal_cfg=p_cfg),
            headers={"Content-Security-Policy": build_csp_header(p_cfg)},
            cookies=[format_pre_csrf_cookie(pre_csrf, secure=sec)],
        )

    def _selected_device_select(self, ctx: SessionContext, query_params: dict[str, list[str]], select_id: str) -> str:
        devices = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
        req = (query_params.get("devid") or [""])[0].strip()
        selected = req if any(d["devid"] == req for d in devices) else (devices[0]["devid"] if devices else "")
        return device_select_html(select_id=select_id, devices=devices, selected_devid=selected)

    def _page_resp(self, ctx: SessionContext, *, title: str, page: str, body_html: str, active_nav: str = "") -> PortalHttpResponse:
        p_cfg = self.runtime.cfg.portal
        html_txt = render_shell(
            title=title, page=page, body_html=body_html, csrf_token=ctx.csrf_token, username=ctx.username,
            active_nav=active_nav or page, role=ctx.role, ytlite_entitled=ctx.ytlite_entitled, portal_cfg=p_cfg,
        )
        return _html_response(200, html_txt, headers={"Content-Security-Policy": build_csp_header(p_cfg)})

    def handle(
        self,
        method: str,
        raw_path: str,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        *,
        remote_ip: str = "127.0.0.1",
        is_tls_conn: bool = False,
        origin_ctx: ClientOriginContext | None = None,
    ) -> PortalHttpResponse:
        """Dispatch one HTTP request and return PortalHttpResponse with security headers."""
        hdrs = headers or {}
        origin = self._resolve_origin(hdrs, remote_ip=remote_ip, is_tls_conn=is_tls_conn, origin_ctx=origin_ctx)
        m = (method or "GET").upper()
        split = urllib.parse.urlsplit(raw_path or "/")
        path = split.path or "/"
        qparams = urllib.parse.parse_qs(split.query, keep_blank_values=False)

        allow_put = m == "PUT" and (
            bool(_CREDS_PROVIDER_RX.match(path))
            or bool(_CREDS_SLOT_RX.match(path))
            or path == "/api/portal/admin/ytlite/config"
            or path.startswith("/api/portal/playlists/")
        )
        if m not in _ALLOWED_METHODS and not allow_put:
            return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})

        if path.startswith("/portal/static/"):
            if m not in ("GET", "HEAD"):
                return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})
            return serve_portal_static(path[len("/portal/static/") :], req_headers=hdrs)

        try:
            reject_bearer_on_web_route(path, hdrs)
            if is_mcp_route(path):
                self.api_rate_limiter.consume(f"mcp:{origin.client_ip}")
                return self.runtime.mcp_server.handle_http(
                    m,
                    path,
                    qparams,
                    split.query,
                    hdrs,
                    body,
                    origin_url=_resolve_origin_url(self, hdrs),
                )
            if path.startswith("/api/portal/"):
                self.api_rate_limiter.consume(f"api:{origin.client_ip}")
                return self._handle_api(m, path, qparams, hdrs, body, origin=origin)
            if m not in ("GET", "HEAD"):
                return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})
            if path == "/":
                return _redirect("/portal/")
            if path == "/favicon.ico":
                return PortalHttpResponse(status=204, body=b"", content_type="image/x-icon", headers={"Cache-Control": "public, max-age=3600"})
            if path == "/portal/login":
                return self._render_preauth_page(origin, hdrs, title="登入 · 小豹音箱管理", page="login", body_html=LOGIN_BODY_HTML)
            if path == "/portal/register":
                return self._render_preauth_page(origin, hdrs, title="註冊 · 小豹音箱管理", page="register", body_html=REGISTER_BODY_HTML)
            if path not in _PROTECTED_HTML_PATHS:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "page not found")
            try:
                ctx = require_session(self.runtime.sessions, hdrs)
            except PortalAuthError:
                return _redirect("/portal/login")
            if path in ("/portal", "/portal/"):
                return self._page_resp(ctx, title="我的小豹音箱 · 小豹音箱管理", page="dashboard", body_html=render_dashboard_body_html(ctx))
            if path == "/portal/alarms":
                return self._page_resp(
                    ctx,
                    title="鬧鐘與排程 · 小豹音箱管理",
                    page="alarms",
                    active_nav="alarms",
                    body_html=render_alarms_body_html(),
                )
            if path == "/portal/remote":
                return _redirect("/portal/alarms")
            if path == "/portal/settings":
                sel = self._selected_device_select(ctx, qparams, "device-select")
                sec = (qparams.get("section") or ["box"])[0].strip().lower()
                eff_sec = sec if sec in ("box", "ai", "agents") else "box"
                return self._page_resp(
                    ctx,
                    title="音箱與 AI 設定 · 小豹音箱管理",
                    page="settings",
                    active_nav="settings",
                    body_html=render_settings_body_html(select_html=sel, esc_fn=_esc, section=eff_sec),
                )
            if path == "/portal/info":
                sec = (qparams.get("section") or ["devices"])[0].strip().lower()
                if sec == "media":
                    require_owner(ctx)
                eff_sec = "media" if sec == "media" else "devices"
                is_owner = (ctx.role or "").strip().lower() == "owner"
                sel = self._selected_device_select(ctx, qparams, "device-select")
                return self._page_resp(
                    ctx,
                    title="媒體服務健康與佇列監控 · 小豹音箱管理" if eff_sec == "media" else "裝置連線與效能統計 · 小豹音箱管理",
                    page="info",
                    active_nav="info",
                    body_html=render_info_body_html(select_html=sel, is_owner=is_owner, esc_fn=_esc, section=eff_sec),
                )
            if path == "/portal/agents":
                return _redirect("/portal/settings?section=agents")
            if path == "/portal/history":
                sel = self._selected_device_select(ctx, qparams, "history-device-select")
                return self._page_resp(ctx, title="對話紀錄 · 小豹音箱管理", page="history", body_html=render_history_body_html(select_html=sel))
            if path == "/portal/media":
                p_cfg = self.runtime.cfg.portal
                return handle_media_page(
                    self, ctx,
                    render_shell_fn=lambda **kw: render_shell(portal_cfg=p_cfg, **kw),
                    html_resp_fn=lambda st, txt, **kw: _html_response(st, txt, headers={**kw.pop("headers", {}), "Content-Security-Policy": build_csp_header(p_cfg)}, **kw),
                    query_params=qparams,
                )
            if path == "/portal/admin":
                require_owner(ctx)
                sec = (qparams.get("section") or ["users"])[0].strip().lower()
                eff_sec = "ytlite" if sec == "ytlite" else "users"
                return self._page_resp(
                    ctx,
                    title="系統管理 · 小豹音箱管理",
                    page="admin",
                    active_nav="admin",
                    body_html=render_admin_body_html(section=eff_sec),
                )
            if path == "/portal/users":
                require_owner(ctx)
                return _redirect("/portal/admin#users")
            if path == "/portal/ytlite":
                require_owner(ctx)
                return _redirect("/portal/admin#ytlite")
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "page not found")
        except PortalError as exc:
            return _error_response(exc)

    def _handle_api(
        self, method: str, path: str, qparams: dict[str, list[str]], headers: Mapping[str, str], body: bytes, *, origin: ClientOriginContext,
    ) -> PortalHttpResponse:
        remote_ip = origin.client_ip
        if (oauth_cb := handle_oauth_callback(self, method, path, qparams, headers)) is not None:
            return oauth_cb
        if path in ("/api/portal/auth/login", "/api/portal/login") and method == "POST":
            verify_pre_login_csrf(headers, allow_insecure_http_dev=self.runtime.cfg.portal.allow_insecure_http_dev)
            payload = _parse_json_body(body, headers, required=True)
            user = self.runtime.auth.login(str(payload.get("username") or ""), str(payload.get("password") or ""), remote_ip=remote_ip)
            raw_token, ctx = self.runtime.sessions.create_session(user.user_id, created_ip=remote_ip)
            sec = origin.cookie_secure
            return _json_response(
                200,
                {"ok": True, "user": {"user_id": user.user_id, "username": user.username, "role": user.role, "ytlite_entitled": user.ytlite_entitled}, "csrf_token": ctx.csrf_token},
                cookies=[format_session_cookie(raw_token, ttl_s=self.runtime.cfg.portal.session_ttl_s, secure=sec), *format_clear_pre_csrf_cookies(secure=sec)],
            )

        if path in ("/api/portal/auth/register", "/api/portal/register") and method == "POST":
            verify_pre_login_csrf(headers, allow_insecure_http_dev=self.runtime.cfg.portal.allow_insecure_http_dev)
            payload = _parse_json_body(body, headers, required=True)
            user = self.runtime.auth.register_with_invite(
                invite_code=str(payload.get("invite_code") or ""),
                username=str(payload.get("username") or ""),
                password=str(payload.get("password") or ""),
                remote_ip=remote_ip,
            )
            return _json_response(201, {"ok": True, "user": {"user_id": user.user_id, "username": user.username, "role": user.role, "ytlite_entitled": user.ytlite_entitled}})

        ctx = require_session(self.runtime.sessions, headers)
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            verify_csrf(ctx, headers, log_fn=self._log_fn, route=path)

        for handler, extra in (
            (handle_agents_api, ()),
            (handle_users_api, (qparams,)),
            (handle_playlist_api, (qparams,)),
            (handle_media_api, (qparams,)),
            (handle_ytlite_api, (qparams,)),
            (handle_credentials_api, ()),
            (handle_oauth_api, ()),
            (handle_box_controls_api, (qparams,)),
            (handle_mqtt_api, ()),
        ):
            if (resp := handler(self, ctx, method, path, *extra, body, headers, parse_json_fn=_parse_json_body, json_resp_fn=_json_response)) is not None:
                return resp

        if path == "/api/portal/admin/invites":
            if method == "GET":
                return _json_response(200, {"ok": True, "invites": self.runtime.auth.list_invites(actor_user_id=ctx.user_id)})
            if method == "POST":
                payload = _parse_json_body(body, headers, required=False)
                try:
                    ttl_s = int(payload.get("ttl_s", 7 * 86400))
                except (TypeError, ValueError) as exc:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "ttl_s must be an integer") from exc
                return _json_response(201, {"ok": True, "invite": self.runtime.auth.create_invite(created_by_user_id=ctx.user_id, ttl_s=ttl_s)})

        if path == "/api/portal/tts/preview" and method == "POST":
            self.tts_preview_limiter.consume(f"tts-preview:{ctx.user_id}")
            payload = _parse_json_body(body, headers, required=False)
            audio_bytes, ctype, _meta = self.runtime.synthesize_tts_preview(
                user_id=ctx.user_id, host_quota_entitled=False, devid=str(payload.get("devid") or ""),
                voice=str(payload.get("voice") or ""), speed=payload.get("speed"),
                tts_provider=str(payload.get("tts_provider") or ""),
                tts_slot_id=str(payload.get("tts_slot_id") or ""),
                text=str(payload.get("text") or ""),
            )
            return PortalHttpResponse(status=200, body=audio_bytes, content_type=ctype, headers={"Cache-Control": "no-store"})

        if path in ("/api/portal/auth/logout", "/api/portal/logout") and method == "POST":
            self.runtime.sessions.revoke_user_sessions(ctx.user_id)
            return _json_response(200, {"ok": True}, cookies=format_clear_session_cookies(secure=origin.cookie_secure))

        if path in ("/api/portal/auth/me", "/api/portal/me") and method == "GET":
            return _json_response(200, {"ok": True, "user": {"user_id": ctx.user_id, "username": ctx.username, "role": ctx.role, "ytlite_entitled": ctx.ytlite_entitled}, "csrf_token": ctx.csrf_token})

        if path == "/api/portal/devices" and method == "GET":
            items = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
            broker = getattr(self.runtime, "mqtt_broker", None)
            sub_fn = getattr(broker, "is_device_subscribed", None)
            for it in items:
                devid = it["devid"]
                routing = self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid)
                mqtt_on = bool(broker.is_device_online(devid)) if broker is not None else False
                mqtt_sub = bool(sub_fn(devid)) if (mqtt_on and callable(sub_fn)) else mqtt_on
                it.update({"mqtt_online": mqtt_on and mqtt_sub, "mqtt_connected": mqtt_on, "mqtt_subscribed": mqtt_sub, "llm_source": str((routing.get("llm") or {}).get("source") or "zero_ai"), "tts_source": str((routing.get("tts") or {}).get("source") or "sherpa_local")})
            return _json_response(200, {"ok": True, "devices": items})

        if path == "/api/portal/devices/pair" and method == "POST":
            payload = _parse_json_body(body, headers, required=True)
            claim = self.runtime.pairing.claim_device_code(user_id=ctx.user_id, code=str(payload.get("code") or ""), client_ip=remote_ip)
            return _json_response(200, {"ok": True, "device": claim.to_dict()})

        return self._handle_device_routes(ctx, method, path, qparams, body, headers)

    def _handle_device_routes(
        self, ctx: SessionContext, method: str, path: str, qparams: dict[str, list[str]], body: bytes, headers: Mapping[str, str],
    ) -> PortalHttpResponse:
        if m := _DEV_TRANSFER_RX.match(path):
            devid = urllib.parse.unquote(m.group(1))
            if method == "POST":
                payload = _parse_json_body(body, headers, required=False)
                raw_ttl = 600 if payload.get("ttl_s", 600) is None else payload.get("ttl_s", 600)
                rec = self.runtime.registry.open_transfer_window(devid, actor_user_id=ctx.user_id, ttl_s=raw_ttl)
                issue = self.runtime.pairing.issue_transfer_code(rec.devid, actor_user_id=ctx.user_id, expires_at=rec.transfer_allowed_until)
                return _json_response(200, {"ok": True, "devid": rec.devid, "transfer_allowed_until": rec.transfer_allowed_until, "transfer_code": issue.code, "transfer_code_ttl_s": issue.ttl_s})
            if method == "DELETE":
                rec = self.runtime.registry.cancel_transfer_window(devid, actor_user_id=ctx.user_id)
                return _json_response(200, {"ok": True, "devid": rec.devid})

        if (m := _DEV_UNBIND_RX.match(path)) and method == "POST":
            devid = urllib.parse.unquote(m.group(1))
            self.runtime.registry.unbind_device(devid, actor_user_id=ctx.user_id)
            return _json_response(200, {"ok": True, "devid": devid, "unbound": True})

        if (m := _DEV_STATUS_RX.match(path)) and method == "GET":
            devid = urllib.parse.unquote(m.group(1))
            return _json_response(200, {"ok": True, "device": self.runtime.telemetry.get_device_dashboard(user_id=ctx.user_id, devid=devid).to_dict()})

        if m := _DEV_SETTINGS_RX.match(path):
            devid = urllib.parse.unquote(m.group(1))
            if method == "GET":
                pol = self.runtime.settings.get_settings_for_user(user_id=ctx.user_id, devid=devid)
                opts = {
                    "counties": list(CANONICAL_LOCATIONS), "vertex_models": list(ALLOWED_VERTEX_LLM_MODELS), "llm_providers": list(ALLOWED_SETTINGS_PROVIDERS),
                    "tts_providers": list(ALLOWED_TTS_PROVIDERS), "tts_voices": [{"id": vid, "label": vl, "default": vid == "Kore"} for vid, vl in GEMINI_TTS_VOICES],
                    "byok_providers": list(ALLOWED_BYOK_PROVIDERS), "provider_kinds": list(ALLOWED_PROVIDER_KINDS), "locales": list(ALLOWED_LOCALES), "zero_ai_control_keys": list(ZERO_AI_CONTROL_KEYS),
                }
                return _json_response(200, {"ok": True, "devid": devid, "settings": pol.to_dict(), "routing": self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid), "options": opts})
            if method in ("PATCH", "POST"):
                payload = _parse_json_body(body, headers, required=True)
                pol = self.runtime.settings.update_settings(user_id=ctx.user_id, devid=devid, updates=payload)
                resp_obj: dict[str, Any] = {"ok": True, "devid": devid, "settings": pol.to_dict(), "routing": self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid)}
                if "dnd_config" in payload:
                    resp_obj["mqtt_push"] = try_push_dnd(self.runtime, devid=devid, dnd_config=pol.dnd_config)
                return _json_response(200, resp_obj)

        if (m := _DEV_HISTORY_TURN_RX.match(path)) and method == "DELETE":
            devid, turn_id = urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2))
            if not self.runtime.history.delete_turn(user_id=ctx.user_id, devid=devid, turn_id=turn_id):
                raise PortalNotFoundError("PORTAL_TURN_NOT_FOUND", "turn record not found")
            return _json_response(200, {"ok": True, "deleted": True, "turn_id": turn_id})

        if m := _DEV_HISTORY_RX.match(path):
            devid = urllib.parse.unquote(m.group(1))
            if method == "GET":
                q = (qparams.get("q") or [""])[0]
                try:
                    limit, offset = int((qparams.get("limit") or ["50"])[0]), int((qparams.get("offset") or ["0"])[0])
                except ValueError as exc:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "limit and offset must be integers") from exc
                rows, total = self.runtime.history.search(user_id=ctx.user_id, devid=devid, query=q, limit=limit, offset=offset)
                return _json_response(200, {"ok": True, "devid": devid, "total": total, "limit": max(1, min(100, limit)), "offset": max(0, offset), "items": [r.to_dict() for r in rows]})
            if method == "DELETE":
                return _json_response(200, {"ok": True, "devid": devid, "deleted_count": self.runtime.history.clear_device(user_id=ctx.user_id, devid=devid)})

        raise PortalNotFoundError("PORTAL_NOT_FOUND", "endpoint not found")


def register_portal_routes(router: PortalRouter) -> PortalRouter:
    """Explicit registration hook exported per A1 module contract."""
    return router
