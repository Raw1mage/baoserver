"""Portal HTTP response primitives, static asset server, and 1-Level Flat Tree shell chrome (A62)."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import html
import json
import os
import re
from typing import Any, Iterable, Mapping

from baoserver.core.config_schema import normalize_uxbr_origin, normalize_uxbr_position
from baoserver.portal.db import PortalError, PortalValidationError

MAX_JSON_BODY_BYTES = 65536
_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_ALLOWED_STATIC: dict[str, str] = {
    "agents.js": "application/javascript; charset=utf-8",
    "sidebar_nav.js": "application/javascript; charset=utf-8",
    "theme_preload.js": "application/javascript; charset=utf-8",
    "portal_icons.js": "application/javascript; charset=utf-8",
    "portal_toast.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "portal_common.js": "application/javascript; charset=utf-8",
    "dashboard.js": "application/javascript; charset=utf-8",
    "global_playback_dock.js": "application/javascript; charset=utf-8",
    "alarms_ctrl.js": "application/javascript; charset=utf-8",
    "admin_ctrl.js": "application/javascript; charset=utf-8",
    "info_ctrl.js": "application/javascript; charset=utf-8",
    "credentials.js": "application/javascript; charset=utf-8",
    "credentials_project_picker.js": "application/javascript; charset=utf-8",
    "curl_parser.js": "application/javascript; charset=utf-8",
    "settings_ctrl.js": "application/javascript; charset=utf-8",
    "box_controls.js": "application/javascript; charset=utf-8",
    "box_alarms_nag_ui.js": "application/javascript; charset=utf-8",
    "box_alarms.js": "application/javascript; charset=utf-8",
    "box_timers.js": "application/javascript; charset=utf-8",
    "settings_dirty.js": "application/javascript; charset=utf-8",
    "ytlite.js": "application/javascript; charset=utf-8",
    "users.js": "application/javascript; charset=utf-8",
    "media_prefs.js": "application/javascript; charset=utf-8",
    "media_channels.js": "application/javascript; charset=utf-8",
    "media_topics.js": "application/javascript; charset=utf-8",
    "playback_studio.js": "application/javascript; charset=utf-8",
    "ytlite_curation_preview.js": "application/javascript; charset=utf-8",
    "ytlite_curation.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "style_tokens.css": "text/css; charset=utf-8",
    "style_base.css": "text/css; charset=utf-8",
    "style_studio.css": "text/css; charset=utf-8",
}
_CSS_SHELL_ORDER: tuple[str, ...] = ("style_tokens.css", "style_base.css", "style_studio.css")
_HASH_CACHE: dict[str, tuple[int, int, str]] = {}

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
_CTRL_STRIP_RX = re.compile(r"[\x00-\x1f\x7f]+")


def _uxbr_effective_origins(portal_cfg: Any = None) -> tuple[str, str]:
    if portal_cfg is None or not bool(getattr(portal_cfg, "uxbr_enabled", False)):
        return "", ""
    eff_origin = normalize_uxbr_origin(getattr(portal_cfg, "uxbr_origin", ""))
    if not eff_origin:
        return "", ""
    eff_daemon = normalize_uxbr_origin(getattr(portal_cfg, "uxbr_daemon", ""))
    return eff_origin, eff_daemon


def build_csp_header(portal_cfg: Any = None) -> str:
    """Return strict default CSP, or minimal UXBR-scoped CSP when dev UXBR is explicitly enabled."""
    eff_origin, eff_daemon = _uxbr_effective_origins(portal_cfg)
    if not eff_origin:
        return _CSP_HEADER
    connect_origins = [eff_origin] + ([eff_daemon] if eff_daemon and eff_daemon != eff_origin else [])
    return (
        "default-src 'self'; "
        f"script-src 'self' {eff_origin}; "
        "style-src 'self' 'unsafe-inline'; "
        "style-src-elem 'self'; "
        "img-src 'self' https://i.ytimg.com https://yt3.ggpht.com https://yt3.googleusercontent.com data: blob:; "
        "media-src 'self' blob:; "
        f"connect-src 'self' {' '.join(connect_origins)}; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


def render_uxbr_script_tag(portal_cfg: Any = None) -> str:
    """Render external UXBR overlay <script> tag when enabled and origin validates."""
    eff_origin, eff_daemon = _uxbr_effective_origins(portal_cfg)
    if not eff_origin:
        return ""
    proj = _CTRL_STRIP_RX.sub("", str(getattr(portal_cfg, "uxbr_project", "") or "")).strip() or "/home/user/projects/baobao"
    notify_val = "true" if bool(getattr(portal_cfg, "uxbr_notify_default", True)) else "false"
    pos = normalize_uxbr_position(getattr(portal_cfg, "uxbr_position", "bottom-right"))
    hotkey = _CTRL_STRIP_RX.sub("", str(getattr(portal_cfg, "uxbr_hotkey", "Alt+Shift+F") or "")).strip()
    attrs = [f'src="{_esc(eff_origin)}/feedback/overlay.js"', f'data-project="{_esc(proj)}"', f'data-notify-default="{notify_val}"', 'data-token-storage="session"', f'data-position="{_esc(pos)}"']
    if hotkey:
        attrs.append(f'data-hotkey="{_esc(hotkey)}"')
    if eff_daemon:
        attrs.append(f'data-daemon="{_esc(eff_daemon)}"')
    return f'<script {" ".join(attrs)} async></script>\n'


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


def _resolve_static_path(rel_name: str) -> str | None:
    if rel_name not in _ALLOWED_STATIC:
        return None
    full = os.path.realpath(os.path.join(_STATIC_DIR, rel_name))
    root_real = os.path.realpath(_STATIC_DIR)
    if not full.startswith(root_real + os.sep) or not os.path.isfile(full):
        return None
    return full


def _static_sha12_and_bytes(rel_name: str, *, need_bytes: bool = False) -> tuple[str, bytes | None] | None:
    full = _resolve_static_path(rel_name)
    if full is None:
        return None
    st = os.stat(full)
    sig = (st.st_mtime_ns, st.st_size)
    cached = _HASH_CACHE.get(rel_name)
    if cached and cached[0] == sig[0] and cached[1] == sig[1] and not need_bytes:
        return cached[2], None
    with open(full, "rb") as f:
        data = f.read()
    digest = hashlib.sha256(data).hexdigest()[:12]
    _HASH_CACHE[rel_name] = (sig[0], sig[1], digest)
    return digest, data if need_bytes else None


def get_asset_manifest() -> dict[str, str]:
    """Return deterministic per-file sha256[:12] manifest for all allow-listed static assets."""
    out: dict[str, str] = {}
    for rel_name in sorted(_ALLOWED_STATIC):
        res = _static_sha12_and_bytes(rel_name, need_bytes=False)
        if res is not None:
            out[rel_name] = res[0]
    return out


def _matches_if_none_match(hdr_val: str, sha12: str) -> bool:
    if not hdr_val:
        return False
    for raw_tok in hdr_val.split(","):
        tok = raw_tok.strip()
        if tok == "*":
            return True
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
            tok = tok[1:-1]
        if tok == sha12:
            return True
    return False


def serve_portal_static(rel_name: str, req_headers: Mapping[str, str] | None = None) -> PortalHttpResponse:
    """Safely serve allow-listed static portal assets with ETag/304 validation and no-cache."""
    res = _static_sha12_and_bytes(rel_name, need_bytes=False)
    if res is None:
        return _json_response(404, {"ok": False, "error": {"code": "PORTAL_NOT_FOUND", "message": "not found"}})
    sha12, _ = res
    etag = f'"{sha12}"'
    hdrs = {"Cache-Control": "no-cache", "ETag": etag}
    inm = _get_header(req_headers or {}, "If-None-Match")
    if _matches_if_none_match(inm, sha12):
        return PortalHttpResponse(status=304, body=b"", content_type=_ALLOWED_STATIC[rel_name], headers=hdrs)
    loaded = _static_sha12_and_bytes(rel_name, need_bytes=True)
    if loaded is None or loaded[1] is None:
        return _json_response(404, {"ok": False, "error": {"code": "PORTAL_NOT_FOUND", "message": "not found"}})
    return PortalHttpResponse(status=200, body=loaded[1], content_type=_ALLOWED_STATIC[rel_name], headers=hdrs)


def svg_icon(paths: Iterable[str], size: int = 16) -> str:
    """Render an aria-hidden inline <svg> icon without inline CSS or script sinks."""
    pts = "".join(f'<path d="{_esc(d)}"></path>' for d in paths)
    return f'<svg viewBox="0 0 24 24" width="{int(size)}" height="{int(size)}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{pts}</svg>'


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
    portal_cfg: Any = None,
) -> str:
    """Render shared HTML chrome with 2-group 7-item sidebar (日常使用 / 設定與系統) & global top dock."""
    is_owner = (role or "").strip().lower() == "owner"
    entitled_flag = "1" if (ytlite_entitled or is_owner) else "0"
    brand_cls = "brand active" if active_nav == "dashboard" else "brand"
    brand_link = f'<a class="{brand_cls}" href="/portal/">小豹音箱管理</a>'
    if not username:
        content_html = f'<header class="topbar"><div class="topbar-inner">{brand_link}</div></header>\n{body_html}\n'
    else:
        primary_items: list[str] = [
            _nav_leaf("dashboard", "/portal/", "我的音箱", active_nav),
            _nav_leaf("alarms", "/portal/alarms", "鬧鐘與排程", active_nav),
        ]
        if ytlite_entitled or is_owner:
            primary_items.append(_nav_leaf("media", "/portal/media", "音樂與歌單", active_nav))
        primary_items.append(_nav_leaf("history", "/portal/history", "對話紀錄", active_nav))

        system_items: list[str] = [
            _nav_leaf("settings", "/portal/settings", "音箱與 AI 設定", active_nav),
        ]
        if is_owner:
            system_items.append(_nav_leaf("admin", "/portal/admin", "系統管理", active_nav))
        system_items.append(_nav_leaf("info", "/portal/info", "系統資訊", active_nav))

        nav_sections = "".join([
            _nav_group("nav-group-primary", "日常使用", primary_items, collapsible=False),
            _nav_group(
                "nav-group-settings",
                "設定與系統",
                system_items,
                collapsible=True,
                open_default=active_nav in ("settings", "admin", "info"),
            ),
        ])
        tts_icon = svg_icon(("M4.9 19.1C1 15.2 1 8.8 4.9 4.9", "M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5", "M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5", "M19.1 4.9C23 8.8 23 15.2 19.1 19.1", "M12 12a1 1 0 1 0 0-.01z"), 16)
        topbar = (
            '<header class="portal-topbar">'
            '<div class="topbar-left">'
            '<button type="button" id="sidebar-toggle-btn" class="sidebar-toggle-btn" '
            'aria-expanded="false" aria-controls="portal-sidebar" aria-label="切換導航側邊欄" data-tooltip="切換導航側邊欄">'
            f'{svg_icon(("M3 6h18", "M3 12h18", "M3 18h18"), 18)}</button>'
            f"{brand_link}"
            '<select id="dock-dev-select" class="dock-device-select" aria-label="目前控制音箱">'
            '<option value="">載入中…</option></select>'
            "</div>"
            '<form id="dock-tts-form" class="topbar-tts-form tts-broadcast-row">'
            '<input id="dock-tts-input" class="tts-broadcast-input" type="text" maxlength="200" '
            'placeholder="文字廣播（例如：吃晚餐囉）" aria-label="文字廣播內容">'
            f'<button type="submit" id="dock-tts-send" class="btn btn-sm btn-primary topbar-tts-btn">{tts_icon}<span>文字廣播</span></button>'
            "</form>"
            "</header>"
        )
        global_dock = (
            f'<section id="global-playback-dock" class="global-playback-dock" '
            f'data-ytlite-entitled="{entitled_flag}" aria-label="全域播放控制"></section>'
        )
        sidebar_tail = (
            '<div class="sidebar-prefs" aria-label="外觀與字體設定">'
            '<div class="sidebar-pref-row theme-seg" role="group" aria-label="色彩主題">'
            '<button type="button" class="btn btn-sm theme-opt-btn" data-theme-pref="auto" aria-pressed="true">自動</button>'
            '<button type="button" class="btn btn-sm theme-opt-btn" data-theme-pref="light" aria-pressed="false">淺色</button>'
            '<button type="button" class="btn btn-sm theme-opt-btn" data-theme-pref="dark" aria-pressed="false">深色</button></div>'
            '<div class="sidebar-pref-row font-stepper" role="group" aria-label="字體大小">'
            '<button type="button" id="font-dec-btn" class="btn btn-sm" aria-label="縮小字體">A−</button>'
            '<span id="font-px-readout" class="font-px-readout">16px</span>'
            '<button type="button" id="font-inc-btn" class="btn btn-sm" aria-label="放大字體">A+</button></div></div>'
            f'<div class="sidebar-user"><span class="muted">{_esc(username)}</span>'
            '<button type="button" id="logout-btn" class="btn btn-sm">登出</button></div></aside>'
        )
        sidebar = (
            '<div id="portal-sidebar-backdrop" class="sidebar-backdrop hidden" aria-hidden="true"></div>'
            '<aside id="portal-sidebar" class="sidebar-tree" aria-label="側邊導覽" aria-hidden="true">'
            '<div class="sidebar-head">'
            '<button type="button" id="sidebar-pin-btn" class="btn btn-sm sidebar-pin-btn" aria-pressed="false" data-tooltip="固定側邊欄">'
            f'{svg_icon(("M12 17v5", "M9 3h6l-1 6 3 3v2H7v-2l3-3-1-6z"), 15)}<span>固定側邊欄</span></button></div>'
            f'<nav class="nav sidebar-nav" aria-label="主導覽">{nav_sections}</nav>{sidebar_tail}'
        )
        content_html = (
            f'<div class="portal-sticky-chrome">{topbar}\n{global_dock}</div>\n'
            f'<div class="portal-shell">{sidebar}<div id="portal-main-region" class="portal-main flex-1 min-w-0">{body_html}</div></div>\n'
        )

    manifest = get_asset_manifest()
    manifest_json = json.dumps(manifest, separators=(",", ":"), sort_keys=True)
    css_links = "".join(
        f'  <link rel="stylesheet" href="/portal/static/{_esc(css_name)}?v={_esc(manifest[css_name])}">\n'
        for css_name in _CSS_SHELL_ORDER
        if css_name in manifest
    )
    preload_v = manifest.get("theme_preload.js", "")
    preload_src = f"/portal/static/theme_preload.js?v={_esc(preload_v)}" if preload_v else "/portal/static/theme_preload.js"
    app_v = manifest.get("app.js", "")
    app_src = f"/portal/static/app.js?v={_esc(app_v)}" if app_v else "/portal/static/app.js"
    uxbr_script = render_uxbr_script_tag(portal_cfg)
    return (
        f'<!doctype html>\n<html lang="zh-Hant">\n<head>\n  <meta charset="utf-8">\n'
        f'  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'  <meta name="csrf-token" content="{_esc(csrf_token)}">\n'
        f'  <meta name="portal-asset-manifest" content="{_esc(manifest_json)}">\n'
        f"  <title>{_esc(title)}</title>\n  <script src=\"{preload_src}\"></script>\n{css_links}</head>\n"
        f'<body data-page="{_esc(page)}">\n{content_html}<script type="module" src="{app_src}"></script>\n{uxbr_script}</body>\n</html>\n'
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
    "build_csp_header",
    "get_asset_manifest",
    "render_shell",
    "render_uxbr_script_tag",
    "serve_portal_static",
    "svg_icon",
]
