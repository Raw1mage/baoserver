"""PortalRouter SSR HTML + tenant-isolated JSON API router (A1/A2)."""
from __future__ import annotations

import re
from typing import Any, Mapping
import urllib.parse

from baoserver.agent.llm_direct import ALLOWED_VERTEX_LLM_MODELS
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.box_controls_routes import handle_box_controls_api
from baoserver.portal.mqtt_routes import handle_mqtt_api, try_push_dnd
from baoserver.portal.credentials_routes import (
    _LEGACY_PROVIDER_RX as _CREDS_PROVIDER_RX,
    _SLOT_ITEM_RX as _CREDS_SLOT_RX,
    handle_credentials_api,
)
from baoserver.portal.crypto import ALLOWED_BYOK_PROVIDERS, ALLOWED_PROVIDER_KINDS
from baoserver.portal.db import (
    PortalAuthError,
    PortalError,
    PortalNotFoundError,
    PortalValidationError,
)
from baoserver.portal.http_server import (
    LOGIN_BODY_HTML,
    MAX_JSON_BODY_BYTES,
    PortalHttpResponse,
    REGISTER_BODY_HTML,
    _ALLOWED_STATIC,
    _CSP_HEADER,
    _STATIC_DIR,
    _error_response,
    _esc,
    _html_response,
    _json_response,
    _parse_json_body,
    _redirect,
    _render_shell,
    serve_portal,
    serve_portal_static,
)
from baoserver.portal.media_prefs_routes import handle_media_api, handle_media_page
from baoserver.portal.proxy import ClientOriginContext, resolve_client_context
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.settings import (
    ALLOWED_LOCALES,
    ALLOWED_SETTINGS_PROVIDERS,
    ALLOWED_TTS_PROVIDERS,
    GEMINI_TTS_VOICES,
    ZERO_AI_CONTROL_KEYS,
)
from baoserver.portal.settings_page import render_settings_body_html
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
from baoserver.portal.users_routes import handle_users_api, handle_users_page
from baoserver.portal.ytlite_routes import handle_ytlite_api, handle_ytlite_page

_PROTECTED_HTML_PATHS = frozenset(
    {
        "/portal",
        "/portal/",
        "/portal/settings",
        "/portal/history",
        "/portal/media",
        "/portal/users",
        "/portal/ytlite",
    }
)
_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PATCH", "DELETE"})

_DEV_STATUS_RX = re.compile(r"^/api/portal/devices/([^/]+)/status$")
_DEV_SETTINGS_RX = re.compile(r"^/api/portal/devices/([^/]+)/settings$")
_DEV_TRANSFER_RX = re.compile(r"^/api/portal/devices/([^/]+)/transfer-window$")
_DEV_UNBIND_RX = re.compile(r"^/api/portal/devices/([^/]+)/unbind$")
_DEV_HISTORY_RX = re.compile(r"^/api/portal/devices/([^/]+)/history$")
_DEV_HISTORY_TURN_RX = re.compile(r"^/api/portal/devices/([^/]+)/history/([^/]+)$")

_LLM_PROVIDER_LABELS: dict[str, str] = {
    "auto": "auto · 自動（跟隨主機預設）",
    "vertex": "vertex · Vertex AI Relay (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（自備 BYOK）",
    "openai": "openai · OpenAI 官方端點（自備 BYOK）",
    "openai_compat": "openai_compat · OpenAI 相容端點（自備 Base URL / BYOK）",
}

_TTS_PROVIDER_LABELS: dict[str, str] = {
    "sherpa_local": "sherpa_local · 本地 Sherpa VITS（免費離線預設）",
    "slot": "slot · 使用憑證庫 TTS 槽位",
    "auto": "auto · 自動",
    "vertex_cmsgw": "vertex_cmsgw · Vertex AI TTS (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio TTS",
}

