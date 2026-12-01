"""mitmproxy addon: emulator-only redirect of jp-*.ainirobot.com to the local replica (cloud/server-replica 2.8, DD-2).

Hosts-file semantics inside the proxy: the app keeps its own Host/SNI; only the upstream changes.
  HTTP(S) flows  -> plain HTTP to 127.0.0.1:<base+offset> with the original Host header kept
  jp-h2asr :443  -> TLS passthrough (not intercepted) to the replica h2 listener (Qnet probe, task 1.3)
  10.200.2.2:<p>   -> 127.0.0.1:<p> (the emulator's alias for the host loopback; LAN media URLs)
Unmapped hosts pass through untouched (stock behaviour). Scrubbed flow log: MITM_OUT/flows.jsonl; raw: MITM_RAW.
Env: REPLICA_BASE (default 18120), MITM_OUT, MITM_RAW.
"""
import json, os, re, sys, time
from mitmproxy import http, tls
from mitmproxy.proxy import server_hooks

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "recon"))
from emu_mitm_addon import body_shape  # noqa: E402  (same scrubbed shape function as recon 3.1)

BASE = int(os.environ.get("REPLICA_BASE", "18120"))
OUT = os.environ["MITM_OUT"]; RAW = os.environ["MITM_RAW"]
# (host, port) -> role offset (ports.json)
MAP = {("jp-ovs.ainirobot.com", 443): 0, ("jp-xiaobaoapispeaker.ainirobot.com", 443): 0,
       ("jp-passport.ainirobot.com", 8888): 1,
       ("jp-h2tts.ainirobot.com", 8003): 2, ("xb.asr.ainirobot.com", 8003): 2,
       ("jp-api.update.ainirobot.com", 80): 3}
H2ASR = {"jp-h2asr.ainirobot.com"}
# guest-resolved IPs of the same names (CONNECT may carry the IP): liveness.json / getent, 2026-11-30
IP_NAMES = {"203.0.113.111": ["jp-h2asr.ainirobot.com", "jp-h2tts.ainirobot.com"]}


class Replica:
    def __init__(self):
        os.makedirs(OUT, exist_ok=True); os.makedirs(RAW, mode=0o700, exist_ok=True)
        self.f = open(os.path.join(OUT, "flows.jsonl"), "a")
        self.raw = open(os.path.join(RAW, "flows-raw.jsonl"), "a"); os.chmod(self.raw.name, 0o600)

    def emit(self, rec, raw=None):
        rec["t"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.f.write(json.dumps(rec, ensure_ascii=False) + "\n"); self.f.flush()
        if raw is not None:
            self.raw.write(json.dumps(raw, ensure_ascii=False) + "\n"); self.raw.flush()

    # ---- jp-h2asr: never intercept, hand the TLS stream to the replica listener ----
    def tls_clienthello(self, data: tls.ClientHelloData):
        sni = data.client_hello.sni or ""
        addr = data.context.server.address or ("", 0)
        if sni in H2ASR or (not sni and addr[1] == 443 and "jp-h2asr.ainirobot.com" in IP_NAMES.get(addr[0], [])):
            data.ignore_connection = True
            data.context.server.address = ("127.0.0.1", BASE + 4)
            self.emit({"kind": "h2asr-passthrough", "sni": sni, "orig_dst": list(addr), "to": BASE + 4,
                       "alpn": [a.decode("ascii", "replace") for a in data.client_hello.alpn_protocols]})

    def server_connect(self, data: server_hooks.ServerConnectionHookData):
        addr = data.server.address
        if addr and addr[0] == "10.200.2.2":
            data.server.address = ("127.0.0.1", addr[1])

    def request(self, flow: http.HTTPFlow):
        host, port = flow.request.pretty_host.lower(), flow.request.port
        off = MAP.get((host, port))
        if off is None and host == "10.200.2.2":
            flow.request.host = "127.0.0.1"; flow.request.headers["Host"] = "10.200.2.2:%d" % port
            flow.metadata["replica"] = "media"
            return
        if off is None:
            return
        flow.metadata["replica"] = off
        flow.request.scheme, flow.request.host, flow.request.port = "http", "127.0.0.1", BASE + off
        flow.request.headers["Host"] = host

    def _rec(self, flow, kind):
        h = flow.request.headers.get("Host", flow.request.pretty_host)
        return {"kind": kind, "host": h.split(":")[0], "path": flow.request.path.split("?")[0],
                "method": flow.request.method, "replica": flow.metadata.get("replica"),
                "client_scheme": "https" if flow.client_conn.tls_established else "http",
                "req_body": body_shape(flow.request)}

    def response(self, flow: http.HTTPFlow):
        rec = self._rec(flow, "http"); rec.update(status=flow.response.status_code, resp_body=body_shape(flow.response))
        self.emit(rec, {"url": flow.request.url, "host": rec["host"], "req": flow.request.get_text(strict=False),
                        "status": flow.response.status_code,
                        "resp": None if "audio" in flow.response.headers.get("content-type", "")
                        else flow.response.get_text(strict=False)})

    def error(self, flow: http.HTTPFlow):
        rec = self._rec(flow, "http-error")
        rec["error"] = re.sub(r"\d+\.\d+\.\d+\.\d+", "<ip>", str(flow.error))[:200]
        self.emit(rec)

    def tls_failed_client(self, data: tls.TlsData):
        self.emit({"kind": "tls-client-reject", "sni": data.context.client.sni, "error": str(data.conn.error)[:200]})


addons = [Replica()]
