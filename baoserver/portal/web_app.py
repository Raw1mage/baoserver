"""PortalRouter SSR HTML + secure JSON API HTTP server (A1)."""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import os
import re
import ssl
import threading
from typing import Any, Mapping
import urllib.parse

from baoserver.agent.llm_direct import ALLOWED_VERTEX_LLM_MODELS
from baoserver.agent.tools.weather import CANONICAL_LOCATIONS
from baoserver.portal.auth import SlidingWindowRateLimiter
from baoserver.portal.crypto import ALLOWED_BYOK_PROVIDERS
from baoserver.portal.db import (
    PortalAuthError,
    PortalError,
    PortalNotFoundError,
    PortalValidationError,
)
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.settings import (
    ALLOWED_SETTINGS_PROVIDERS,
    ALLOWED_TTS_PROVIDERS,
    GEMINI_TTS_VOICES,
)
from baoserver.portal.sessions import (
    SessionContext,
    format_clear_pre_csrf_cookies,
    format_clear_session_cookies,
    format_pre_csrf_cookie,
    format_session_cookie,
    request_is_https,
    require_session,
    resolve_pre_csrf_token,
    verify_csrf,
    verify_pre_login_csrf,
)
from baoserver.portal.ytlite_routes import handle_ytlite_api, handle_ytlite_page

MAX_JSON_BODY_BYTES = 65536
_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_ALLOWED_STATIC: dict[str, str] = {
    "app.js": "application/javascript; charset=utf-8",
    "ytlite.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}
_PROTECTED_HTML_PATHS = frozenset({"/portal", "/portal/", "/portal/settings", "/portal/history", "/portal/ytlite"})
_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PATCH", "DELETE"})

_DEV_STATUS_RX = re.compile(r"^/api/portal/devices/([^/]+)/status$")
_DEV_SETTINGS_RX = re.compile(r"^/api/portal/devices/([^/]+)/settings$")
_DEV_TRANSFER_RX = re.compile(r"^/api/portal/devices/([^/]+)/transfer-window$")
_DEV_UNBIND_RX = re.compile(r"^/api/portal/devices/([^/]+)/unbind$")
_DEV_HISTORY_RX = re.compile(r"^/api/portal/devices/([^/]+)/history$")
_DEV_HISTORY_TURN_RX = re.compile(r"^/api/portal/devices/([^/]+)/history/([^/]+)$")
_CREDS_PROVIDER_RX = re.compile(r"^/api/portal/credentials/([^/]+)$")

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

_LLM_PROVIDER_LABELS: dict[str, str] = {
    "auto": "auto · 自動（跟隨主機預設）",
    "vertex": "vertex · 主機 Vertex AI (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（自備 BYOK）",
    "openai": "openai · OpenAI 官方端點（自備 BYOK）",
    "openai_compat": "openai_compat · OpenAI 相容端點（自備 Base URL / BYOK）",
}

_TTS_PROVIDER_LABELS: dict[str, str] = {
    "auto": "auto · 自動（依帳號權限與主機/BYOK 規則）",
    "vertex_cmsgw": "vertex_cmsgw · 主機 Vertex AI TTS (cmsgw)",
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio TTS（自備 BYOK）",
}

_BYOK_PROVIDER_LABELS: dict[str, str] = {
    "gemini_ai_studio": "gemini_ai_studio · Gemini AI Studio（LLM + TTS）",
    "openai": "openai · OpenAI 官方端點",
    "openai_compat": "openai_compat · OpenAI 相容自訂端點",
}


@dataclass
class PortalHttpResponse:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] | None = None
    cookies: list[str] | None = None


def _json_response(
    status: int,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    cookies: list[str] | None = None,
) -> PortalHttpResponse:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return PortalHttpResponse(
        status=status,
        body=body,
        content_type="application/json; charset=utf-8",
        headers=headers,
        cookies=cookies,
    )


def _error_response(exc: PortalError) -> PortalHttpResponse:
    hdrs: dict[str, str] = {}
    if exc.retry_after is not None:
        hdrs["Retry-After"] = str(exc.retry_after)
    return _json_response(
        exc.http_status,
        {
            "ok": False,
            "error": {
                "code": exc.code,
                "message": exc.message,
            },
        },
        headers=hdrs or None,
    )


