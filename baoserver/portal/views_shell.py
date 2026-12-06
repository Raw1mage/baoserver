"""Portal HTTP response primitives, static asset server, and 1-Level Flat Tree shell chrome (A62)."""
from __future__ import annotations

from dataclasses import dataclass
import html
import json
import os
from typing import Any, Iterable, Mapping

from baoserver.portal.db import PortalError, PortalValidationError

MAX_JSON_BODY_BYTES = 65536
_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_ALLOWED_STATIC: dict[str, str] = {
    "agents.js": "application/javascript; charset=utf-8",
    "sidebar_nav.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "portal_common.js": "application/javascript; charset=utf-8",
    "dashboard.js": "application/javascript; charset=utf-8",
    "remote_ctrl.js": "application/javascript; charset=utf-8",
    "info_ctrl.js": "application/javascript; charset=utf-8",
    "credentials.js": "application/javascript; charset=utf-8",
    "curl_parser.js": "application/javascript; charset=utf-8",
    "settings_ctrl.js": "application/javascript; charset=utf-8",
    "box_controls.js": "application/javascript; charset=utf-8",
    "box_alarms_nag_ui.js": "application/javascript; charset=utf-8",
    "box_alarms.js": "application/javascript; charset=utf-8",
    "box_timers.js": "application/javascript; charset=utf-8",
    "box_playback_deck.js": "application/javascript; charset=utf-8",
    "settings_dirty.js": "application/javascript; charset=utf-8",
    "ytlite.js": "application/javascript; charset=utf-8",
    "users.js": "application/javascript; charset=utf-8",
    "media_prefs.js": "application/javascript; charset=utf-8",
    "media_channels.js": "application/javascript; charset=utf-8",
    "media_topics.js": "application/javascript; charset=utf-8",
    "playback_studio.js": "application/javascript; charset=utf-8",
    "playback_player.js": "application/javascript; charset=utf-8",
    "ytlite_curation.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "style_base.css": "text/css; charset=utf-8",
    "style_studio.css": "text/css; charset=utf-8",
}

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' https://i.ytimg.com https://yt3.ggpht.com https://yt3.googleusercontent.com; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


@dataclass
class PortalHttpResponse:
    """In-memory HTTP response emitted by PortalRouter and flushed by PortalHandler."""

    status: int
    body: bytes
    content_type: str
    headers: dict[str, str] | None = None
    cookies: list[str] | None = None
    stream: Iterable[bytes] | None = None


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def _get_header(headers: Mapping[str, str], target: str) -> str:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return str(v or "")
    return ""


def _json_response(
    status: int,
    payload: Any,
    *,
    headers: dict[str, str] | None = None,
    cookies: list[str] | None = None,
) -> PortalHttpResponse:
    hdrs = {"Cache-Control": "no-store"}
    if headers:
        hdrs.update(headers)
    return PortalHttpResponse(
        status=int(status),
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        content_type="application/json; charset=utf-8",
        headers=hdrs,
        cookies=cookies,
    )


def _error_response(exc: PortalError) -> PortalHttpResponse:
    hdrs: dict[str, str] | None = None
    retry_after = getattr(exc, "retry_after", None)
    if retry_after is not None:
        hdrs = {"Retry-After": str(retry_after)}
    return _json_response(
        exc.http_status,
        {"ok": False, "error": {"code": exc.code, "message": exc.message}},
        headers=hdrs,
    )


def _html_response(
    status: int,
    html_text: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: list[str] | None = None,
) -> PortalHttpResponse:
    hdrs = {"Cache-Control": "no-store"}
    if headers:
        hdrs.update(headers)
    return PortalHttpResponse(
        status=status,
        body=html_text.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        headers=hdrs,
        cookies=cookies,
    )


def _redirect(location: str) -> PortalHttpResponse:
    return PortalHttpResponse(
        status=302,
        body=b"",
        content_type="text/plain; charset=utf-8",
        headers={"Location": location, "Cache-Control": "no-store"},
    )


def _parse_json_body(body: bytes, headers: Mapping[str, str], *, required: bool = True) -> dict[str, Any]:
    if not body:
        if required:
            raise PortalValidationError("PORTAL_EMPTY_BODY", "request body must be a JSON object")
        return {}
    if len(body) > MAX_JSON_BODY_BYTES:
        raise PortalError("PORTAL_BODY_TOO_LARGE", "request body too large", http_status=413)
    ctype = _get_header(headers, "Content-Type").split(";", 1)[0].strip().lower()
    if ctype != "application/json":
        raise PortalError("PORTAL_UNSUPPORTED_MEDIA_TYPE", "Content-Type must be application/json", http_status=415)
    try:
        parsed = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise PortalValidationError("PORTAL_INVALID_JSON", "malformed JSON request body") from exc
    if not isinstance(parsed, dict):
        raise PortalValidationError("PORTAL_INVALID_JSON", "JSON body must be an object")
    return parsed


def serve_portal_static(rel_name: str) -> PortalHttpResponse:
    """Safely serve allow-listed static portal assets without directory traversal."""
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


def _nav_leaf(key: str, href: str, label: str, active_nav: str) -> str:
    cls = ' class="nav-leaf active"' if key == active_nav else ' class="nav-leaf"'
    return f'<a href="{href}"{cls} data-nav-key="{_esc(key)}">{_esc(label)}</a>'


def _nav_group(cls_name: str, label: str, items: list[str], *, collapsible: bool, open_default: bool = False) -> str:
    body = f'<div class="nav-group-items">{"".join(items)}</div>'
    if not collapsible:
        return (
            f'<section class="nav-audience-group {_esc(cls_name)}" aria-label="{_esc(label)}">'
            f'<div class="nav-group-summary nav-group-primary-head">{_esc(label)}</div>'
            f"{body}</section>"
        )
    open_attr = " open" if open_default else ""
    return (
        f'<details class="nav-audience-group {_esc(cls_name)}"{open_attr}>'
        f'<summary class="nav-group-summary">{_esc(label)}</summary>'
        f"{body}</details>"
    )


