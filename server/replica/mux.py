"""R1 single-port front door (cloud/server-replica DD-15/DD-16).

The real speaker reaches the replica through Windows portproxy 192.168.50.10:{443,80,8888,8003} -> WSL:<port>,
so every device-side port lands on ONE replica port and the original port is lost. Routing therefore uses
only what the client sends:
  * first byte 0x16 (TLS ClientHello) -> TLS with the replica leaf (SAN = all replicated names);
    SNI callback offers ALPN h2 ONLY to jp-h2asr.ainirobot.com (all other SNIs get http/1.1 only);
    ALPN h2 -> h2asr.serve_conn (jp-h2asr /streaming-asr), else HTTP/1.1;
  * anything else -> plain HTTP/1.1 (jp-api.update:80, jp-h2tts:8003, xb.asr:8003, LAN media on :80).
HTTP/1.1 requests pick their role from the Host header (port stripped) and the path (ROLE_BY_HOST below).
"""
import socket, ssl, threading
import front, h2asr

H2_SNI = {"jp-h2asr.ainirobot.com"}

ROLE_BY_HOST = {
    "jp-ovs.ainirobot.com": "front",
    "jp-xiaobaoapispeaker.ainirobot.com": "front",
    "jp-passport.ainirobot.com": "passport",
    "jp-h2tts.ainirobot.com": "tts",
    "xb.asr.ainirobot.com": "tts",
    "jp-api.update.ainirobot.com": "ota",
}


def role_for(host, path):
    if path.startswith("/ainirobot/"):
        return "media"
    return ROLE_BY_HOST.get(host, "front")


class _Srv:
    """Minimal stand-in for the socketserver object BaseHTTPRequestHandler expects."""
    role = "mux"
    role_for = staticmethod(role_for)


def serve_mux(host, port, certfile, keyfile, log, backend=None):
    ctx_h1 = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx_h1.load_cert_chain(certfile, keyfile)
    ctx_h1.set_alpn_protocols(["http/1.1"])

    ctx_h2 = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx_h2.load_cert_chain(certfile, keyfile)
    ctx_h2.set_alpn_protocols(["h2", "http/1.1"])

    def sni_cb(s, name, c):  # per-socket: record SNI on SSLSocket and offer h2 ONLY for jp-h2asr
        s.replica_sni = name
        if name and name.lower() in H2_SNI:
            s.context = ctx_h2
    ctx_h1.sni_callback = sni_cb
    ls = socket.create_server((host, port), reuse_port=False)
    srv = _Srv()

    def conn(raw, addr):
        st = {"peer": addr[0], "tls": False, "alpn": None, "sni": None}
        try:
            raw.settimeout(60)
            first = raw.recv(1, socket.MSG_PEEK)
            if not first:
                return
            sock = raw
            if first[0] == 0x16:
                sock = ctx_h1.wrap_socket(raw, server_side=True)
                st["tls"], st["alpn"] = True, sock.selected_alpn_protocol()
                st["sni"] = getattr(sock, "replica_sni", None)
                if st["alpn"] == "h2":
                    log.write({"kind": "replica", "role": "h2asr", "event": "tls-accepted", "alpn": "h2",
                               "sni": st["sni"], "tls_version": sock.version()})
                    h2asr.serve_conn(sock, log, backend, {"tls": True, "alpn": "h2", "sni": st["sni"],
                                                          "bytes": 0, "preface": None})
                    return
            front.Handler(sock, addr, srv)
        except Exception as e:
            log.write({"kind": "replica-error", "role": "mux", "error": type(e).__name__, "detail": str(e)[:160],
                       **st})
        finally:
            try:
                raw.close()
            except OSError:
                pass

    def accept_loop():
        while True:
            raw, addr = ls.accept()
            threading.Thread(target=conn, args=(raw, addr), daemon=True).start()

    threading.Thread(target=accept_loop, name="replica-mux", daemon=True).start()
    return ls