def _html_response(
    status: int,
    html_text: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: list[str] | None = None,
) -> PortalHttpResponse:
    return PortalHttpResponse(
        status=status,
        body=html_text.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        headers=headers,
        cookies=cookies,
    )


def _redirect(location: str) -> PortalHttpResponse:
    return PortalHttpResponse(
        status=302,
        body=b"",
        content_type="text/plain; charset=utf-8",
        headers={"Location": location},
    )


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _render_shell(
    *,
    title: str,
    page: str,
    body_html: str,
    csrf_token: str = "",
    username: str = "",
    active_nav: str = "",
    role: str = "",
) -> str:
    nav_html = ""
    if username:
        links = [
            ("dashboard", "/portal/", "裝置總覽"),
            ("settings", "/portal/settings", "系統設定"),
            ("history", "/portal/history", "對話紀錄"),
        ]
        if (role or "").strip().lower() == "owner":
            links.append(("ytlite", "/portal/ytlite", "ytlite 媒體"))
        items = []
        for key, href, label in links:
            cls = ' class="active"' if key == active_nav else ""
            items.append(f'<a href="{href}"{cls}>{_esc(label)}</a>')
        items.append(f'<span class="muted">{_esc(username)}</span>')
        items.append('<button type="button" id="logout-btn" class="btn btn-sm">登出</button>')
        nav_html = f'<nav class="nav">{"".join(items)}</nav>'
    topbar = (
        '<header class="topbar"><div class="topbar-inner">'
        '<a class="brand" href="/portal/">小豹音箱管理後臺</a>'
        f"{nav_html}</div></header>"
    )
    return (
        "<!doctype html>\n"
        '<html lang="zh-Hant">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'  <meta name="csrf-token" content="{_esc(csrf_token)}">\n'
        f"  <title>{_esc(title)}</title>\n"
        '  <link rel="stylesheet" href="/portal/static/style.css?v=5">\n'
        "</head>\n"
        f'<body data-page="{_esc(page)}">\n'
        f"{topbar}\n"
        f"{body_html}\n"
        '<script type="module" src="/portal/static/app.js?v=5"></script>\n'
        "</body>\n"
        "</html>\n"
    )


def _get_header(headers: Mapping[str, str], target: str) -> str:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return str(v or "")
    return ""


def _parse_json_body(body: bytes, headers: Mapping[str, str], *, required: bool = True) -> dict[str, Any]:
    if not body:
        if required:
            raise PortalValidationError("PORTAL_EMPTY_BODY", "request body must be a JSON object")
        return {}
    if len(body) > MAX_JSON_BODY_BYTES:
        raise PortalError("PORTAL_BODY_TOO_LARGE", "request body too large", http_status=413)
    ctype = _get_header(headers, "Content-Type").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise PortalError(
            "PORTAL_UNSUPPORTED_MEDIA_TYPE",
            "Content-Type must be application/json",
            http_status=415,
        )
    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise PortalValidationError("PORTAL_INVALID_JSON", "malformed JSON request body") from exc
    if not isinstance(parsed, dict):
        raise PortalValidationError("PORTAL_INVALID_JSON", "JSON body must be an object")
    return parsed