def render_shell(
    *,
    title: str,
    page: str,
    body_html: str,
    csrf_token: str = "",
    username: str = "",
    active_nav: str = "",
    role: str = "",
    ytlite_entitled: bool = True,
) -> str:
    """Render shared HTML chrome with 3-audience grouped collapsible sidebar (使用者功能 / 系統設定 / 系統資訊)."""
    is_owner = (role or "").strip().lower() == "owner"
    brand_cls = "brand active" if active_nav == "dashboard" else "brand"
    brand_link = f'<a class="{brand_cls}" href="/portal/">小豹音箱管理</a>'
    mini_player = ""
    if not username:
        content_html = f'<header class="topbar"><div class="topbar-inner">{brand_link}</div></header>\n{body_html}\n'
    else:
        primary_items: list[str] = [
            _nav_leaf("dashboard", "/portal/", "我的音箱總覽", active_nav),
            _nav_leaf("remote", "/portal/remote", "遙控與鬧鐘", active_nav),
        ]
        if ytlite_entitled or is_owner:
            primary_items.extend([
                _nav_leaf("media", "/portal/media#playlists", "播放清單", active_nav),
                _nav_leaf("media_discover", "/portal/media#discover", "音樂與節目探索", active_nav),
                _nav_leaf("media_prefs", "/portal/media#prefs", "常聽頻道與過濾", active_nav),
                _nav_leaf("media_history", "/portal/media#play-history", "播放紀錄", active_nav),
            ])
            mini_player = '<div id="playback-mini-player" class="mini-player hidden" aria-live="polite"></div>\n'
        primary_items.append(_nav_leaf("history", "/portal/history", "對話紀錄", active_nav))

        settings_items: list[str] = [
            _nav_leaf("settings", "/portal/settings", "音箱能力與語音引擎", active_nav),
            _nav_leaf("settings_ai", "/portal/settings?section=ai", "AI 人設與金鑰連線", active_nav),
            _nav_leaf("agents", "/portal/agents", "AI 代理連線", active_nav),
        ]
        if is_owner:
            settings_items.extend([
                _nav_leaf("users", "/portal/users", "家庭成員與權限", active_nav),
                _nav_leaf("ytlite", "/portal/ytlite#config", "媒體引擎參數與金鑰", active_nav),
            ])

        info_items: list[str] = [
            _nav_leaf("info_devices", "/portal/info#devices", "裝置連線與效能統計", active_nav),
        ]
        if is_owner:
            info_items.append(_nav_leaf("info_media", "/portal/info#media", "媒體服務健康與佇列監控", active_nav))

        nav_sections = "".join([
            _nav_group("nav-group-primary", "使用者功能", primary_items, collapsible=False),
            _nav_group(
                "nav-group-settings",
                "系統設定",
                settings_items,
                collapsible=True,
                open_default=active_nav in ("settings", "settings_ai", "agents", "users", "ytlite"),
            ),
            _nav_group(
                "nav-group-info",
                "系統資訊",
                info_items,
                collapsible=True,
                open_default=active_nav in ("info_devices", "info_media"),
            ),
        ])
        topbar = (
            '<header class="portal-topbar">'
            '<button type="button" id="sidebar-toggle-btn" class="sidebar-toggle-btn" '
            'aria-expanded="false" aria-controls="portal-sidebar" aria-label="切換導航側邊欄">☰</button>'
            f"{brand_link}"
            "</header>"
        )
        sidebar = (
            '<div id="portal-sidebar-backdrop" class="sidebar-backdrop hidden" aria-hidden="true"></div>'
            '<aside id="portal-sidebar" class="sidebar-tree" aria-label="側邊導覽" aria-hidden="true">'
            '<div class="sidebar-head">'
            '<button type="button" id="sidebar-pin-btn" class="btn btn-sm sidebar-pin-btn" aria-pressed="false" title="固定側邊欄">📌 固定側邊欄</button>'
            "</div>"
            f'<nav class="nav sidebar-nav" aria-label="主導覽">{nav_sections}</nav>'
            '<div class="sidebar-user">'
            f'<span class="muted">{_esc(username)}</span>'
            '<button type="button" id="logout-btn" class="btn btn-sm">登出</button>'
            "</div></aside>"
        )
        content_html = f'{topbar}\n<div class="portal-shell">{sidebar}<div id="portal-main-region" class="portal-main flex-1 min-w-0">{body_html}</div></div>\n{mini_player}'

    return (
        "<!doctype html>\n"
        '<html lang="zh-Hant">\n<head>\n'
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'  <meta name="csrf-token" content="{_esc(csrf_token)}">\n'
        f"  <title>{_esc(title)}</title>\n"
        '  <link rel="stylesheet" href="/portal/static/style.css?v=32">\n'
        "</head>\n"
        f'<body data-page="{_esc(page)}">\n'
        f"{content_html}"
        '<script type="module" src="/portal/static/app.js?v=32"></script>\n'
        "</body>\n</html>\n"
    )


__all__ = [
    "MAX_JSON_BODY_BYTES",
    "PortalHttpResponse",
    "_ALLOWED_STATIC",
    "_CSP_HEADER",
    "_STATIC_DIR",
    "_error_response",
    "_esc",
    "_get_header",
    "_html_response",
    "_json_response",
    "_parse_json_body",
    "_redirect",
    "render_shell",
    "serve_portal_static",
]
