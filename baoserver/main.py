"""baoserver entry point (P0: zero wire behaviour change vs server/replica).

Supports:
  * --config <path> (default /etc/baoserver/baoserver.toml; falls back to CLI flags if omitted & absent)
  * listen.mode = "mux" (WSL single-port 8120)
  * listen.mode = "direct" (LXC multi-port 443/80/8888/8003 sharing the same mux handlers)
  * listen.mode = "roles" (per-role ports from --base-port, for emulator harness)
  * /healthz and /readyz on health.bind:health.port (when enabled)
"""
from __future__ import annotations

import argparse
import io
import json
import os
import signal
import sys
import threading
import wave

from baoserver.agent import build_agent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_MEDIA_DIR,
    DEFAULT_PORTS_PATH,
    DEFAULT_RULES_PATH,
    BaoConfig,
    check_secret_file,
    load_config,
    parse_host_port,
)
from baoserver.core.conversation import ConversationManager
from baoserver.core.mapper import DEFAULT_MAPPER
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.turns import TurnStore
from baoserver.edge import h2asr, h2tts, http1, mux, nlu, stubs  # noqa: F401 (registers routes)
from baoserver.edge.http1 import JsonlLog, Response, json_resp, route
from baoserver.edge.mqtt_broker import MqttDownlinkBroker
from baoserver.ops.health import HealthTracker, serve_health
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.http_server import serve_portal
from baoserver.portal.mqtt_routes import resync_device_alarms_on_ready
from baoserver.providers.media.range_proxy import RangeUnsatisfiableError, parse_range
from baoserver.providers.media.standalone import MediaRouterClient
from baoserver.providers.media.ytlite import YtliteClient, YtliteError
from baoserver.providers.speech import LocalSpeechBackend, synthesize_tone_pcm
from baoserver.providers.tts import build_tts_provider

MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}
MEDIA_DIR = DEFAULT_MEDIA_DIR
YTLITE_CLIENT: YtliteClient | None = None
MEDIA_QUEUE: MediaQueueManager | None = None
YTLITE_COORDINATOR = None
PORTAL_RUNTIME: PortalRuntime | None = None
_ALARM_CHIME_WAV_CACHE: bytes | None = None