class PortalRouter:
    """Framework-free request dispatcher for Portal SSR UI and tenant-isolated JSON APIs."""

    def __init__(
        self,
        runtime: PortalRuntime,
        *,
        api_rate_limiter: SlidingWindowRateLimiter | None = None,
        tts_preview_limiter: SlidingWindowRateLimiter | None = None,
        cred_test_limiter: SlidingWindowRateLimiter | None = None,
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
        self._log_fn = log_fn

    def _cookie_secure(self, headers: Mapping[str, str], *, is_tls_conn: bool) -> bool:
        if not self.runtime.cfg.portal.allow_insecure_http_dev:
            return True
        return request_is_https(headers, is_tls_conn=is_tls_conn)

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

    def _render_login_page(self, headers: Mapping[str, str], *, is_tls_conn: bool) -> PortalHttpResponse:
        sec = self._cookie_secure(headers, is_tls_conn=is_tls_conn)
        pre_csrf = resolve_pre_csrf_token(headers, secure=sec)
        cookie_hdr = format_pre_csrf_cookie(pre_csrf, secure=sec)
        body_html = (
            '<main class="login-wrap"><div class="card">'
            "<h1>登入小豹管理後臺</h1>"
            '<p class="muted">管理音箱語音參數、模型與對話紀錄。</p>'
            '<div id="login-status" class="status-banner hidden"></div>'
            '<form id="login-form">'
            '<div class="field"><label for="username">帳號</label>'
            '<input id="username" name="username" type="text" autocomplete="username" required></div>'
            '<div class="field"><label for="password">密碼</label>'
            '<input id="password" name="password" type="password" autocomplete="current-password" required></div>'
            '<div class="actions"><button type="submit" class="btn btn-primary">登入</button>'
            '<a class="btn" href="/portal/register">使用邀請碼註冊</a></div>'
            "</form></div></main>"
        )
        return _html_response(
            200,
            _render_shell(title="登入 - 小豹音箱管理後臺", page="login", body_html=body_html, csrf_token=pre_csrf),
            cookies=[cookie_hdr],
        )

    def _render_register_page(self, headers: Mapping[str, str], *, is_tls_conn: bool) -> PortalHttpResponse:
        sec = self._cookie_secure(headers, is_tls_conn=is_tls_conn)
        pre_csrf = resolve_pre_csrf_token(headers, secure=sec)
        cookie_hdr = format_pre_csrf_cookie(pre_csrf, secure=sec)
        body_html = (
            '<main class="login-wrap"><div class="card">'
            "<h1>註冊小豹管理帳號</h1>"
            '<p class="muted">目前僅開放受邀註冊，註冊完成後請綁定您的自備 API 金鑰（BYOK）。</p>'
            '<div id="register-status" class="status-banner hidden"></div>'
            '<form id="register-form">'
            '<div class="field"><label for="invite_code">邀請碼</label>'
            '<input id="invite_code" name="invite_code" type="text" autocomplete="off" required placeholder="BAO-XXXX-XXXX-XXXX"></div>'
            '<div class="field"><label for="reg_username">帳號（3–64 位小寫英文、數字或 ._-）</label>'
            '<input id="reg_username" name="username" type="text" autocomplete="username" required></div>'
            '<div class="field"><label for="reg_password">密碼（至少 8 字元）</label>'
            '<input id="reg_password" name="password" type="password" autocomplete="new-password" required></div>'
            '<div class="field"><label for="reg_confirm">確認密碼</label>'
            '<input id="reg_confirm" name="confirm_password" type="password" autocomplete="new-password" required></div>'
            '<div class="actions"><button type="submit" class="btn btn-primary">註冊</button>'
            '<a class="btn" href="/portal/login">返回登入</a></div>'
            "</form></div></main>"
        )
        return _html_response(
            200,
            _render_shell(title="註冊 - 小豹音箱管理後臺", page="register", body_html=body_html, csrf_token=pre_csrf),
            cookies=[cookie_hdr],
        )

    def _render_dashboard_page(self, ctx: SessionContext) -> PortalHttpResponse:
        quota_notice = ""
        if not ctx.host_quota_entitled:
            quota_notice = (
                '<div class="status-banner warn">'
                '您的帳號需於「<a href="/portal/settings#byok-card">系統設定 → BYOK 金鑰</a>」設定自備 API 金鑰後才可進行 AI 語音對話。'
                "</div>"
            )
        invite_card = ""
        if ctx.role == "owner":
            invite_card = (
                '<section class="card section-gap">'
                "<h2>成員邀請碼管理（僅限 Owner）</h2>"
                '<p class="muted">邀請碼為單次使用，註冊帳號將強制採用 BYOK 配額隔離（不共用主機額度）。</p>'
                '<div id="invite-status" class="status-banner hidden"></div>'
                '<div class="actions"><button type="button" id="create-invite-btn" class="btn btn-primary btn-sm">產生單次邀請碼</button></div>'
                '<div id="invite-created-box" class="invite-code-box hidden"></div>'
                '<div id="invite-list" class="section-gap"></div>'
                "</section>"
            )
        body_html = (
            '<main class="container">'
            "<h1>裝置總覽</h1>"
            f"{quota_notice}"
            '<div id="dashboard-status" class="status-banner hidden"></div>'
            '<section class="card section-gap">'
            "<h2>語音配對新音箱（免 ADB）</h2>"
            '<p class="muted">對著未綁定的小豹音箱說「配對」，於 5 分鐘內輸入音箱播報的 6 位數字配對碼。</p>'
            '<div id="pair-status" class="status-banner hidden"></div>'
            '<form id="pair-form" class="toolbar">'
            '<div class="field"><label for="pair_code">6 位數配對碼</label>'
            '<input id="pair_code" type="text" inputmode="numeric" maxlength="12" placeholder="123456" required></div>'
            '<button type="submit" class="btn btn-primary">綁定音箱</button>'
            "</form></section>"
            '<div id="device-grid" class="grid"></div>'
            f"{invite_card}"
            "</main>"
        )
        return _html_response(
            200,
            _render_shell(
                title="裝置總覽 - 小豹音箱管理後臺",
                page="dashboard",
                body_html=body_html,
                csrf_token=ctx.csrf_token,
                username=ctx.username,
                active_nav="dashboard",
                role=ctx.role,
            ),
        )

    def _render_settings_page(self, ctx: SessionContext, query_params: dict[str, list[str]]) -> PortalHttpResponse:
        devices = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
        requested_devid = (query_params.get("devid") or [""])[0].strip()
        selected = requested_devid if any(d["devid"] == requested_devid for d in devices) else (
            devices[0]["devid"] if devices else ""
        )
        county_opts = "".join(
            f'<option value="{_esc(c)}">{_esc(c)}</option>' for c in CANONICAL_LOCATIONS
        )
        model_opts = "".join(
            f'<option value="{_esc(m)}"></option>' for m in ALLOWED_VERTEX_LLM_MODELS
        )
        provider_opts = "".join(
            f'<option value="{_esc(p)}">{_esc(_LLM_PROVIDER_LABELS.get(p, p))}</option>'
            for p in ALLOWED_SETTINGS_PROVIDERS
        )
        tts_provider_opts = "".join(
            f'<option value="{_esc(p)}">{_esc(_TTS_PROVIDER_LABELS.get(p, p))}</option>'
            for p in ALLOWED_TTS_PROVIDERS
        )
        voice_opts = "".join(
            f'<option value="{_esc(vid)}">{_esc(vlabel)}</option>'
            for vid, vlabel in GEMINI_TTS_VOICES
        ) + '<option value="__custom__">自訂音色名稱…</option>'
        byok_opts = "".join(
            f'<option value="{_esc(p)}">{_esc(_BYOK_PROVIDER_LABELS.get(p, p))}</option>'
            for p in ALLOWED_BYOK_PROVIDERS
        )
        select_html = self._device_select_html(
            select_id="device-select",
            devices=devices,
            selected_devid=selected,
        )
        body_html = (
            '<main class="container">'
            "<h1>音箱系統設定</h1>"
            '<div id="settings-status" class="status-banner hidden"></div>'
            '<section id="routing-card" class="card">'
            '<div class="card-head">'
            "<h2>目前生效路由與帳號來源</h2>"
            '<span id="routing-account-badge" class="badge badge-off">載入中</span>'
            "</div>"
            f'<div class="field"><label for="device-select">選擇裝置</label>{select_html}</div>'
            '<div id="routing-summary" class="routing-grid">'
            '<div class="routing-box">'
            '<div class="routing-head"><strong>LLM 推論路由</strong><span id="routing-llm-badge" class="badge badge-off">-</span></div>'
            '<div id="routing-llm-source" class="muted">請選擇裝置以檢視生效路由</div>'
            '<div id="routing-llm-model" class="routing-detail"></div>'
            "</div>"
            '<div class="routing-box">'
            '<div class="routing-head"><strong>TTS 語音合成路由</strong><span id="routing-tts-badge" class="badge badge-off">-</span></div>'
            '<div id="routing-tts-source" class="muted">請選擇裝置以檢視生效路由</div>'
            '<div id="routing-tts-voice" class="routing-detail"></div>'
            "</div>"
            "</div>"
            "</section>"
            '<div class="card">'
            '<form id="settings-form">'
            '<div class="field"><label for="nickname">裝置暱稱</label>'
            '<input id="nickname" type="text" maxlength="64" placeholder="例如：客廳小豹"></div>'
            '<div class="field"><label for="tts_provider">TTS 語音提供者</label>'
            f'<select id="tts_provider">{tts_provider_opts}</select></div>'
            '<div class="field"><label for="tts_voice_select">TTS 語音音色（Gemini 2.5 Flash 30 種預設音色或自訂）</label>'
            f'<select id="tts_voice_select">{voice_opts}</select>'
            '<input id="tts_voice_custom" type="text" maxlength="64" class="hidden section-gap-sm" placeholder="輸入自訂音色 ID（僅限英數字、_ 與 -）">'
            '<div class="tts-preview-bar">'
            '<input id="tts_preview_text" type="text" maxlength="80" placeholder="你好，我是小豹，這是目前選擇的語音音色試聽。">'
            '<button type="button" id="tts-preview-btn" class="btn btn-sm">🔊 試聽音色</button>'
            "</div>"
            '<div id="tts-preview-status" class="muted"></div>'
            '<audio id="tts-preview-audio" controls class="hidden preview-audio"></audio>'
            "</div>"
            '<div class="field"><label for="tts_speed">語速倍率 (0.5 - 2.0)</label>'
            '<input id="tts_speed" type="number" step="0.05" min="0.5" max="2.0" required></div>'
            '<div class="field"><label for="llm_provider">LLM 提供者</label>'
            f'<select id="llm_provider">{provider_opts}</select></div>'
            '<div class="field"><label for="llm_model">LLM 模型（選擇 BYOK 時留空可套用該金鑰之預設模型）</label>'
            f'<input id="llm_model" type="text" list="vertex-models-list" placeholder="留空則使用 BYOK 預設模型或系統預設"><datalist id="vertex-models-list">{model_opts}</datalist>'
            '<div id="llm-model-byok-row" class="hint-row hidden">'
            '<span id="llm-model-byok-hint" class="muted"></span>'
            '<button type="button" id="apply-byok-model-btn" class="btn btn-sm">套用預設模型</button>'
            "</div></div>"
            '<div class="field"><label for="default_county">預設天氣縣市</label>'
            f'<select id="default_county">{county_opts}</select></div>'
            '<div class="field"><label for="system_prompt">自訂系統提示詞（留空則使用系統預設）</label>'
            '<textarea id="system_prompt" maxlength="4000"></textarea></div>'
            '<div class="checkbox-row">'
            '<input id="save_history" type="checkbox">'
            '<label for="save_history">儲存語音對話紀錄（關閉後不寫入逐字稿與回覆內容）</label>'
            "</div>"
            '<div class="actions"><button type="submit" class="btn btn-primary">儲存設定</button></div>'
            "</form></div>"
            '<section id="byok-card" class="card section-gap">'
            "<h2>自備 API 金鑰（BYOK，AES-256-GCM 加密儲存）</h2>"
            '<p class="muted">金鑰以個人帳號隔離加密，儲存後僅顯示遮罩末四碼，絕不回傳明文。支援 Gemini AI Studio（含 TTS）與 OpenAI 相容端點。</p>'
            '<div id="byok-status" class="status-banner hidden"></div>'
            '<div class="curl-box">'
            '<label for="byok_curl_input">貼上 curl 指令快速解析（100% 瀏覽器本機解析，不送出原始指令且解析後立即清除）</label>'
            '<textarea id="byok_curl_input" placeholder="貼上 curl https://api.openai.com/v1/chat/completions -H \'Authorization: Bearer sk-...\' -d \'{\"model\":\"gpt-4o-mini\"}\'"></textarea>'
            '<div class="actions"><button type="button" id="byok-curl-parse-btn" class="btn btn-sm">解析 curl 並填入</button></div>'
            "</div>"
            '<form id="byok-form">'
            '<div class="field"><label for="byok_provider">API 提供者</label>'
            f'<select id="byok_provider">{byok_opts}</select></div>'
            '<div class="field"><label for="byok_label">自訂帳號 / 備註名稱（選填，最多 64 字）</label>'
            '<input id="byok_label" type="text" maxlength="64" placeholder="例如：公司 OneAPI、個人 AI Studio"></div>'
            '<div class="field"><label for="byok_base_url">自訂 Base URL（openai_compat 必填，其餘可留空）</label>'
            '<input id="byok_base_url" type="url" placeholder="https://api.openai.com/v1"></div>'
            '<div class="field"><label for="byok_default_model">預設模型（選填，例如 gpt-4o-mini、gemini-2.5-flash）</label>'
            '<input id="byok_default_model" type="text" maxlength="128" placeholder="選填：未覆寫裝置模型時自動使用"></div>'
            '<div class="field"><label for="byok_api_key">API 金鑰</label>'
            '<input id="byok_api_key" type="password" autocomplete="off" required placeholder="輸入金鑰後將加密儲存"></div>'
            '<div class="actions">'
            '<button type="submit" class="btn btn-primary">儲存金鑰</button>'
            '<button type="button" id="byok-test-btn" class="btn">測試連線</button>'
            "</div>"
            "</form>"
            '<div id="byok-list" class="section-gap"></div>'
            "</section></main>"
        )
        return _html_response(
            200,
            _render_shell(
                title="系統設定 - 小豹音箱管理後臺",
                page="settings",
                body_html=body_html,
                csrf_token=ctx.csrf_token,
                username=ctx.username,
                active_nav="settings",
                role=ctx.role,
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
            ),
        )

    def _serve_static(self, rel_name: str) -> PortalHttpResponse:
        if rel_name not in _ALLOWED_STATIC:
            return _json_response(404, {"ok": False, "error": {"code": "PORTAL_NOT_FOUND", "message": "not found"}})
        full = os.path.realpath(os.path.join(_STATIC_DIR, rel_name))
        root_real = os.path.realpath(_STATIC_DIR)
        if not full.startswith(root_real + os.sep) or not os.path.isfile(full):
            return _json_response(404, {"ok": False, "error": {"code": "PORTAL_NOT_FOUND", "message": "not found"}})
        with open(full, "rb") as f:
            data = f.read()
        return PortalHttpResponse(
            status=200,
            body=data,
            content_type=_ALLOWED_STATIC[rel_name],
            headers={"Cache-Control": "public, max-age=300"},
        )

    def handle(
        self,
        method: str,
        raw_path: str,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        *,
        remote_ip: str = "127.0.0.1",
        is_tls_conn: bool = False,
    ) -> PortalHttpResponse:
        """Dispatch one HTTP request and return PortalHttpResponse with security headers."""
        hdrs = headers or {}
        m = (method or "GET").upper()
        split = urllib.parse.urlsplit(raw_path or "/")
        path = split.path or "/"
        qparams = urllib.parse.parse_qs(split.query, keep_blank_values=False)

        allow_put = m == "PUT" and (
            bool(_CREDS_PROVIDER_RX.match(path)) or path == "/api/portal/admin/ytlite/config"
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
                self.api_rate_limiter.consume(f"api:{remote_ip}")
                return self._handle_api(m, path, qparams, hdrs, body, remote_ip=remote_ip, is_tls_conn=is_tls_conn)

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
                return self._render_login_page(hdrs, is_tls_conn=is_tls_conn)
            if path == "/portal/register":
                return self._render_register_page(hdrs, is_tls_conn=is_tls_conn)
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
        remote_ip: str,
        is_tls_conn: bool,
    ) -> PortalHttpResponse:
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
            secure = self._cookie_secure(headers, is_tls_conn=is_tls_conn)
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
                        "host_quota_entitled": user.host_quota_entitled,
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
                        "host_quota_entitled": user.host_quota_entitled,
                    },
                },
            )

        ctx = require_session(self.runtime.sessions, headers)
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            verify_csrf(ctx, headers, log_fn=self._log_fn, route=path)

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

        if path == "/api/portal/credentials" and method == "GET":
            creds = [c.to_dict() for c in self.runtime.credentials.list_masked_credentials(ctx.user_id)]
            return _json_response(200, {"ok": True, "credentials": creds})

        if path == "/api/portal/credentials/test" and method == "POST":
            self.cred_test_limiter.consume(f"cred-test:{ctx.user_id}")
            payload = _parse_json_body(body, headers, required=True)
            res = self.runtime.test_byok_credential(
                user_id=ctx.user_id,
                provider_id=str(payload.get("provider_id") or ""),
                api_key=str(payload.get("api_key") or ""),
                base_url=str(payload.get("base_url") or ""),
                model=str(payload.get("model") or ""),
            )
            return _json_response(200, res)

        if path == "/api/portal/tts/preview" and method == "POST":
            self.tts_preview_limiter.consume(f"tts-preview:{ctx.user_id}")
            payload = _parse_json_body(body, headers, required=False)
            audio_bytes, ctype, _meta = self.runtime.synthesize_tts_preview(
                user_id=ctx.user_id,
                host_quota_entitled=ctx.host_quota_entitled,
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

        m = _CREDS_PROVIDER_RX.match(path)
        if m:
            provider_id = urllib.parse.unquote(m.group(1))
            if method == "PUT":
                payload = _parse_json_body(body, headers, required=True)
                api_key = str(payload.get("api_key") or "")
                base_url = str(payload.get("base_url") or "")
                label = str(payload.get("label") or "")
                default_model = str(payload.get("default_model") or "")
                saved = self.runtime.credentials.save_credential(
                    user_id=ctx.user_id,
                    provider_id=provider_id,
                    api_key=api_key,
                    base_url=base_url,
                    label=label,
                    default_model=default_model,
                )
                return _json_response(200, {"ok": True, "credential": saved.to_dict()})
            if method == "DELETE":
                self.runtime.credentials.delete_credential(user_id=ctx.user_id, provider_id=provider_id)
                return _json_response(200, {"ok": True, "deleted": True, "provider_id": provider_id})

        if path in ("/api/portal/auth/logout", "/api/portal/logout") and method == "POST":
            self.runtime.sessions.revoke_user_sessions(ctx.user_id)
            secure = self._cookie_secure(headers, is_tls_conn=is_tls_conn)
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
                        "host_quota_entitled": ctx.host_quota_entitled,
                    },
                    "csrf_token": ctx.csrf_token,
                },
            )

        if path == "/api/portal/devices" and method == "GET":
            items = [d.to_dict() for d in self.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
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
                return _json_response(
                    200,
                    {
                        "ok": True,
                        "devid": rec.devid,
                        "transfer_allowed_until": rec.transfer_allowed_until,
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
                return _json_response(
                    200,
                    {"ok": True, "devid": devid, "settings": pol.to_dict(), "routing": routing},
                )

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


def serve_portal(
    host: str,
    port: int,
    runtime: PortalRuntime,
    *,
    certfile: str = "",
    keyfile: str = "",
    log_fn=None,
) -> ThreadingHTTPServer:
    """Start the dedicated Portal HTTP(S) server on host:port."""
    router = PortalRouter(runtime, log_fn=log_fn)
    has_tls = bool(certfile and keyfile)

    class PortalHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "baoserver-portal"

        def log_message(self, *args):
            pass

        def _dispatch(self, method: str) -> None:
            raw_len = self.headers.get("Content-Length")
            body = b""
            if raw_len:
                try:
                    n = int(raw_len)
                except ValueError:
                    n = -1
                if n < 0 or n > MAX_JSON_BODY_BYTES + 1024:
                    resp = _json_response(
                        413,
                        {"ok": False, "error": {"code": "PORTAL_BODY_TOO_LARGE", "message": "payload too large"}},
                    )
                    self._write_response(resp, head_only=(method == "HEAD"))
                    return
                if n > 0:
                    body = self.rfile.read(n)
            hdr_dict: dict[str, str] = {}
            cookie_vals: list[str] = []
            for k, v in self.headers.items():
                if k.lower() == "cookie":
                    if v:
                        cookie_vals.append(str(v))
                else:
                    hdr_dict[k] = v
            if cookie_vals:
                hdr_dict["Cookie"] = "; ".join(cookie_vals)
            remote_ip = self.client_address[0] if self.client_address else "127.0.0.1"
            resp = router.handle(
                method,
                self.path,
                hdr_dict,
                body,
                remote_ip=remote_ip,
                is_tls_conn=has_tls,
            )
            self._write_response(resp, head_only=(method == "HEAD"))

        def _write_response(self, resp: PortalHttpResponse, *, head_only: bool = False) -> None:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            if resp.status not in (204, 304):
                self.send_header("Content-Length", str(len(resp.body)))
            self.send_header("Content-Security-Policy", _CSP_HEADER)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            extra = dict(resp.headers or {})
            if "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            for c in resp.cookies or ():
                self.send_header("Set-Cookie", c)
            self.end_headers()
            if not head_only and resp.body:
                self.wfile.write(resp.body)

        def do_GET(self):
            self._dispatch("GET")

        def do_HEAD(self):
            self._dispatch("HEAD")

        def do_POST(self):
            self._dispatch("POST")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_OPTIONS(self):
            self._dispatch("OPTIONS")

        def do_TRACE(self):
            self._dispatch("TRACE")

    srv = ThreadingHTTPServer((host, port), PortalHandler)
    srv.daemon_threads = True
    if has_tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile, keyfile)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.portal_router = router  # type: ignore[attr-defined]
    t = threading.Thread(target=srv.serve_forever, name="baoserver-portal", daemon=True)
    t.start()
    return srv
