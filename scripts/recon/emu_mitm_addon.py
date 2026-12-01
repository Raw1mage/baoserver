"""mitmproxy addon for recon tasks 3.1-3.3 (plan cloud/dependency-recon). Emulator traffic only.

Env:
  MITM_OUT      tracked dir for the scrubbed flows.jsonl (host, path, status, shapes; no values)
  MITM_RAW      untracked secret dir for raw request/response dumps (0600)
  MITM_DNSMAP   optional JSON {"jp-host": "ip"}: emulator-only DNS override (capture B). The Host
                header and TLS SNI stay the original name; only the upstream IP changes.
Nothing is replayed or crafted: the addon only observes and, for capture B, re-targets the
upstream address of requests the app made on its own.
"""
import json, os, re, time
from urllib.parse import urlsplit, parse_qsl
from mitmproxy import http, tls
from mitmproxy.proxy import server_hooks

OUT = os.environ["MITM_OUT"]; RAW = os.environ["MITM_RAW"]
DNSMAP = json.loads(os.environ.get("MITM_DNSMAP") or "{}")
KEEP_KEYS = {"code", "errcode", "errno", "error_code", "status", "ret", "result_code", "err_code"}
MSG_KEYS = {"msg", "message", "errmsg", "error", "error_msg", "desc"}


def shape(v, depth=0):
    """Structure of a JSON value with values scrubbed; status/error code values are kept."""
    if depth > 6:
        return "..."
    if isinstance(v, dict):
        o = {}
        for k, x in list(v.items())[:60]:
            if k.lower() in KEEP_KEYS and isinstance(x, (int, float, str)) and len(str(x)) <= 12:
                o[k] = x
            elif k.lower() in MSG_KEYS and isinstance(x, str):
                o[k] = "<str len=%d>" % len(x)
            else:
                o[k] = shape(x, depth + 1)
        return o
    if isinstance(v, list):
        return [shape(v[0], depth + 1), "<len=%d>" % len(v)] if v else []
    if isinstance(v, bool):
        return "<bool>"
    if isinstance(v, (int, float)):
        return "<num>"
    if v is None:
        return None
    return "<str len=%d>" % len(str(v))


def body_shape(msg):
    if msg is None or not msg.raw_content:
        return None
    ct = msg.headers.get("content-type", "")
    try:
        txt = msg.get_text(strict=False) or ""
    except Exception:
        txt = ""
    if "json" in ct or txt[:1] in "{[":
        try:
            return {"json": shape(json.loads(txt))}
        except Exception:
            pass
    return {"content_type": ct.split(";")[0], "bytes": len(msg.raw_content)}


class Recon:
    def __init__(self):
        os.makedirs(OUT, exist_ok=True); os.makedirs(RAW, mode=0o700, exist_ok=True)
        self.f = open(os.path.join(OUT, "flows.jsonl"), "a")
        self.raw = open(os.path.join(RAW, "flows-raw.jsonl"), "a"); os.chmod(self.raw.name, 0o600)
        self.n = 0

    def emit(self, rec, raw=None):
        rec["t"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.f.write(json.dumps(rec, ensure_ascii=False) + "\n"); self.f.flush()
        if raw is not None:
            self.raw.write(json.dumps(raw, ensure_ascii=False) + "\n"); self.raw.flush()

    def request(self, flow: http.HTTPFlow):
        host = flow.request.pretty_host
        if host in DNSMAP:
            flow.metadata["dns_override"] = DNSMAP[host]

    def server_connect(self, data: server_hooks.ServerConnectionHookData):
        # hosts-file semantics: only the upstream socket IP changes; Host header, SNI and the
        # certificate hostname check all stay on the original jp-* name
        addr = data.server.address
        if addr and addr[0] in DNSMAP:
            data.server.sni = data.server.sni or addr[0]
            data.server.address = (DNSMAP[addr[0]], addr[1])

    def _common(self, flow):
        u = urlsplit(flow.request.url)
        return {"host": flow.request.pretty_host, "port": flow.request.port, "scheme": flow.request.scheme,
                "method": flow.request.method, "path": u.path,
                "query_keys": sorted({k for k, _ in parse_qsl(u.query, keep_blank_values=True)}),
                "dst_ip": (flow.server_conn.address or ("?",))[0],
                "dns_override": flow.metadata.get("dns_override"),
                "req_body": body_shape(flow.request)}

    def response(self, flow: http.HTTPFlow):
        rec = self._common(flow)
        rec.update(kind="http", status=flow.response.status_code, resp_body=body_shape(flow.response))
        self.emit(rec, {"url": flow.request.url, "req_headers": dict(flow.request.headers),
                        "req": flow.request.get_text(strict=False), "status": flow.response.status_code,
                        "resp_headers": dict(flow.response.headers), "resp": flow.response.get_text(strict=False)})

    def error(self, flow: http.HTTPFlow):
        rec = self._common(flow)
        rec.update(kind="http-error", status=None, error=re.sub(r"\d+\.\d+\.\d+\.\d+", "<ip>", str(flow.error))[:200])
        self.emit(rec)

    def tls_failed_client(self, data: tls.TlsData):
        # the app refused our CA-issued cert: pinning (or CA not trusted) -> 3.3 'pinned' candidate
        self.emit({"kind": "tls-client-reject", "sni": data.context.client.sni,
                   "dst": list(data.context.server.address or ()),
                   "error": str(data.conn.error)[:200]})

    def tls_failed_server(self, data: tls.TlsData):
        self.emit({"kind": "tls-upstream-fail", "sni": data.context.client.sni,
                   "dst": list(data.context.server.address or ()), "error": str(data.conn.error)[:200]})

    def tcp_start(self, flow):
        self.emit({"kind": "tcp", "dst": list(flow.server_conn.address or ()), "sni": flow.client_conn.sni})


addons = [Recon()]