def _build_alarm_chime_wav_bytes() -> bytes:
    """Build seekable RIFF/WAV fallback chime (16kHz mono s16le) using synthesize_tone_pcm."""
    global _ALARM_CHIME_WAV_CACHE
    if _ALARM_CHIME_WAV_CACHE is not None:
        return _ALARM_CHIME_WAV_CACHE
    pcm, _meta = synthesize_tone_pcm(16000)
    # Repeat 3 chimes (~1.3s+) so Android MediaPlayer reports duration > 0 cleanly.
    full_pcm = (pcm + (b"\x00" * (16000 // 5) * 2)) * 3
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(full_pcm)
    _ALARM_CHIME_WAV_CACHE = buf.getvalue()
    return _ALARM_CHIME_WAV_CACHE


def _serve_fallback_alarm_chime_wav(req) -> Response:
    """Serve RIFF/WAV fallback alarm chime supporting HEAD, GET, and byte-Range 206."""
    wav_bytes = _build_alarm_chime_wav_bytes()
    total = len(wav_bytes)
    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    req.note["alarm_fallback_chime"] = True
    try:
        parsed_rng = parse_range(rng or None, total)
    except RangeUnsatisfiableError:
        return Response(
            416,
            b"",
            "audio/wav",
            {"Accept-Ranges": "bytes", "Content-Range": f"bytes */{total}"},
            content_length=0,
        )
    if parsed_rng is not None:
        start, end = parsed_rng
        slice_len = end - start + 1
        body = b"" if req.method == "HEAD" else wav_bytes[start : end + 1]
        return Response(
            206,
            body,
            "audio/wav",
            {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}"},
            content_length=slice_len,
        )
    body = b"" if req.method == "HEAD" else wav_bytes
    return Response(
        200,
        body,
        "audio/wav",
        {"Accept-Ranges": "bytes"},
        content_length=total,
    )


def _stream_ytlite_video(req, video_id: str, *, allow_chime_fallback: bool = False) -> Response:
    if (
        YTLITE_CLIENT is None
        or (not allow_chime_fallback and YTLITE_COORDINATOR is not None and not YTLITE_COORDINATOR.is_enabled())
        or not YTLITE_CLIENT.is_enabled()
    ):
        if YTLITE_COORDINATOR is not None:
            YTLITE_COORDINATOR.record_stream(False, 503, video_id, "YTLITE_DISABLED")
        if allow_chime_fallback:
            return _serve_fallback_alarm_chime_wav(req)
        return json_resp({"code": "503", "error": "YTLITE_DISABLED", "desc": "ytlite media proxy disabled"}, 503)

    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    try:
        stream = YTLITE_CLIENT.open_audio_stream(
            video_id,
            method=req.method,
            range_header=rng or None,
        )
    except YtliteError as exc:
        status = exc.http_status or 502
        if YTLITE_COORDINATOR is not None:
            YTLITE_COORDINATOR.record_stream(False, status, video_id, exc.code)
        if allow_chime_fallback:
            return _serve_fallback_alarm_chime_wav(req)
        return json_resp({"code": str(status), "error": exc.code, "desc": exc.message}, status)

    hdrs = dict(stream.response_headers())
    hdrs.setdefault("Accept-Ranges", "bytes")
    if stream.status not in (200, 206):
        if YTLITE_COORDINATOR is not None:
            YTLITE_COORDINATOR.record_stream(False, stream.status, video_id, f"http_{stream.status}")
        try:
            err_body = b"" if req.method == "HEAD" else stream._resp.read(65536)
        finally:
            stream.close()
        if allow_chime_fallback:
            return _serve_fallback_alarm_chime_wav(req)
        return Response(
            stream.status,
            err_body,
            stream.content_type,
            hdrs,
            content_length=stream.content_length if req.method == "HEAD" else None,
        )

    if YTLITE_COORDINATOR is not None:
        YTLITE_COORDINATOR.record_stream(True, stream.status, video_id, None)

    if req.method == "HEAD":
        stream.close()
        return Response(
            stream.status,
            b"",
            stream.content_type,
            hdrs,
            content_length=stream.content_length,
        )

    return Response(
        stream.status,
        b"",
        stream.content_type,
        hdrs,
        stream=stream.iter_chunks(),
        content_length=stream.content_length,
        on_close=stream.close,
    )


@route("media", "GET", r"/ainirobot/yt/[A-Za-z0-9_-]+\.m4a")
def ytlite_media_proxy(req):
    if MEDIA_QUEUE is None:
        if YTLITE_COORDINATOR is not None:
            YTLITE_COORDINATOR.record_stream(False, 503, "", "YTLITE_DISABLED")
        return json_resp({"code": "503", "error": "YTLITE_DISABLED", "desc": "ytlite media proxy disabled"}, 503)
    token = req.path[len("/ainirobot/yt/") : -len(".m4a")]
    video_id = MEDIA_QUEUE.resolve_token(token)
    if not video_id:
        return json_resp({"code": "404", "desc": "media token not found or expired"}, 404)
    return _stream_ytlite_video(req, video_id, allow_chime_fallback=False)


@route("media", "GET", r"/ainirobot/alarm/[A-Za-z0-9_-]+\.m4a")
def alarm_ringtone_proxy(req):
    if PORTAL_RUNTIME is None:
        return json_resp({"code": "404", "desc": "alarm ringtone unavailable"}, 404)
    alarm_id = req.path[len("/ainirobot/alarm/") : -len(".m4a")]
    alarm = PORTAL_RUNTIME.box_controls.get_alarm_by_id_for_audio(alarm_id)
    if alarm is None or alarm.get("ringtone_type") != "youtube":
        return json_resp({"code": "404", "desc": "alarm ringtone not found"}, 404)
    vid = str(alarm.get("ringtone_video_id") or "").strip()
    if not vid:
        return _serve_fallback_alarm_chime_wav(req)
    return _stream_ytlite_video(req, vid, allow_chime_fallback=True)


@route("media", "GET", r"/ainirobot/[A-Za-z0-9._-]+")
def media_file(req):
    p = os.path.join(MEDIA_DIR, os.path.basename(req.path))
    if not os.path.isfile(p):
        return json_resp({"code": "404"}, 404)
    with open(p, "rb") as f:
        data = f.read()
    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    ct = MIME.get(os.path.splitext(p)[1], "application/octet-stream")
    if rng.startswith("bytes="):
        a, _, b = rng[6:].partition("-")
        a = int(a or 0)
        b = int(b) if b else len(data) - 1
        part = data[a : b + 1]
        return Response(
            206,
            part,
            ct,
            {
                "Content-Range": "bytes %d-%d/%d" % (a, a + len(part) - 1, len(data)),
                "Accept-Ranges": "bytes",
            },
        )
    return Response(200, data, ct, {"Accept-Ranges": "bytes"})


def _build_arg_parser():
    ap = argparse.ArgumentParser(prog="baoserver")
    ap.add_argument("--config", help=f"TOML config path (default {DEFAULT_CONFIG_PATH} if present)")
    ap.add_argument("--base-port", type=int, default=None)
    ap.add_argument("--bind", default=None)
    ap.add_argument("--log", default=None)
    ap.add_argument("--media-host", default=None, help="host part of LAN audio URLs as the client sees it")
    ap.add_argument("--h2-cert", default=None)
    ap.add_argument("--h2-key", default=None)
    ap.add_argument("--agent", default=None, help="override agent.adapter (e.g. rules, echo)")
    ap.add_argument("--agent-url", default=None)
    ap.add_argument(
        "--mux-port",
        type=int,
        default=None,
        help="single-port mux listener (needs --tls-cert/--tls-key)",
    )
    ap.add_argument("--direct", action="store_true", help="bind config [listen].direct ports (443/80/8888/8003)")
    ap.add_argument("--tls-cert", default=None)
    ap.add_argument("--tls-key", default=None)
    ap.add_argument("--health-port", type=int, default=None, help="override healthz/readyz port (0 disables)")
    return ap


def _load_effective_config(args) -> BaoConfig:
    if args.config:
        cfg = load_config(args.config, require_config=True)
    elif os.environ.get("BAOSERVER_CONFIG"):
        cfg = load_config(os.environ["BAOSERVER_CONFIG"], require_config=True)
    elif os.path.exists(DEFAULT_CONFIG_PATH):
        cfg = load_config(DEFAULT_CONFIG_PATH, require_config=True)
    else:
        cfg = load_config(DEFAULT_CONFIG_PATH, require_config=False)
        cfg.listen.mode = "roles"
        cfg.media.host = "10.200.2.2"
        cfg.log.dir = ""
        cfg.health.enabled = False

    if args.base_port is not None:
        cfg.listen.base_port = args.base_port
        if not args.mux_port and not args.direct:
            cfg.listen.mode = "roles"
    if args.bind is not None:
        cfg.listen.bind = args.bind
        if args.mux_port is not None:
            _, p = parse_host_port(cfg.listen.mux)
            cfg.listen.mux = f"{args.bind}:{p}"
    if args.mux_port is not None:
        cfg.listen.mode = "mux"
        bind_h = args.bind or parse_host_port(cfg.listen.mux)[0]
        cfg.listen.mux = f"{bind_h}:{args.mux_port}"
    if args.direct:
        cfg.listen.mode = "direct"
    if args.media_host is not None:
        cfg.media.host = args.media_host
    if args.tls_cert is not None:
        cfg.tls.cert_file = args.tls_cert
    if args.tls_key is not None:
        cfg.tls.key_file = args.tls_key
    if args.h2_cert is not None and not cfg.tls.cert_file:
        cfg.tls.cert_file = args.h2_cert
    if args.h2_key is not None and not cfg.tls.key_file:
        cfg.tls.key_file = args.h2_key
    if args.agent is not None:
        cfg.agent.adapter = args.agent
    if args.agent_url is not None:
        cfg.agent.adapter = "http"
        cfg.agent.hook_url = args.agent_url
    if args.log is not None:
        cfg.log.file = args.log
    if args.health_port is not None:
        if args.health_port <= 0:
            cfg.health.enabled = False
        else:
            cfg.health.enabled = True
            cfg.health.port = args.health_port
    if cfg.tls.key_file:
        check_secret_file(cfg.tls.key_file, required=True)
    return cfg


def start_server(cfg: BaoConfig):
    global MEDIA_DIR, YTLITE_CLIENT, MEDIA_QUEUE, YTLITE_COORDINATOR, PORTAL_RUNTIME
    MEDIA_DIR = cfg.media.dir
    PORTAL_RUNTIME = None

    with open(DEFAULT_PORTS_PATH, encoding="utf-8") as f:
        ports_def = json.load(f)["roles"]
    role_ports = {r: cfg.listen.base_port + v["offset"] for r, v in ports_def.items()}

    log_file = cfg.log.file
    error_file = None
    if not log_file and cfg.log.dir:
        os.makedirs(cfg.log.dir, exist_ok=True)
        log_file = os.path.join(cfg.log.dir, "baoserver.jsonl")
        error_file = os.path.join(cfg.log.dir, "error.jsonl")
    elif log_file:
        error_file = os.path.join(os.path.dirname(os.path.abspath(log_file)), "error.jsonl")

    if cfg.listen.mode == "roles":
        media_base = f"http://{cfg.media.host}:{role_ports['media']}/ainirobot"
    else:
        media_base = f"http://{cfg.media.host}/ainirobot"

    ytlite_client = None
    media_queue = None
    ytlite_public_base = (cfg.ytlite.public_base_url or "").strip().rstrip("/")
    if not ytlite_public_base:
        ytlite_public_base = f"http://{cfg.media.host}:{role_ports['media']}" if cfg.listen.mode == "roles" else f"http://{cfg.media.host}"
    if cfg.ytlite.enabled or cfg.portal.enabled:
        ytlite_client = MediaRouterClient.from_config(cfg.ytlite)
        media_queue = MediaQueueManager(
            ttl_s=float(cfg.ytlite.queue_ttl_s),
            max_devices=cfg.ytlite.max_queue_devices,
            max_tokens=cfg.ytlite.max_queue_tokens,
        )
    YTLITE_CLIENT = ytlite_client
    MEDIA_QUEUE = media_queue
    YTLITE_COORDINATOR = None

    rules_path = cfg.agent.rules_file or DEFAULT_RULES_PATH
    rt = RuleTableHook(path=rules_path, media_base=media_base)
    agent = build_agent(
        cfg,
        rules_engine=rt,
        media_base=media_base,
        ytlite_client=ytlite_client,
        media_queue=media_queue,
    )
    turn_store = TurnStore(
        ttl_s=cfg.agent.turn_ttl_s,
        max_entries=cfg.agent.turn_max_entries,
    )
    conversation = ConversationManager(
        final_time_out_ms=cfg.device.final_time_out_ms,
        send_margin_ms=cfg.device.send_margin_ms,
        late_capture_timeout_s=cfg.device.late_capture_timeout_s,
        late_ttl_s=cfg.device.late_ttl_s,
        max_history_turns=cfg.device.max_history_turns,
        session_idle_s=float(cfg.agent.session_idle_s),
    )
    nlu.configure(
        agent=agent,
        turn_store=turn_store,
        conversation=conversation,
        mapper=DEFAULT_MAPPER,
        hook=nlu.AgentHookBridge(agent),
        deadline_ms=conversation.compute_deadline_ms(),
        device_id=cfg.device.default_id,
        locale=cfg.device.locale,
        media_queue=media_queue,
        ytlite_public_base_url=ytlite_public_base,
    )

    backend = LocalSpeechBackend(
        canned_fallback=cfg.stt.canned_fallback,
        tts_speed=cfg.tts.speed,
        rules_path=rt.path,
        tts_model_dir=cfg.tts.model_dir,
        asr_model_dir=cfg.stt.model_dir,
        tts_python=cfg.tts.python_bin,
        asr_python=cfg.stt.python_bin,
        enable_tts=False,
    )
    tts_provider = build_tts_provider(cfg)
    h2tts.configure(
        tts_provider,
        header_per_chunk=cfg.tts.header_per_chunk,
        chunk_max_chars=cfg.tts.chunk_max_chars,
        first_chunk_max_chars=cfg.tts.first_chunk_max_chars,
        single_chunk_max_chars=cfg.tts.single_chunk_max_chars,
        chunk_late_s=cfg.tts.chunk_late_s,
        session_ttl_s=cfg.tts.session_ttl_s,
    )
    tracker = HealthTracker(cfg, backend=backend, tts_provider=tts_provider)

    log = JsonlLog(log_file, error_path=error_file, on_record=tracker.record_log_event)
    http1.LOG = log

    portal_runtime = None
    portal_srv = None
    if cfg.portal.enabled:
        portal_runtime = PortalRuntime(
            cfg,
            tts_provider=tts_provider,
            ytlite_client=ytlite_client,
            media_queue=media_queue,
            log_fn=log.write,
        )
        PORTAL_RUNTIME = portal_runtime
        YTLITE_COORDINATOR = portal_runtime.ytlite_coordinator
        nlu.PORTAL = portal_runtime
        nlu.YTLITE_COORDINATOR = portal_runtime.ytlite_coordinator
        if hasattr(agent, "set_ytlite_runtime"):
            agent.set_ytlite_runtime(
                policy_fn=portal_runtime.resolve_llm_ytlite_policy,
                search_telemetry_fn=portal_runtime.ytlite_coordinator.record_search,
                denial_telemetry_fn=portal_runtime.ytlite_coordinator.record_denial,
                log_fn=log.write,
            )
        h2tts.PORTAL = portal_runtime
        h2tts.POLICY_RESOLVER = portal_runtime.resolve_tts_overrides
        stubs.configure_stubs(
            alarms_provider=portal_runtime.box_controls.list_alarms_for_device,
            mqtt_register_provider=portal_runtime.mqtt_store.provision_device,
        )

    mqtt_broker = None
    if cfg.mqtt_broker.enabled and portal_runtime is not None:
        m_cert = cfg.mqtt_broker.tls_cert_file or cfg.tls.cert_file
        m_key = cfg.mqtt_broker.tls_key_file or cfg.tls.key_file
        if m_key:
            check_secret_file(m_key, required=True)
        mqtt_broker = MqttDownlinkBroker(
            bind=cfg.mqtt_broker.bind,
            port=cfg.mqtt_broker.port,
            cert_file=m_cert,
            key_file=m_key,
            auth_fn=lambda cid, user, pwd: portal_runtime.mqtt_store.verify_connect_auth(
                client_id=cid, username=user, password=pwd
            ),
            session_state_fn=lambda devid, online, connected: portal_runtime.mqtt_store.mark_session_state(
                devid, online=online, connected=connected
            ),
            on_subscribe_fn=lambda devid, topics: portal_runtime.mqtt_store.mark_subscribed(
                devid, topics
            ),
            on_device_ready_fn=lambda devid: resync_device_alarms_on_ready(portal_runtime, devid),
            product_key=cfg.mqtt_broker.product_key,
            keepalive_s=cfg.mqtt_broker.keepalive_s,
            allow_insecure_dev=cfg.portal.allow_insecure_http_dev,
            log_fn=log.write,
        )
        mqtt_broker.start()
        portal_runtime.set_mqtt_broker(mqtt_broker)
        tracker.set_mqtt_broker(mqtt_broker)

    listeners = []
    raw_dir = cfg.log.raw_dir or os.environ.get("REPLICA_RAW_DIR")
    if cfg.listen.mode == "mux":
        host, mport = parse_host_port(cfg.listen.mux)
        ls = mux.serve_mux(
            host,
            mport,
            cfg.tls.cert_file,
            cfg.tls.key_file,
            log,
            backend,
            h2_sni=cfg.listen.h2_sni,
            raw_dir=raw_dir,
        )
        listeners.append(ls)
        reported_ports = {"mux": mport}
    elif cfg.listen.mode == "direct":
        addrs = [parse_host_port(spec) for spec in cfg.listen.direct]
        listeners.extend(
            mux.serve_direct(
                addrs,
                cfg.tls.cert_file,
                cfg.tls.key_file,
                log,
                backend,
                h2_sni=cfg.listen.h2_sni,
                raw_dir=raw_dir,
            )
        )
        reported_ports = {"direct": [p for _, p in addrs]}
    else:
        for role in ("front", "passport", "tts", "ota", "media"):
            listeners.append(http1.serve(role, cfg.listen.bind, role_ports[role]))
        if cfg.tls.cert_file and cfg.tls.key_file:
            listeners.append(
                h2asr.serve_h2(
                    cfg.listen.bind,
                    role_ports["h2asr"],
                    cfg.tls.cert_file,
                    cfg.tls.key_file,
                    log,
                    backend,
                    raw_dir=raw_dir,
                )
            )
        reported_ports = role_ports

    tracker.set_listeners(listeners)
    health_srv = None
    if cfg.health.enabled:
        health_srv = serve_health(cfg.health.bind, cfg.health.port, tracker)
        tracker.start_prober()

    if portal_runtime is not None:
        portal_srv = serve_portal(
            cfg.portal.bind,
            cfg.portal.port,
            portal_runtime,
            certfile=cfg.portal.tls_cert_file,
            keyfile=cfg.portal.tls_key_file,
            log_fn=log.write,
        )

    log.write(
        {
            "kind": "replica-start",
            "mode": cfg.listen.mode,
            "ports": reported_ports,
            "media_base": media_base,
            "h2asr": bool(cfg.tls.cert_file),
            "agent": agent.name,
            "health": f"http://{cfg.health.bind}:{cfg.health.port}" if health_srv else None,
            "portal": (
                f"{'https' if cfg.portal.tls_cert_file else 'http'}://{cfg.portal.bind}:{cfg.portal.port}/portal/"
                if portal_srv
                else None
            ),
        }
    )
    return {
        "cfg": cfg,
        "log": log,
        "backend": backend,
        "tts_provider": tts_provider,
        "agent": agent,
        "turn_store": turn_store,
        "conversation": conversation,
        "tracker": tracker,
        "listeners": listeners,
        "health_srv": health_srv,
        "portal_runtime": portal_runtime,
        "portal_srv": portal_srv,
        "mqtt_broker": mqtt_broker,
    }


def main(argv=None):
    args = _build_arg_parser().parse_args(argv)
    cfg = _load_effective_config(args)
    runtime = start_server(cfg)
    ev = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ev.set())
    signal.signal(signal.SIGINT, lambda *_: ev.set())
    try:
        ev.wait()
    finally:
        runtime["tracker"].stop_prober()
        if runtime.get("mqtt_broker"):
            runtime["mqtt_broker"].close()
        if runtime["portal_srv"]:
            runtime["portal_srv"].shutdown()
            runtime["portal_srv"].server_close()
        if runtime["portal_runtime"]:
            runtime["portal_runtime"].close()
        if runtime["health_srv"]:
            runtime["health_srv"].shutdown()
            runtime["health_srv"].server_close()
        for ls in runtime["listeners"]:
            try:
                if hasattr(ls, "shutdown"):
                    ls.shutdown()
                if hasattr(ls, "server_close"):
                    ls.server_close()
                else:
                    ls.close()
            except Exception:
                pass
        runtime["tts_provider"].close()
        runtime["backend"].close()
        runtime["log"].close()


if __name__ == "__main__":
    main()