_BYOK_PROVIDER_LABELS: dict[str, str] = {
    "cmsgw_relay": "cmsgw_relay · CMSAI Gateway 中繼（Inline Ed25519 PEM / Bearer）",
    "gcp_vertex": "gcp_vertex · GCP Vertex AI（Service Account JSON）",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（LLM + TTS）",
    "openai": "openai · OpenAI 官方端點",
    "openai_compat": "openai_compat · OpenAI 相容自訂端點",
}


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
        self.api_rate_limiter = api_rate_limiter or SlidingWindowRateLimiter(
            max_attempts=240,
            window_s=60.0,
        )
        self.tts_preview_limiter = tts_preview_limiter or SlidingWindowRateLimiter(
            max_attempts=15,
            window_s=60.0,
        )
        self.cred_test_limiter = cred_test_limiter or SlidingWindowRateLimiter(
            max_attempts=10,
            window_s=60.0,
        )
        self.media_resolve_limiter = media_resolve_limiter or SlidingWindowRateLimiter(
            max_attempts=20,
            window_s=60.0,
        )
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

    def _cookie_secure(
        self,
        headers: Mapping[str, str],
        *,
        remote_ip: str = "127.0.0.1",
        is_tls_conn: bool = False,
        origin_ctx: ClientOriginContext | None = None,
    ) -> bool:
        return self._resolve_origin(
            headers,
            remote_ip=remote_ip,
            is_tls_conn=is_tls_conn,
            origin_ctx=origin_ctx,
        ).cookie_secure

    def _device_select_html(
        self,
        *,
        select_id: str,
        devices: list[dict[str, Any]],
        selected_devid: str,
    ) -> str:
        opts = []
        for dev in devices:
            did = dev["devid"]
            label = f'{dev["nickname"]} ({did})' if dev.get("nickname") else did
            sel = " selected" if did == selected_devid else ""
            opts.append(f'<option value="{_esc(did)}"{sel}>{_esc(label)}</option>')
        if not opts:
            opts.append('<option value="">尚無已註冊裝置</option>')
        return f'<select id="{_esc(select_id)}">{"".join(opts)}</select>'

    def _render_login_page(self, origin: ClientOriginContext, headers: Mapping[str, str]) -> PortalHttpResponse:
        sec = origin.cookie_secure
        pre_csrf = resolve_pre_csrf_token(headers, secure=sec)
        cookie_hdr = format_pre_csrf_cookie(pre_csrf, secure=sec)
        return _html_response(
            200,
            _render_shell(title="登入 - 小豹音箱管理後臺", page="login", body_html=LOGIN_BODY_HTML, csrf_token=pre_csrf),
            cookies=[cookie_hdr],
        )

    def _render_register_page(self, origin: ClientOriginContext, headers: Mapping[str, str]) -> PortalHttpResponse:
        sec = origin.cookie_secure
        pre_csrf = resolve_pre_csrf_token(headers, secure=sec)
        cookie_hdr = format_pre_csrf_cookie(pre_csrf, secure=sec)
        return _html_response(
            200,
            _render_shell(title="註冊 - 小豹音箱管理後臺", page="register", body_html=REGISTER_BODY_HTML, csrf_token=pre_csrf),
            cookies=[cookie_hdr],
        )

    def _render_dashboard_page(self, ctx: SessionContext) -> PortalHttpResponse:
        invite_card = ""
        if ctx.role == "owner":
            invite_card = (
                '<section class="card section-gap">'
                "<h2>邀請家人一起使用（管理員專屬）</h2>"
                '<p class="muted">產生單次邀請碼讓家人加入；每位成員登入後可各自管理自己的 AI 與聲音偏好。</p>'
                '<div id="invite-status" class="status-banner hidden"></div>'
                '<div class="actions"><button type="button" id="create-invite-btn" class="btn btn-primary btn-sm">產生單次邀請碼</button></div>'
                '<div id="invite-created-box" class="invite-code-box hidden"></div>'
                '<div id="invite-list" class="section-gap"></div>'
                "</section>"
            )
        body_html = (
            '<main class="container">'
            "<h1>首頁 · 我的小豹音箱</h1>"
            '<div id="dashboard-status" class="status-banner hidden"></div>'
            '<section id="onboarding-card" class="card section-gap">'
            '<details id="onboarding-details" class="onboarding-details" open>'
            '<summary id="onboarding-summary" class="onboarding-summary">'
            '<span class="onboarding-summary-title">歡迎使用！4 步驟快速上手與配對音箱</span>'
            '<span class="muted onboarding-summary-sub">不需 API 金鑰就能用本機語音、音量、報時與鬧鐘；點擊可展開或收合。</span>'
            "</summary>"
            '<div class="onboarding-steps">'
            '<div class="onboarding-step">'
            '<div class="step-title"><strong>步驟 1｜選用方式</strong></div>'
            '<p class="muted">可直接使用「免費本機功能」（音量、報時、藍牙、音樂、鬧鐘與免費本機語音），或選擇連接 Gemini / OpenAI 開啟 AI 智慧對話。</p>'
            '<div class="actions"><a class="btn btn-sm" href="/portal/settings?view=vault">連接 Gemini / OpenAI（選配）</a></div>'
            "</div>"
            '<div class="onboarding-step" id="onboarding-step-pair">'
            '<div class="step-title"><strong>步驟 2｜配對音箱</strong></div>'
            '<p class="muted">對著未綁定的小豹音箱說「配對」，於 5 分鐘內在下方輸入音箱念出的 6 位數字配對碼。</p>'
            '<div id="pair-status" class="status-banner hidden"></div>'
            '<form id="pair-form" class="toolbar">'
            '<div class="field"><label for="pair_code">6 位數配對碼</label>'
            '<input id="pair_code" type="text" inputmode="numeric" maxlength="12" placeholder="123456" required></div>'
            '<button type="submit" class="btn btn-primary btn-sm">綁定音箱</button>'
            "</form>"
            "</div>"
            '<div class="onboarding-step">'
            '<div class="step-title"><strong>步驟 3｜測試音箱</strong></div>'
            '<p class="muted">確認音箱已連上線，按下按鈕就能立刻讓小豹開口打招呼。</p>'
            '<div class="field"><label for="onboarding-device-select">選擇要測試的音箱</label>'
            '<select id="onboarding-device-select"><option value="">尚未配對音箱</option></select></div>'
            '<div class="field"><label for="onboarding-speak-text">試聽問候語</label>'
            '<input id="onboarding-speak-text" type="text" maxlength="200" value="哈囉，我是小豹音箱，已經準備好為您服務！"></div>'
            '<div class="actions">'
            '<button type="button" id="onboarding-test-speak-btn" class="btn btn-primary btn-sm">🔊 讓音箱說一句話</button>'
            '<a id="onboarding-settings-link" class="btn btn-sm" href="/portal/settings">前往聲音與 AI 設定</a>'
            "</div>"
            '<div id="onboarding-speak-status" class="status-banner hidden section-gap-sm"></div>'
            "</div>"
            '<div class="onboarding-step">'
            '<div class="step-title"><strong>步驟 4｜開啟 AI 對話（選配）</strong></div>'
            '<p class="muted">想問天氣以外的百科、聊天或切換雲端音色？貼上 Gemini 或 OpenAI 金鑰後立即生效。</p>'
            '<div class="actions"><a class="btn btn-sm" href="/portal/settings">調整聲音與 AI 設定 →</a></div>'
            "</div>"
            "</div>"
            "</details>"
            "</section>"
            '<div class="device-grid-head section-gap">'
            "<h2>我的小豹音箱</h2>"
            '<button type="button" id="toggle-onboarding-pair-btn" class="btn btn-sm">＋ 配對另一台音箱</button>'
            "</div>"
            '<div id="device-grid" class="grid"></div>'
            f"{invite_card}"
            "</main>"
        )
        return _html_response(
            200,
            _render_shell(
                title="首頁 - 小豹音箱管理",
                page="dashboard",
                body_html=body_html,
                csrf_token=ctx.csrf_token,
                username=ctx.username,
                active_nav="dashboard",
                role=ctx.role,
                ytlite_entitled=ctx.ytlite_entitled,
            ),
        )

    def _render_settings_page(self, ctx: SessionContext, query_params: dict[str, list[str]]) -> PortalHttpResponse:
        devices = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
        requested_devid = (query_params.get("devid") or [""])[0].strip()
        selected = requested_devid if any(d["devid"] == requested_devid for d in devices) else (
            devices[0]["devid"] if devices else ""
        )
        select_html = self._device_select_html(
            select_id="device-select",
            devices=devices,
            selected_devid=selected,
        )
        body_html = render_settings_body_html(select_html=select_html, esc_fn=_esc)
        return _html_response(
            200,
            _render_shell(
                title="聲音與 AI - 小豹音箱管理",
                page="settings",
                body_html=body_html,
                csrf_token=ctx.csrf_token,
                username=ctx.username,
                active_nav="settings",
                role=ctx.role,
                ytlite_entitled=ctx.ytlite_entitled,
            ),
        )

    def _render_history_page(self, ctx: SessionContext, query_params: dict[str, list[str]]) -> PortalHttpResponse:
        devices = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
        requested_devid = (query_params.get("devid") or [""])[0].strip()
        selected = requested_devid if any(d["devid"] == requested_devid for d in devices) else (
            devices[0]["devid"] if devices else ""
        )
        select_html = self._device_select_html(
            select_id="history-device-select",
            devices=devices,
            selected_devid=selected,
        )
        body_html = (
            '<main class="container">'
            "<h1>對話紀錄</h1>"
            '<div id="history-status" class="status-banner hidden"></div>'
            '<div class="card"><div class="toolbar">'
            f'<div class="field"><label for="history-device-select">裝置</label>{select_html}</div>'
            '<form id="history-search-form" class="actions">'
            '<input id="history-query" type="text" placeholder="搜尋關鍵字">'
            '<button type="submit" class="btn btn-primary">搜尋</button>'
            "</form>"
            '<button type="button" id="clear-history-btn" class="btn btn-danger">清除全部紀錄</button>'
            "</div>"
            '<div id="history-list"></div>'
            '<div class="actions">'
            '<button type="button" id="prev-page-btn" class="btn btn-sm">上一頁</button>'
            '<span id="page-info" class="muted"></span>'
            '<button type="button" id="next-page-btn" class="btn btn-sm">下一頁</button>'
            "</div></div></main>"
        )
        return _html_response(
            200,
            _render_shell(
                title="對話紀錄 - 小豹音箱管理後臺",
                page="history",
                body_html=body_html,
                csrf_token=ctx.csrf_token,
                username=ctx.username,
                active_nav="history",
                role=ctx.role,
                ytlite_entitled=ctx.ytlite_entitled,
            ),
        )

    def _serve_static(self, rel_name: str) -> PortalHttpResponse:
        return serve_portal_static(rel_name)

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
        origin = self._resolve_origin(
            hdrs,
            remote_ip=remote_ip,
            is_tls_conn=is_tls_conn,
            origin_ctx=origin_ctx,
        )
        m = (method or "GET").upper()
        split = urllib.parse.urlsplit(raw_path or "/")
        path = split.path or "/"
        qparams = urllib.parse.parse_qs(split.query, keep_blank_values=False)

        allow_put = m == "PUT" and (
            bool(_CREDS_PROVIDER_RX.match(path))
            or bool(_CREDS_SLOT_RX.match(path))
            or path == "/api/portal/admin/ytlite/config"
        )
        if m not in _ALLOWED_METHODS and not allow_put:
            return _json_response(
                405,
                {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}},
            )

        if path.startswith("/portal/static/"):
            if m not in ("GET", "HEAD"):
                return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})
            rel = path[len("/portal/static/") :]
            return self._serve_static(rel)

        try:
            if path.startswith("/api/portal/"):
                self.api_rate_limiter.consume(f"api:{origin.client_ip}")
                return self._handle_api(m, path, qparams, hdrs, body, origin=origin)

            # HTML routes
            if m not in ("GET", "HEAD"):
                return _json_response(405, {"ok": False, "error": {"code": "PORTAL_METHOD_NOT_ALLOWED", "message": "method not allowed"}})
            if path == "/":
                return _redirect("/portal/")
            if path == "/favicon.ico":
                return PortalHttpResponse(
                    status=204,
                    body=b"",
                    content_type="image/x-icon",
                    headers={"Cache-Control": "public, max-age=3600"},
                )
            if path == "/portal/login":
                return self._render_login_page(origin, hdrs)
            if path == "/portal/register":
                return self._render_register_page(origin, hdrs)
            if path not in _PROTECTED_HTML_PATHS:
                raise PortalNotFoundError("PORTAL_NOT_FOUND", "page not found")

            try:
                ctx = require_session(self.runtime.sessions, hdrs)
            except PortalAuthError:
                return _redirect("/portal/login")

            if path in ("/portal", "/portal/"):
                return self._render_dashboard_page(ctx)
            if path == "/portal/settings":
                return self._render_settings_page(ctx, qparams)
            if path == "/portal/history":
                return self._render_history_page(ctx, qparams)
            if path == "/portal/media":
                return handle_media_page(
                    self,
                    ctx,
                    render_shell_fn=_render_shell,
                    html_resp_fn=_html_response,
                )
            if path == "/portal/users":
                return handle_users_page(
                    self,
                    ctx,
                    render_shell_fn=_render_shell,
                    html_resp_fn=_html_response,
                )
            if path == "/portal/ytlite":
                return handle_ytlite_page(
                    self,
                    ctx,
                    render_shell_fn=_render_shell,
                    html_resp_fn=_html_response,
                )
            raise PortalNotFoundError("PORTAL_NOT_FOUND", "page not found")
        except PortalError as exc:
            return _error_response(exc)

    def _handle_api(
        self,
        method: str,
        path: str,
        qparams: dict[str, list[str]],
        headers: Mapping[str, str],
        body: bytes,
        *,
        origin: ClientOriginContext,
    ) -> PortalHttpResponse:
        remote_ip = origin.client_ip
        if path in ("/api/portal/auth/login", "/api/portal/login") and method == "POST":
            verify_pre_login_csrf(
                headers,
                allow_insecure_http_dev=self.runtime.cfg.portal.allow_insecure_http_dev,
            )
            payload = _parse_json_body(body, headers, required=True)
            username = str(payload.get("username") or "")
            password = str(payload.get("password") or "")
            user = self.runtime.auth.login(username, password, remote_ip=remote_ip)
            raw_token, ctx = self.runtime.sessions.create_session(user.user_id, created_ip=remote_ip)
            secure = origin.cookie_secure
            cookie_hdr = format_session_cookie(
                raw_token,
                ttl_s=self.runtime.cfg.portal.session_ttl_s,
                secure=secure,
            )
            return _json_response(
                200,
                {
                    "ok": True,
                    "user": {
                        "user_id": user.user_id,
                        "username": user.username,
                        "role": user.role,
                        "ytlite_entitled": user.ytlite_entitled,
                    },
                    "csrf_token": ctx.csrf_token,
                },
                cookies=[cookie_hdr, *format_clear_pre_csrf_cookies(secure=secure)],
            )

        if path in ("/api/portal/auth/register", "/api/portal/register") and method == "POST":
            verify_pre_login_csrf(
                headers,
                allow_insecure_http_dev=self.runtime.cfg.portal.allow_insecure_http_dev,
            )
            payload = _parse_json_body(body, headers, required=True)
            invite_code = str(payload.get("invite_code") or "")
            username = str(payload.get("username") or "")
            password = str(payload.get("password") or "")
            user = self.runtime.auth.register_with_invite(
                invite_code=invite_code,
                username=username,
                password=password,
                remote_ip=remote_ip,
            )
            return _json_response(
                201,
                {
                    "ok": True,
                    "user": {
                        "user_id": user.user_id,
                        "username": user.username,
                        "role": user.role,
                        "ytlite_entitled": user.ytlite_entitled,
                    },
                },
            )

        ctx = require_session(self.runtime.sessions, headers)
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            verify_csrf(ctx, headers, log_fn=self._log_fn, route=path)

        users_resp = handle_users_api(
            self,
            ctx,
            method,
            path,
            qparams,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if users_resp is not None:
            return users_resp

        media_resp = handle_media_api(
            self,
            ctx,
            method,
            path,
            qparams,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if media_resp is not None:
            return media_resp

        ytlite_resp = handle_ytlite_api(
            self,
            ctx,
            method,
            path,
            qparams,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if ytlite_resp is not None:
            return ytlite_resp

        if path == "/api/portal/admin/invites":
            if method == "GET":
                invites = self.runtime.auth.list_invites(actor_user_id=ctx.user_id)
                return _json_response(200, {"ok": True, "invites": invites})
            if method == "POST":
                payload = _parse_json_body(body, headers, required=False)
                raw_ttl = payload.get("ttl_s", 7 * 86400)
                try:
                    ttl_s = int(raw_ttl)
                except (TypeError, ValueError) as exc:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "ttl_s must be an integer") from exc
                inv = self.runtime.auth.create_invite(created_by_user_id=ctx.user_id, ttl_s=ttl_s)
                return _json_response(201, {"ok": True, "invite": inv})

        creds_resp = handle_credentials_api(
            self,
            ctx,
            method,
            path,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if creds_resp is not None:
            return creds_resp

        box_resp = handle_box_controls_api(
            self,
            ctx,
            method,
            path,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if box_resp is not None:
            return box_resp

        mqtt_resp = handle_mqtt_api(
            self,
            ctx,
            method,
            path,
            body,
            headers,
            parse_json_fn=_parse_json_body,
            json_resp_fn=_json_response,
        )
        if mqtt_resp is not None:
            return mqtt_resp

        if path == "/api/portal/tts/preview" and method == "POST":
            self.tts_preview_limiter.consume(f"tts-preview:{ctx.user_id}")
            payload = _parse_json_body(body, headers, required=False)
            audio_bytes, ctype, _meta = self.runtime.synthesize_tts_preview(
                user_id=ctx.user_id,
                host_quota_entitled=False,
                devid=str(payload.get("devid") or ""),
                voice=str(payload.get("voice") or ""),
                speed=payload.get("speed"),
                tts_provider=str(payload.get("tts_provider") or ""),
                text=str(payload.get("text") or ""),
            )
            return PortalHttpResponse(
                status=200,
                body=audio_bytes,
                content_type=ctype,
                headers={"Cache-Control": "no-store"},
            )

        if path in ("/api/portal/auth/logout", "/api/portal/logout") and method == "POST":
            self.runtime.sessions.revoke_user_sessions(ctx.user_id)
            secure = origin.cookie_secure
            return _json_response(
                200,
                {"ok": True},
                cookies=format_clear_session_cookies(secure=secure),
            )

        if path in ("/api/portal/auth/me", "/api/portal/me") and method == "GET":
            return _json_response(
                200,
                {
                    "ok": True,
                    "user": {
                        "user_id": ctx.user_id,
                        "username": ctx.username,
                        "role": ctx.role,
                        "ytlite_entitled": ctx.ytlite_entitled,
                    },
                    "csrf_token": ctx.csrf_token,
                },
            )

        if path == "/api/portal/devices" and method == "GET":
            items = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
            broker = getattr(self.runtime, "mqtt_broker", None)
            for it in items:
                devid = it["devid"]
                routing = self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid)
                mqtt_on = bool(broker.is_device_online(devid)) if broker is not None else False
                sub_fn = getattr(broker, "is_device_subscribed", None)
                mqtt_sub = bool(sub_fn(devid)) if (mqtt_on and callable(sub_fn)) else mqtt_on
                it["mqtt_online"] = mqtt_on and mqtt_sub
                it["mqtt_connected"] = mqtt_on
                it["mqtt_subscribed"] = mqtt_sub
                it["llm_source"] = str((routing.get("llm") or {}).get("source") or "zero_ai")
                it["tts_source"] = str((routing.get("tts") or {}).get("source") or "sherpa_local")
            return _json_response(200, {"ok": True, "devices": items})

        if path == "/api/portal/devices/pair" and method == "POST":
            payload = _parse_json_body(body, headers, required=True)
            code = str(payload.get("code") or "")
            claim = self.runtime.pairing.claim_device_code(
                user_id=ctx.user_id,
                code=code,
                client_ip=remote_ip,
            )
            return _json_response(200, {"ok": True, "device": claim.to_dict()})

        m = _DEV_TRANSFER_RX.match(path)
        if m:
            devid = urllib.parse.unquote(m.group(1))
            if method == "POST":
                payload = _parse_json_body(body, headers, required=False)
                raw_ttl = payload.get("ttl_s", 600)
                if raw_ttl is None:
                    raw_ttl = 600
                rec = self.runtime.registry.open_transfer_window(
                    devid,
                    actor_user_id=ctx.user_id,
                    ttl_s=raw_ttl,
                )
                issue = self.runtime.pairing.issue_transfer_code(
                    rec.devid,
                    actor_user_id=ctx.user_id,
                    expires_at=rec.transfer_allowed_until,
                )
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "devid": rec.devid,
                        "transfer_allowed_until": rec.transfer_allowed_until,
                        "transfer_code": issue.code,
                        "transfer_code_ttl_s": issue.ttl_s,
                    },
                )
            if method == "DELETE":
                rec = self.runtime.registry.cancel_transfer_window(
                    devid,
                    actor_user_id=ctx.user_id,
                )
                return _json_response(200, {"ok": True, "devid": rec.devid})

        m = _DEV_UNBIND_RX.match(path)
        if m and method == "POST":
            devid = urllib.parse.unquote(m.group(1))
            self.runtime.registry.unbind_device(devid, actor_user_id=ctx.user_id)
            return _json_response(200, {"ok": True, "devid": devid, "unbound": True})

        m = _DEV_STATUS_RX.match(path)
        if m and method == "GET":
            devid = urllib.parse.unquote(m.group(1))
            snap = self.runtime.telemetry.get_device_dashboard(user_id=ctx.user_id, devid=devid)
            return _json_response(200, {"ok": True, "device": snap.to_dict()})

        m = _DEV_SETTINGS_RX.match(path)
        if m:
            devid = urllib.parse.unquote(m.group(1))
            if method == "GET":
                pol = self.runtime.settings.get_settings_for_user(user_id=ctx.user_id, devid=devid)
                routing = self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid)
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "devid": devid,
                        "settings": pol.to_dict(),
                        "routing": routing,
                        "options": {
                            "counties": list(CANONICAL_LOCATIONS),
                            "vertex_models": list(ALLOWED_VERTEX_LLM_MODELS),
                            "llm_providers": list(ALLOWED_SETTINGS_PROVIDERS),
                            "tts_providers": list(ALLOWED_TTS_PROVIDERS),
                            "tts_voices": [
                                {"id": vid, "label": vlabel, "default": vid == "Kore"}
                                for vid, vlabel in GEMINI_TTS_VOICES
                            ],
                            "byok_providers": list(ALLOWED_BYOK_PROVIDERS),
                            "provider_kinds": list(ALLOWED_PROVIDER_KINDS),
                            "locales": list(ALLOWED_LOCALES),
                            "zero_ai_control_keys": list(ZERO_AI_CONTROL_KEYS),
                        },
                    },
                )
            if method in ("PATCH", "POST"):
                payload = _parse_json_body(body, headers, required=True)
                pol = self.runtime.settings.update_settings(
                    user_id=ctx.user_id,
                    devid=devid,
                    updates=payload,
                )
                routing = self.runtime.get_routing_summary(user_id=ctx.user_id, devid=devid)
                resp_obj: dict[str, Any] = {"ok": True, "devid": devid, "settings": pol.to_dict(), "routing": routing}
                if "dnd_config" in payload:
                    resp_obj["mqtt_push"] = try_push_dnd(self.runtime, devid=devid, dnd_config=pol.dnd_config)
                return _json_response(200, resp_obj)

        m = _DEV_HISTORY_TURN_RX.match(path)
        if m and method == "DELETE":
            devid = urllib.parse.unquote(m.group(1))
            turn_id = urllib.parse.unquote(m.group(2))
            deleted = self.runtime.history.delete_turn(user_id=ctx.user_id, devid=devid, turn_id=turn_id)
            if not deleted:
                raise PortalNotFoundError("PORTAL_TURN_NOT_FOUND", "turn record not found")
            return _json_response(200, {"ok": True, "deleted": True, "turn_id": turn_id})

        m = _DEV_HISTORY_RX.match(path)
        if m:
            devid = urllib.parse.unquote(m.group(1))
            if method == "GET":
                q = (qparams.get("q") or [""])[0]
                try:
                    limit = int((qparams.get("limit") or ["50"])[0])
                    offset = int((qparams.get("offset") or ["0"])[0])
                except ValueError as exc:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "limit and offset must be integers") from exc
                rows, total = self.runtime.history.search(
                    user_id=ctx.user_id,
                    devid=devid,
                    query=q,
                    limit=limit,
                    offset=offset,
                )
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "devid": devid,
                        "total": total,
                        "limit": max(1, min(100, limit)),
                        "offset": max(0, offset),
                        "items": [r.to_dict() for r in rows],
                    },
                )
            if method == "DELETE":
                cnt = self.runtime.history.clear_device(user_id=ctx.user_id, devid=devid)
                return _json_response(200, {"ok": True, "devid": devid, "deleted_count": cnt})

        raise PortalNotFoundError("PORTAL_NOT_FOUND", "endpoint not found")


def register_portal_routes(router: PortalRouter) -> PortalRouter:
    """Explicit registration hook exported per A1 module contract."""
    return router

