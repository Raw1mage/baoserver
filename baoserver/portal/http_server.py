"""Portal HTTP(S) ThreadingHTTPServer, TLS wrapper, CSP/security headers, and SSR response helpers (A1)."""
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import html
import json
import os
import ssl
import threading
from typing import Any, Callable, Mapping

from baoserver.portal.db import PortalError, PortalValidationError
from baoserver.portal.proxy import ClientOriginContext, resolve_client_context

MAX_JSON_BODY_BYTES = 65536
_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_ALLOWED_STATIC: dict[str, str] = {
    "app.js": "application/javascript; charset=utf-8",
    "portal_common.js": "application/javascript; charset=utf-8",
    "dashboard.js": "application/javascript; charset=utf-8",
    "credentials.js": "application/javascript; charset=utf-8",
    "box_controls.js": "application/javascript; charset=utf-8",
    "settings_dirty.js": "application/javascript; charset=utf-8",
    "ytlite.js": "application/javascript; charset=utf-8",
    "users.js": "application/javascript; charset=utf-8",
    "media_prefs.js": "application/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}

_FREE_NO_KEY_NOTICE = (
    '<div class="callout section-gap-sm">'
    "<strong>不用 API 金鑰也能馬上用：</strong>"
    "不用 API 金鑰也可直接使用音量、報時、藍牙、音樂控制、鬧鐘與免費本機語音；"
    "只有想開啟自由 AI 對話或使用雲端音色時，才需要貼上金鑰。"
    "</div>"
)

LOGIN_BODY_HTML = (
    '<main class="login-wrap"><div class="card">'
    "<h1>登入小豹音箱管理</h1>"
    '<p class="muted">輕鬆設定家裡的小豹音箱、鬧鐘、聲音風格與選配的 AI 對話。</p>'
    f"{_FREE_NO_KEY_NOTICE}"
    '<div id="login-status" class="status-banner hidden section-gap-sm"></div>'
    '<form id="login-form">'
    '<div class="field"><label for="username">帳號</label>'
    '<input id="username" name="username" type="text" autocomplete="username" required></div>'
    '<div class="field"><label for="password">密碼</label>'
    '<input id="password" name="password" type="password" autocomplete="current-password" required></div>'
    '<div class="actions"><button type="submit" class="btn btn-primary">登入</button>'
    '<a class="btn" href="/portal/register">使用邀請碼註冊</a></div>'
    "</form></div></main>"
)

REGISTER_BODY_HTML = (
    '<main class="login-wrap"><div class="card">'
    "<h1>加入小豹音箱管理</h1>"
    '<p class="muted">使用家庭管理員提供的邀請碼建立帳號，登入後即可配對與管理音箱。</p>'
    f"{_FREE_NO_KEY_NOTICE}"
    '<div id="register-status" class="status-banner hidden section-gap-sm"></div>'
    '<form id="register-form">'
    '<div class="field"><label for="invite_code">邀請碼</label>'
    '<input id="invite_code" name="invite_code" type="text" autocomplete="off" required placeholder="BAO-XXXX-XXXX-XXXX"></div>'
    '<div class="field"><label for="reg_username">帳號（3–64 位小寫英文、數字或 ._-）</label>'
    '<input id="reg_username" name="username" type="text" autocomplete="username" required></div>'
    '<div class="field"><label for="reg_password">密碼（至少 8 字元）</label>'
    '<input id="reg_password" name="password" type="password" autocomplete="new-password" required></div>'
    '<div class="field"><label for="reg_confirm">確認密碼</label>'
    '<input id="reg_confirm" name="confirm_password" type="password" autocomplete="new-password" required></div>'
    '<div class="actions"><button type="submit" class="btn btn-primary">建立帳號</button>'
    '<a class="btn" href="/portal/login">返回登入</a></div>'
    "</form></div></main>"
)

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


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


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


def _render_shell(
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
    nav_html = ""
    footer_html = ""
    if username:
        is_owner = (role or "").strip().lower() == "owner"
        links = [
            ("dashboard", "/portal/", "首頁"),
            ("settings", "/portal/settings", "聲音與 AI"),
        ]
        if ytlite_entitled or is_owner:
            links.append(("media", "/portal/media", "YouTube 與媒體"))
        links.append(("history", "/portal/history", "對話紀錄"))
        if is_owner:
            links.append(("users", "/portal/users", "家庭成員"))
            footer_html = (
                '<footer class="container site-footer">'
                '<details class="legacy-details">'
                "<summary>進階系統維護（僅管理員）</summary>"
                '<div class="actions section-gap-sm">'
                '<a class="btn btn-sm" href="/portal/ytlite">媒體服務維護</a>'
                "</div>"
                "</details>"
                "</footer>\n"
            )
        items = []
        for key, href, label in links:
            cls = ' class="active"' if key == active_nav else ""
            items.append(f'<a href="{href}"{cls}>{_esc(label)}</a>')
        items.append(f'<span class="muted">{_esc(username)}</span>')
        items.append('<button type="button" id="logout-btn" class="btn btn-sm">登出</button>')
        nav_html = f'<nav class="nav">{"".join(items)}</nav>'
    topbar = (
        '<header class="topbar"><div class="topbar-inner">'
        '<a class="brand" href="/portal/">小豹音箱管理</a>'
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
        '  <link rel="stylesheet" href="/portal/static/style.css?v=14">\n'
        "</head>\n"
        f'<body data-page="{_esc(page)}">\n'
        f"{topbar}\n"
        f"{body_html}\n"
        f"{footer_html}"
        '<script type="module" src="/portal/static/app.js?v=14"></script>\n'
        "</body>\n"
        "</html>\n"
    )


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


def serve_portal(
    host: str,
    port: int,
    runtime: Any,
    *,
    certfile: str = "",
    keyfile: str = "",
    log_fn: Callable[[dict[str, Any]], None] | None = None,
    router_cls: type[Any] | None = None,
) -> ThreadingHTTPServer:
    """Start the dedicated Portal HTTP(S) server on host:port with trusted-proxy resolution."""
    if router_cls is None:
        from baoserver.portal.web_app import PortalRouter

        router_cls = PortalRouter

    router = router_cls(runtime, log_fn=log_fn)
    has_tls = bool(certfile and keyfile)

    class PortalHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "baoserver-portal"

        def log_message(self, *args: Any) -> None:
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

            peer_ip = self.client_address[0] if self.client_address else "127.0.0.1"
            origin: ClientOriginContext = resolve_client_context(
                hdr_dict,
                remote_ip=peer_ip,
                is_tls_conn=has_tls,
                trusted_proxy_ips=runtime.cfg.portal.trusted_proxy_ips,
                allow_insecure_http_dev=runtime.cfg.portal.allow_insecure_http_dev,
                log_fn=log_fn,
            )
            resp = router.handle(
                method,
                self.path,
                hdr_dict,
                body,
                remote_ip=origin.client_ip,
                is_tls_conn=origin.is_https,
                origin_ctx=origin,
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

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_HEAD(self) -> None:
            self._dispatch("HEAD")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_PATCH(self) -> None:
            self._dispatch("PATCH")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

        def do_PUT(self) -> None:
            self._dispatch("PUT")

        def do_OPTIONS(self) -> None:
            self._dispatch("OPTIONS")

        def do_TRACE(self) -> None:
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
