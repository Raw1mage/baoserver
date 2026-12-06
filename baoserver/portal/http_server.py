"""Portal HTTP(S) ThreadingHTTPServer, TLS wrapper, CSP/security headers, and static server (A61)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ssl
import threading
from typing import Any, Callable
import urllib.parse

from baoserver.portal.db import PortalError
from baoserver.portal.mcp_auth import reject_bearer_on_web_route
from baoserver.portal.proxy import ClientOriginContext, resolve_client_context
from baoserver.portal.views_pages import LOGIN_BODY_HTML, REGISTER_BODY_HTML
from baoserver.portal.views_shell import (
    MAX_JSON_BODY_BYTES,
    PortalHttpResponse,
    _ALLOWED_STATIC,
    _CSP_HEADER,
    _STATIC_DIR,
    _error_response,
    _esc,
    _get_header,
    _html_response,
    _json_response,
    _parse_json_body,
    _redirect,
    build_csp_header,
    render_shell,
    serve_portal_static,
)

_render_shell = render_shell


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
            req_path = urllib.parse.urlsplit(self.path or "/").path or "/"
            try:
                reject_bearer_on_web_route(req_path, hdr_dict)
            except PortalError as exc:
                self._write_response(_error_response(exc), head_only=(method == "HEAD"))
                return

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
            is_stream = resp.stream is not None
            extra = dict(resp.headers or {})
            csp_header = extra.pop("Content-Security-Policy", None) or build_csp_header(getattr(getattr(runtime, "cfg", None), "portal", None))
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            if not is_stream and resp.status not in (204, 304):
                self.send_header("Content-Length", str(len(resp.body)))
            self.send_header("Content-Security-Policy", csp_header)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
            if is_stream:
                extra.setdefault("Cache-Control", "no-cache")
                extra.setdefault("X-Accel-Buffering", "no")
                extra.setdefault("Connection", "close")
                self.close_connection = True
            elif "Cache-Control" not in extra:
                self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            for c in resp.cookies or ():
                self.send_header("Set-Cookie", c)
            self.end_headers()
            if is_stream:
                try:
                    if not head_only and resp.stream is not None:
                        for chunk in resp.stream:
                            if not chunk:
                                continue
                            self.wfile.write(chunk)
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    close_fn = getattr(resp.stream, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                return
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


__all__ = [
    "LOGIN_BODY_HTML",
    "MAX_JSON_BODY_BYTES",
    "PortalHttpResponse",
    "REGISTER_BODY_HTML",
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
    "_render_shell",
    "build_csp_header",
    "render_shell",
    "serve_portal",
    "serve_portal_static",
]
