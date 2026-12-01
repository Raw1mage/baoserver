"""Replica entry point (cloud/server-replica tasks 2.5, 2.7; wires 2.2-2.6).

Roles and ports come from ports.json (offset from --base-port; emulator runs use the test range 18120).
  front    jp-ovs /intent/invoke + jp-xiaobaoapispeaker speaker API (plain HTTP behind the mitm harness)
  passport jp-passport :8888
  tts      jp-h2tts :8003 /text2audio and xb.asr :8003 /text-asr/v1 (push text-query, DD-11 fallback)
  ota      jp-api.update :80 /check/*
  h2asr    jp-h2asr TLS + h2 (needs --h2-cert/--h2-key)
  media    LAN audio host: work/replica/media/ under /ainirobot/ (DD-6)
Usage: python3 main.py --base-port 18120 [--log <jsonl>] [--media-host 10.200.2.2] [--h2-cert c --h2-key k]
       [--agent-url http://127.0.0.1:18126/hook]
"""
import argparse, json, os, signal, sys, threading
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import front
from front import route, Response, json_resp
import stubs, nlu, h2asr, h2tts, agent_hook
from speech_backend import LocalSpeechBackend

REPO = os.path.dirname(os.path.dirname(HERE))
MEDIA_DIR = os.path.join(REPO, "work", "replica", "media")
MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}


@route("media", "GET", r"/ainirobot/[A-Za-z0-9._-]+")
def media_file(req):
    p = os.path.join(MEDIA_DIR, os.path.basename(req.path))
    if not os.path.isfile(p):
        return json_resp({"code": "404"}, 404)
    data = open(p, "rb").read()
    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    ct = MIME.get(os.path.splitext(p)[1], "application/octet-stream")
    if rng.startswith("bytes="):
        a, _, b = rng[6:].partition("-")
        a = int(a or 0); b = int(b) if b else len(data) - 1
        part = data[a:b + 1]
        return Response(206, part, ct, {"Content-Range": "bytes %d-%d/%d" % (a, a + len(part) - 1, len(data)),
                                        "Accept-Ranges": "bytes"})
    return Response(200, data, ct, {"Accept-Ranges": "bytes"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-port", type=int, default=18120)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--log")
    ap.add_argument("--media-host", default="10.200.2.2", help="host part of LAN audio URLs as the client sees it")
    ap.add_argument("--h2-cert"); ap.add_argument("--h2-key")
    ap.add_argument("--agent-url")
    ap.add_argument("--mux-port", type=int, help="R1 single-port front door (DD-16): TLS/plain + Host routing; "
                    "needs --tls-cert/--tls-key; per-role listeners are not started")
    ap.add_argument("--tls-cert"); ap.add_argument("--tls-key")
    a = ap.parse_args()
    ports = json.load(open(os.path.join(HERE, "ports.json")))["roles"]
    port = {r: a.base_port + v["offset"] for r, v in ports.items()}
    if a.log:
        front.LOG = front.JsonlLog(a.log)
    media_base = "http://%s:%d/ainirobot" % (a.media_host, port["media"])
    rt = agent_hook.RuleTableHook(media_base=media_base)
    nlu.HOOK = agent_hook.HttpHook(a.agent_url, rt) if a.agent_url else rt
    backend = LocalSpeechBackend(rules_path=rt.path)
    h2tts.BACKEND = backend
    if a.mux_port:
        import mux
        media_base = "http://%s/ainirobot" % a.media_host  # device side: Windows portproxy :80 -> mux
        rt.media_base = media_base
        mux.serve_mux(a.bind, a.mux_port, a.tls_cert, a.tls_key, front.LOG, backend)
        port = {"mux": a.mux_port}
    else:
        for role in ("front", "passport", "tts", "ota", "media"):
            front.serve(role, a.bind, port[role])
        if a.h2_cert:
            h2asr.serve_h2(a.bind, port["h2asr"], a.h2_cert, a.h2_key, front.LOG, backend)
    front.LOG.write({"kind": "replica-start", "ports": port, "media_base": media_base,
                     "h2asr": bool(a.h2_cert), "agent": "http" if a.agent_url else "rules"})
    ev = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ev.set())
    signal.signal(signal.SIGINT, lambda *_: ev.set())
    ev.wait()


if __name__ == "__main__":
    main()
