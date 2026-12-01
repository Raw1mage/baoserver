"""HTTP/1.1 front door, route table, and scrubbed JSONL logging (seeded from server/replica/front.py)."""
from __future__ import annotations

import json
import os
import re
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

ROUTES = []  # (role, method, path_regex, fn)
KEEP_KEYS = {
    "code",
    "error_code",
    "err_no",
    "status",
    "end_flag",
    "is_bind",
    "type",
    "domain",
    "intent",
    "idx",
}


def route(role, method, path):
    def deco(fn):
        ROUTES.append((role, method, re.compile(path), fn))
        return fn

    return deco


def shape(v, depth=0):
    if depth > 6:
        return "..."
    if isinstance(v, dict):
        return {
            k: (
                x
                if k in KEEP_KEYS and isinstance(x, (int, str)) and len(str(x)) <= 24
                else shape(x, depth + 1)
            )
            for k, x in list(v.items())[:60]
        }
    if isinstance(v, list):
        return [shape(v[0], depth + 1), "<len=%d>" % len(v)] if v else []
    if isinstance(v, bool):
        return "<bool>"
    if isinstance(v, (int, float)):
        return "<num>"
    if v is None:
        return None
    return "<str len=%d>" % len(str(v))


def clean_path(raw):
    if not isinstance(raw, str):
        return raw
    return urlsplit(raw).path.split("?", 1)[0]


class JsonlLog:
    def __init__(self, path=None, error_path=None, on_record=None):
        self.lock = threading.Lock()
        self.on_record = on_record
        if path:
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)
            self.f = open(path, "a", encoding="utf-8")
        else:
            self.f = None
        if error_path:
            eparent = os.path.dirname(os.path.abspath(error_path))
            os.makedirs(eparent, exist_ok=True)
            self.ef = open(error_path, "a", encoding="utf-8")
        else:
            self.ef = None

    def write(self, rec):
        rec = dict(rec)
        if "path" in rec and rec["path"] is not None:
            rec["path"] = clean_path(rec["path"])
        rec["t"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        line = json.dumps(rec, ensure_ascii=False)
        with self.lock:
            if self.f:
                self.f.write(line + "\n")
                self.f.flush()
            else:
                print(line, flush=True)
            if self.ef and str(rec.get("kind", "")).endswith("error"):
                self.ef.write(line + "\n")
                self.ef.flush()
        if self.on_record is not None:
            try:
                self.on_record(rec)
            except Exception:
                pass

    def close(self):
        with self.lock:
            if self.f:
                self.f.close()
                self.f = None
            if self.ef:
                self.ef.close()
                self.ef = None


LOG = JsonlLog(None)


class Request:
    def __init__(self, role, host, method, path, query, form, body, ctype, headers):
        self.role, self.host, self.method, self.path = role, host, method, path
        self.query, self.form, self.body, self.ctype, self.headers = (
            query,
            form,
            body,
            ctype,
            headers,
        )
        self.note = {}


class Response:
    def __init__(
        self,
        status=200,
        body=b"",
        ctype="application/json; charset=utf-8",
        headers=None,
    ):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.status, self.body, self.ctype, self.headers = (
            status,
            body,
            ctype,
            headers or {},
        )


def json_resp(obj, status=200):
    return Response(status, obj)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "baoserver"

    def log_message(self, *a):
        pass

    def _go(self, method):
        u = urlsplit(self.path)
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        ctype = self.headers.get("Content-Type", "")
        form = (
            dict(parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True))
            if "x-www-form-urlencoded" in ctype
            else {}
        )
        query = dict(parse_qsl(u.query, keep_blank_values=True))
        srole = (
            self.server.role_for(host, u.path)
            if hasattr(self.server, "role_for")
            else self.server.role
        )
        req = Request(srole, host, method, u.path, query, form, body, ctype, self.headers)
        resp = None
        for role, m, rx, fn in ROUTES:
            if (
                role == srole
                and (m == method or (m == "GET" and method == "HEAD"))
                and rx.fullmatch(u.path)
            ):
                try:
                    resp = fn(req)
                except Exception as e:
                    resp = json_resp(
                        {"code": "500", "desc": "replica error: %s" % type(e).__name__},
                        500,
                    )
                break
        if resp is None:
            resp = json_resp({"code": "404", "desc": "replica: no route"}, 404)
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.ctype)
        self.send_header("Content-Length", str(len(resp.body)))
        for k, v in resp.headers.items():
            self.send_header(k, v)
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(resp.body)
        rb = None
        if resp.ctype.startswith("application/json"):
            try:
                rb = shape(json.loads(resp.body))
            except Exception:
                rb = None
        LOG.write(
            {
                "kind": "replica",
                "role": srole,
                "host": host,
                "method": method,
                "path": u.path,
                "query_keys": sorted(query),
                "form_keys": sorted(form),
                "req_bytes": len(body),
                "status": resp.status,
                "resp_bytes": len(resp.body),
                "resp_shape": rb,
                **req.note,
            }
        )

    def do_GET(self):
        self._go("GET")

    def do_HEAD(self):
        self._go("HEAD")

    def do_POST(self):
        self._go("POST")


def serve(role, host, port, certfile=None, keyfile=None):
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.role = role
    srv.daemon_threads = True
    if certfile:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile, keyfile)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    t = threading.Thread(target=srv.serve_forever, name="baoserver-" + role, daemon=True)
    t.start()
    return srv
