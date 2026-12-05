"""Front-door listeners: single-port mux (WSL) and multi-port direct 443/80/8888/8003 (LXC).

Both modes share the exact same connection handler:
  * first byte 0x16 (TLS ClientHello) -> TLS with leaf cert; SNI callback offers ALPN h2 ONLY to
    configured H2_SNI hosts (default: jp-h2asr.ainirobot.com); ALPN h2 -> h2asr.serve_conn, else HTTP/1.1;
  * anything else -> plain HTTP/1.1 routed by Host header and /ainirobot/* path.
"""
from __future__ import annotations

import errno
import socket
import ssl
import threading
import time
import weakref

from baoserver.edge import h2asr, http1

_CLOSED_ACCEPT_ERRNOS = frozenset({errno.EBADF, errno.ENOTSOCK})
_RESOURCE_ACCEPT_ERRNOS = frozenset(
    getattr(errno, name)
    for name in ("EMFILE", "ENFILE", "ENOMEM", "ENOBUFS")
    if hasattr(errno, name)
)
_ACCEPT_LOG_INTERVAL_S = 5.0
_LISTENER_LOCK = threading.Lock()
_LISTENER_STATES: weakref.WeakKeyDictionary[object, dict[str, object]] = weakref.WeakKeyDictionary()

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


def _build_tls_contexts(certfile, keyfile, h2_sni=None):
    sni_set = {s.lower() for s in (h2_sni or H2_SNI)}
    ctx_h1 = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx_h1.load_cert_chain(certfile, keyfile)
    ctx_h1.set_alpn_protocols(["http/1.1"])

    ctx_h2 = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx_h2.load_cert_chain(certfile, keyfile)
    ctx_h2.set_alpn_protocols(["h2", "http/1.1"])

    def sni_cb(s, name, c):
        s.replica_sni = name
        if name and name.lower() in sni_set:
            s.context = ctx_h2

    ctx_h1.sni_callback = sni_cb
    return ctx_h1


def _handle_conn(raw, addr, ctx_h1, srv, log, backend=None, raw_dir=None):
    st = {"peer": addr[0], "tls": False, "alpn": None, "sni": None}
    sock = raw
    try:
        raw.settimeout(60)
        first = raw.recv(1, socket.MSG_PEEK)
        if not first:
            return
        if first[0] == 0x16:
            if ctx_h1 is None:
                raise RuntimeError("TLS ClientHello received but TLS cert/key not configured")
            sock = ctx_h1.wrap_socket(raw, server_side=True)
            st["tls"], st["alpn"] = True, sock.selected_alpn_protocol()
            st["sni"] = getattr(sock, "replica_sni", None)
            if st["alpn"] == "h2":
                log.write(
                    {
                        "kind": "replica",
                        "role": "h2asr",
                        "event": "tls-accepted",
                        "alpn": "h2",
                        "sni": st["sni"],
                        "tls_version": sock.version(),
                    }
                )
                h2asr.serve_conn(
                    sock,
                    log,
                    backend,
                    {"tls": True, "alpn": "h2", "sni": st["sni"], "bytes": 0, "preface": None},
                    raw_dir=raw_dir,
                )
                return
        http1.Handler(sock, addr, srv)
    except Exception as e:
        log.write(
            {
                "kind": "replica-error",
                "role": "mux",
                "error": type(e).__name__,
                "detail": str(e)[:160],
                **st,
            }
        )
    finally:
        if sock is not raw:
            try:
                sock.close()
            except OSError:
                pass
        try:
            raw.close()
        except OSError:
            pass


def _socket_fd(ls) -> int:
    try:
        return int(getattr(ls, "fileno", lambda: -1)())
    except OSError:
        return -1


def is_listener_alive(ls) -> bool:
    """Return True when listener `ls` has a valid fd and an active mux accept loop."""
    if _socket_fd(ls) < 0:
        return False
    with _LISTENER_LOCK:
        state = _LISTENER_STATES.get(ls)
    if state is None:
        return True
    th = state.get("thread")
    return bool(state.get("alive")) and isinstance(th, threading.Thread) and th.is_alive()


def _log_accept_error(log, *, listener_name: str, exc: BaseException, event: str) -> None:
    if log is None:
        return
    try:
        log.write(
            {
                "kind": "replica-error",
                "role": "mux",
                "event": event,
                "listener": listener_name,
                "errno": getattr(exc, "errno", None),
                "error": type(exc).__name__,
                "detail": str(exc)[:160],
            }
        )
    except Exception:
        pass


def _start_listener(host, port, ctx_h1, srv, log, backend=None, raw_dir=None, name="baoserver-mux"):
    ls = socket.create_server((host, port), reuse_port=False)
    state: dict[str, object] = {"alive": True, "thread": None}

    def accept_loop():
        last_err_log = -_ACCEPT_LOG_INTERVAL_S
        try:
            while True:
                try:
                    raw, addr = ls.accept()
                except OSError as exc:
                    if exc.errno in _CLOSED_ACCEPT_ERRNOS or _socket_fd(ls) < 0:
                        break
                    now = time.monotonic()
                    if now - last_err_log >= _ACCEPT_LOG_INTERVAL_S:
                        last_err_log = now
                        _log_accept_error(log, listener_name=name, exc=exc, event="accept-transient")
                    time.sleep(0.05 if exc.errno in _RESOURCE_ACCEPT_ERRNOS else 0.01)
                    continue
                try:
                    threading.Thread(
                        target=_handle_conn,
                        args=(raw, addr, ctx_h1, srv, log, backend, raw_dir),
                        daemon=True,
                    ).start()
                except (RuntimeError, OSError) as exc:
                    try:
                        raw.close()
                    except OSError:
                        pass
                    now = time.monotonic()
                    if now - last_err_log >= _ACCEPT_LOG_INTERVAL_S:
                        last_err_log = now
                        _log_accept_error(log, listener_name=name, exc=exc, event="spawn-transient")
                    time.sleep(0.05)
        finally:
            state["alive"] = False

    th = threading.Thread(target=accept_loop, name=name, daemon=True)
    state["thread"] = th
    with _LISTENER_LOCK:
        try:
            _LISTENER_STATES[ls] = state
        except TypeError:
            pass
    th.start()
    return ls


def serve_mux(host, port, certfile, keyfile, log, backend=None, h2_sni=None, raw_dir=None):
    """Single-port mux listener (WSL behind Windows portproxy)."""
    ctx_h1 = _build_tls_contexts(certfile, keyfile, h2_sni=h2_sni)
    srv = _Srv()
    return _start_listener(host, port, ctx_h1, srv, log, backend=backend, raw_dir=raw_dir, name="baoserver-mux")


def serve_direct(listen_addrs, certfile, keyfile, log, backend=None, h2_sni=None, raw_dir=None):
    """Multi-port direct listener (e.g. 443, 80, 8888, 8003 on LXC) sharing the same mux handler."""
    if not listen_addrs:
        raise ValueError("serve_direct requires at least one (host, port) listener")
    ctx_h1 = _build_tls_contexts(certfile, keyfile, h2_sni=h2_sni)
    srv = _Srv()
    sockets = []
    try:
        for host, port in listen_addrs:
            ls = _start_listener(
                host,
                port,
                ctx_h1,
                srv,
                log,
                backend=backend,
                raw_dir=raw_dir,
                name=f"baoserver-direct-{port}",
            )
            sockets.append(ls)
    except Exception:
        for ls in sockets:
            try:
                ls.close()
            except OSError:
                pass
        raise
    return sockets
