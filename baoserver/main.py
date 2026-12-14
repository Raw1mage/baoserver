"""baoserver entry point & slim composition root (A1..A6 wiring)."""
from __future__ import annotations

import argparse
import json
import os
import signal
import threading

from baoserver.agent import AgentError, build_agent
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
from baoserver.edge import h2asr, h2tts, http1, mux, nlu, ports, stubs  # noqa: F401
from baoserver.edge.http1 import JsonlLog, json_resp, route
from baoserver.edge.mqtt_broker import MqttDownlinkBroker
from baoserver.ops.health import HealthTracker, serve_health
from baoserver.portal.db import PortalQuotaError, PortalRateLimitError
from baoserver.portal.http_server import serve_portal
from baoserver.portal.mqtt_routes import resync_device_alarms_on_ready
from baoserver.portal.pairing import is_pairing_utterance
from baoserver.portal.runtime import PortalRuntime
from baoserver.portal.settings import extract_device_id
from baoserver.providers.media.file_range import serve_file_range
from baoserver.providers.media.range_proxy import (
    serve_fallback_alarm_chime_wav,
    serve_static_media_file,
    stream_ytlite_video,
)
from baoserver.providers.media.shared_store import SharedMediaStore
from baoserver.providers.media.standalone import MediaRouterClient
from baoserver.providers.media.ytlite import YtliteClient
from baoserver.providers.speech import LocalSpeechBackend
from baoserver.providers.tts import build_tts_provider

MEDIA_DIR = DEFAULT_MEDIA_DIR
YTLITE_CLIENT: YtliteClient | None = None
MEDIA_QUEUE: MediaQueueManager | None = None
YTLITE_COORDINATOR = None
PORTAL_RUNTIME: PortalRuntime | None = None
SHARED_MEDIA_STORE: SharedMediaStore | None = None
MEDIA_INGEST: Any = None
CACHE_ON_PLAY: bool = False


@route("media", "GET", r"/ainirobot/yt/[A-Za-z0-9_-]+\.m4a")
def ytlite_media_proxy(req):
    if MEDIA_QUEUE is None:
        if YTLITE_COORDINATOR is not None:
            YTLITE_COORDINATOR.record_stream(False, 503, "", "YTLITE_DISABLED")
        return json_resp({"code": "503", "error": "YTLITE_DISABLED", "desc": "ytlite media proxy disabled"}, 503)
    tok = req.path[len("/ainirobot/yt/") : -len(".m4a")]
    ctx = MEDIA_QUEUE.resolve_token_context(tok)
    if not ctx:
        return json_resp({"code": "404", "desc": "media token not found or expired"}, 404)
    video_id, tok_devid, tok_epoch_id = ctx
    return stream_ytlite_video(
        req, video_id,
        ytlite_client=YTLITE_CLIENT, coordinator=YTLITE_COORDINATOR, allow_chime_fallback=False,
        shared_store=SHARED_MEDIA_STORE, ingest_worker=MEDIA_INGEST, cache_on_play=CACHE_ON_PLAY,
        devid=tok_devid, epoch_id=tok_epoch_id, stream_token=tok,
        playback_actor=getattr(PORTAL_RUNTIME, "playback_actor", None),
        on_stream_error=getattr(PORTAL_RUNTIME, "handle_stream_error", None),
        log_fn=http1.LOG.write,
    )


@route("media", "GET", r"/ainirobot/alarm/[A-Za-z0-9_-]+\.m4a")
def alarm_ringtone_proxy(req):
    if PORTAL_RUNTIME is None:
        return json_resp({"code": "404", "desc": "alarm ringtone unavailable"}, 404)
    alarm_id = req.path[len("/ainirobot/alarm/") : -len(".m4a")]
    alarm = PORTAL_RUNTIME.box_controls.get_alarm_by_id_for_audio(alarm_id)
    if alarm is None:
        return json_resp({"code": "404", "desc": "alarm ringtone not found"}, 404)
    rtype = alarm.get("ringtone_type")
    if rtype == "tts":
        path, _outcome = PORTAL_RUNTIME.alarm_tts_cache.get_or_render(alarm)
        if path:
            return serve_file_range(req, path, "audio/mp4")
        return serve_fallback_alarm_chime_wav(req)
    if rtype != "youtube":
        return json_resp({"code": "404", "desc": "alarm ringtone not found"}, 404)
    vid = str(alarm.get("ringtone_video_id") or "").strip()
    if not vid:
        return serve_fallback_alarm_chime_wav(req)
    sched = getattr(PORTAL_RUNTIME, "alarm_scheduler", None)
    return stream_ytlite_video(
        req, vid,
        ytlite_client=YTLITE_CLIENT, coordinator=YTLITE_COORDINATOR, allow_chime_fallback=True,
        shared_store=SHARED_MEDIA_STORE, ingest_worker=MEDIA_INGEST, cache_on_play=CACHE_ON_PLAY,
        on_stream_eof=(lambda info: sched.on_alarm_audio_eof(alarm_id, info)) if sched is not None else None,
    )


@route("media", "GET", r"/ainirobot/alarm_tts_preview/[A-Za-z0-9_-]+\.m4a")
def alarm_tts_preview_proxy(req):
    if PORTAL_RUNTIME is None:
        return json_resp({"code": "404", "desc": "tts preview unavailable"}, 404)
    tok = req.path[len("/ainirobot/alarm_tts_preview/") : -len(".m4a")]
    path = PORTAL_RUNTIME.alarm_tts_cache.resolve_preview_path(tok)
    if not path:
        return json_resp({"code": "404", "desc": "tts preview not found"}, 404)
    return serve_file_range(req, path, "audio/mp4")


@route("media", "GET", r"/ainirobot/[A-Za-z0-9._-]+")
def media_file(req):
    return serve_static_media_file(req, MEDIA_DIR)


def _build_arg_parser() -> argparse.ArgumentParser:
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
    ap.add_argument("--mux-port", type=int, default=None, help="single-port mux listener (needs --tls-cert/--tls-key)")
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
        cfg.listen.mode, cfg.media.host, cfg.log.dir, cfg.health.enabled = "roles", "10.200.2.2", "", False

    if args.base_port is not None:
        cfg.listen.base_port = args.base_port
        if not args.mux_port and not args.direct:
            cfg.listen.mode = "roles"
    if args.bind is not None:
        cfg.listen.bind = args.bind
        if args.mux_port is not None:
            cfg.listen.mux = f"{args.bind}:{parse_host_port(cfg.listen.mux)[1]}"
    if args.mux_port is not None:
        cfg.listen.mode = "mux"
        cfg.listen.mux = f"{args.bind or parse_host_port(cfg.listen.mux)[0]}:{args.mux_port}"
    if args.direct:
        cfg.listen.mode = "direct"
    if args.media_host is not None:
        cfg.media.host = args.media_host
    cfg.tls.cert_file = args.tls_cert or cfg.tls.cert_file or args.h2_cert or ""
    cfg.tls.key_file = args.tls_key or cfg.tls.key_file or args.h2_key or ""
    if args.agent is not None:
        cfg.agent.adapter = args.agent
    if args.agent_url is not None:
        cfg.agent.adapter, cfg.agent.hook_url = "http", args.agent_url
    if args.log is not None:
        cfg.log.file = args.log
    if args.health_port is not None:
        cfg.health.enabled = args.health_port > 0
        if cfg.health.enabled:
            cfg.health.port = args.health_port
    if cfg.tls.key_file:
        check_secret_file(cfg.tls.key_file, required=True)
    return cfg


def _start_listeners(cfg: BaoConfig, role_ports: dict[str, int], log: JsonlLog, backend: LocalSpeechBackend):
    raw_dir = cfg.log.raw_dir or os.environ.get("REPLICA_RAW_DIR")
    listeners: list = []
    if cfg.listen.mode == "mux":
        host, mport = parse_host_port(cfg.listen.mux)
        listeners.append(mux.serve_mux(host, mport, cfg.tls.cert_file, cfg.tls.key_file, log, backend, h2_sni=cfg.listen.h2_sni, raw_dir=raw_dir))
        return listeners, {"mux": mport}
    if cfg.listen.mode == "direct":
        addrs = [parse_host_port(spec) for spec in cfg.listen.direct]
        listeners.extend(mux.serve_direct(addrs, cfg.tls.cert_file, cfg.tls.key_file, log, backend, h2_sni=cfg.listen.h2_sni, raw_dir=raw_dir))
        return listeners, {"direct": [p for _, p in addrs]}
    for role in ("front", "passport", "tts", "ota", "media"):
        listeners.append(http1.serve(role, cfg.listen.bind, role_ports[role]))
    if cfg.tls.cert_file and cfg.tls.key_file:
        listeners.append(h2asr.serve_h2(cfg.listen.bind, role_ports["h2asr"], cfg.tls.cert_file, cfg.tls.key_file, log, backend, raw_dir=raw_dir))
    return listeners, role_ports


def _on_mqtt_device_ready(portal_runtime: PortalRuntime, devid: str) -> None:
    portal_runtime.playback_actor.handle_mqtt_connect_reset(devid)
    portal_runtime.publish_device_bus_snapshot(devid, source="mqtt_ready")
    resync_device_alarms_on_ready(portal_runtime, devid)


def _on_mqtt_session_state(portal_runtime: PortalRuntime, devid: str, online: bool, connected: bool) -> None:
    portal_runtime.mqtt_store.mark_session_state(devid, online=online, connected=connected)
    if connected or not online:
        portal_runtime.publish_device_bus_snapshot(devid, source="mqtt_session")


def _wire_portal_and_mqtt(cfg: BaoConfig, log: JsonlLog, tracker: HealthTracker, tts_provider, ytlite_client, media_queue, agent):
    global YTLITE_COORDINATOR, PORTAL_RUNTIME, SHARED_MEDIA_STORE, MEDIA_INGEST
    if not cfg.portal.enabled:
        return None, None, None
    portal_runtime = PortalRuntime(cfg, tts_provider=tts_provider, ytlite_client=ytlite_client, media_queue=media_queue, log_fn=log.write)
    PORTAL_RUNTIME, YTLITE_COORDINATOR = portal_runtime, portal_runtime.ytlite_coordinator
    SHARED_MEDIA_STORE, MEDIA_INGEST = portal_runtime.shared_media_store, portal_runtime.media_ingest
    ports.configure_services(
        agent=agent, portal=portal_runtime, mqtt_store=portal_runtime.mqtt_store,
        extract_device_id_fn=extract_device_id, is_pairing_utterance_fn=is_pairing_utterance,
        hydrate_queue_fn=portal_runtime.hydrate_device_queue,
        sync_playback_status_fn=portal_runtime.sync_playback_status,
        agent_error_factory=AgentError, agent_error_types=(AgentError,),
        quota_error_types=(PortalQuotaError,), rate_limit_error_types=(PortalRateLimitError,),
    )
    nlu.PORTAL, nlu.YTLITE_COORDINATOR = portal_runtime, portal_runtime.ytlite_coordinator
    if hasattr(agent, "set_ytlite_runtime"):
        agent.set_ytlite_runtime(
            policy_fn=portal_runtime.resolve_llm_ytlite_policy,
            playlist_provider_fn=portal_runtime.playlists.get_tracks_for_voice,
            play_mode_fn=portal_runtime.set_device_play_mode,
            search_telemetry_fn=portal_runtime.ytlite_coordinator.record_search,
            denial_telemetry_fn=portal_runtime.ytlite_coordinator.record_denial,
            record_history_fn=portal_runtime.playlists.record_history,
            log_fn=log.write,
            playback_actor=portal_runtime.playback_actor,
        )
    if hasattr(agent, "set_voice_bridge"):
        agent.set_voice_bridge(portal_runtime.voice_broker)
    h2tts.PORTAL, h2tts.POLICY_RESOLVER = portal_runtime, portal_runtime.resolve_tts_overrides
    stubs.configure_stubs(alarms_provider=portal_runtime.box_controls.list_alarms_for_device, mqtt_register_provider=portal_runtime.mqtt_store.provision_device)

    mqtt_broker = None
    if cfg.mqtt_broker.enabled:
        m_cert = cfg.mqtt_broker.tls_cert_file or cfg.tls.cert_file
        m_key = cfg.mqtt_broker.tls_key_file or cfg.tls.key_file
        if m_key:
            check_secret_file(m_key, required=True)
        mqtt_broker = MqttDownlinkBroker(
            bind=cfg.mqtt_broker.bind, port=cfg.mqtt_broker.port, cert_file=m_cert, key_file=m_key,
            auth_fn=lambda cid, user, pwd: portal_runtime.mqtt_store.verify_connect_auth(client_id=cid, username=user, password=pwd),
            session_state_fn=lambda d, online, conn: _on_mqtt_session_state(portal_runtime, d, online, conn),
            on_subscribe_fn=lambda d, topics: portal_runtime.mqtt_store.mark_subscribed(d, topics),
            on_device_connect_fn=lambda d: portal_runtime.playback_actor.handle_mqtt_connect_reset(d),
            on_device_ready_fn=lambda d: _on_mqtt_device_ready(portal_runtime, d),
            product_key=cfg.mqtt_broker.product_key, keepalive_s=cfg.mqtt_broker.keepalive_s,
            allow_insecure_dev=cfg.portal.allow_insecure_http_dev, log_fn=log.write,
        )
        mqtt_broker.start()
        portal_runtime.set_mqtt_broker(mqtt_broker)
        tracker.set_mqtt_broker(mqtt_broker)
    return portal_runtime, mqtt_broker, serve_portal(cfg.portal.bind, cfg.portal.port, portal_runtime, certfile=cfg.portal.tls_cert_file, keyfile=cfg.portal.tls_key_file, log_fn=log.write)


def start_server(cfg: BaoConfig):
    """Compose and start A1..A6 runtime components and return handle dictionary."""
    global MEDIA_DIR, YTLITE_CLIENT, MEDIA_QUEUE, YTLITE_COORDINATOR, PORTAL_RUNTIME, SHARED_MEDIA_STORE, MEDIA_INGEST, CACHE_ON_PLAY
    MEDIA_DIR, PORTAL_RUNTIME, YTLITE_COORDINATOR = cfg.media.dir, None, None
    SHARED_MEDIA_STORE = SharedMediaStore(getattr(cfg.media, "shared_dir", "")) if getattr(cfg.media, "shared_dir", "") else None
    MEDIA_INGEST = None
    CACHE_ON_PLAY = bool(getattr(cfg.media, "cache_on_play", False))
    with open(DEFAULT_PORTS_PATH, encoding="utf-8") as f:
        role_ports = {r: cfg.listen.base_port + v["offset"] for r, v in json.load(f)["roles"].items()}

    log_file = cfg.log.file or (os.path.join(cfg.log.dir, "baoserver.jsonl") if cfg.log.dir else "")
    if cfg.log.dir and not cfg.log.file:
        os.makedirs(cfg.log.dir, exist_ok=True)
    error_file = os.path.join(os.path.dirname(os.path.abspath(log_file)), "error.jsonl") if log_file else None
    host_prefix = f"http://{cfg.media.host}:{role_ports['media']}" if cfg.listen.mode == "roles" else f"http://{cfg.media.host}"
    media_base = f"{host_prefix}/ainirobot"
    ytlite_public_base = (cfg.ytlite.public_base_url or "").strip().rstrip("/") or host_prefix

    ytlite_client = MediaRouterClient.from_config(cfg.ytlite) if (cfg.ytlite.enabled or cfg.portal.enabled) else None
    media_queue = MediaQueueManager(ttl_s=float(cfg.ytlite.queue_ttl_s), max_devices=cfg.ytlite.max_queue_devices, max_tokens=cfg.ytlite.max_queue_tokens) if ytlite_client else None
    YTLITE_CLIENT, MEDIA_QUEUE = ytlite_client, media_queue

    rt = RuleTableHook(path=cfg.agent.rules_file or DEFAULT_RULES_PATH, media_base=media_base, command_parser_fn=nlu.parse_device_command)
    agent = build_agent(cfg, rules_engine=rt, media_base=media_base, ytlite_client=ytlite_client, media_queue=media_queue)
    turn_store = TurnStore(ttl_s=cfg.agent.turn_ttl_s, max_entries=cfg.agent.turn_max_entries)
    conversation = ConversationManager(
        final_time_out_ms=cfg.device.final_time_out_ms, send_margin_ms=cfg.device.send_margin_ms,
        late_capture_timeout_s=cfg.device.late_capture_timeout_s, late_ttl_s=cfg.device.late_ttl_s,
        max_history_turns=cfg.device.max_history_turns, session_idle_s=float(cfg.agent.session_idle_s),
    )
    nlu.configure(
        agent=agent, turn_store=turn_store, conversation=conversation, mapper=DEFAULT_MAPPER,
        hook=nlu.AgentHookBridge(agent), deadline_ms=conversation.compute_deadline_ms(),
        device_id=cfg.device.default_id, locale=cfg.device.locale, media_queue=media_queue, ytlite_public_base_url=ytlite_public_base,
    )
    ports.configure_services(
        agent=agent, extract_device_id_fn=extract_device_id, is_pairing_utterance_fn=is_pairing_utterance,
        agent_error_factory=AgentError, agent_error_types=(AgentError,),
        quota_error_types=(PortalQuotaError,), rate_limit_error_types=(PortalRateLimitError,),
    )
    backend = LocalSpeechBackend(
        canned_fallback=cfg.stt.canned_fallback, tts_speed=cfg.tts.speed, rules_path=rt.path,
        tts_model_dir=cfg.tts.model_dir, asr_model_dir=cfg.stt.model_dir, tts_python=cfg.tts.python_bin, asr_python=cfg.stt.python_bin, enable_tts=False,
    )
    tts_provider = build_tts_provider(cfg)
    h2tts.configure(
        tts_provider, header_per_chunk=cfg.tts.header_per_chunk, chunk_max_chars=cfg.tts.chunk_max_chars,
        first_chunk_max_chars=cfg.tts.first_chunk_max_chars, single_chunk_max_chars=cfg.tts.single_chunk_max_chars,
        chunk_late_s=cfg.tts.chunk_late_s, session_ttl_s=cfg.tts.session_ttl_s,
        cold_start_leading_silence_ms=cfg.tts.cold_start_leading_silence_ms,
        cold_start_idle_s=cfg.tts.cold_start_idle_s,
    )
    tracker = HealthTracker(cfg, backend=backend, tts_provider=tts_provider)
    log = JsonlLog(log_file, error_path=error_file, on_record=tracker.record_log_event)
    http1.LOG = log
    if ytlite_client is not None and getattr(ytlite_client, "standalone", None) is not None:
        st_client = ytlite_client.standalone
        st_client._log_fn = log.write
        if getattr(st_client, "range_proxy", None) is not None:
            st_client.range_proxy._log_fn = log.write
        if getattr(st_client, "rss", None) is not None:
            st_client.rss._log_fn = log.write
    portal_runtime, mqtt_broker, portal_srv = _wire_portal_and_mqtt(cfg, log, tracker, tts_provider, ytlite_client, media_queue, agent)
    listeners, reported_ports = _start_listeners(cfg, role_ports, log, backend)
    tracker.set_listeners(listeners)
    health_srv = serve_health(cfg.health.bind, cfg.health.port, tracker) if cfg.health.enabled else None
    if health_srv:
        tracker.start_prober()

    log.write({
        "kind": "replica-start", "mode": cfg.listen.mode, "ports": reported_ports, "media_base": media_base,
        "h2asr": bool(cfg.tls.cert_file), "agent": agent.name,
        "health": f"http://{cfg.health.bind}:{cfg.health.port}" if health_srv else None,
        "portal": f"{'https' if cfg.portal.tls_cert_file else 'http'}://{cfg.portal.bind}:{cfg.portal.port}/portal/" if portal_srv else None,
    })
    return {
        "cfg": cfg, "log": log, "backend": backend, "tts_provider": tts_provider, "agent": agent,
        "turn_store": turn_store, "conversation": conversation, "tracker": tracker, "listeners": listeners,
        "health_srv": health_srv, "portal_runtime": portal_runtime, "portal_srv": portal_srv, "mqtt_broker": mqtt_broker,
    }


def main(argv=None):
    runtime = start_server(_load_effective_config(_build_arg_parser().parse_args(argv)))
    ev = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ev.set())
    signal.signal(signal.SIGINT, lambda *_: ev.set())
    try:
        ev.wait()
    finally:
        runtime["tracker"].stop_prober()
        if runtime.get("mqtt_broker"):
            runtime["mqtt_broker"].close()
        for srv_key in ("portal_srv", "health_srv"):
            if runtime.get(srv_key):
                runtime[srv_key].shutdown()
                runtime[srv_key].server_close()
        if runtime["portal_runtime"]:
            runtime["portal_runtime"].close()
        for ls in runtime["listeners"]:
            try:
                ls.shutdown() if hasattr(ls, "shutdown") else None
                ls.server_close() if hasattr(ls, "server_close") else ls.close()
            except Exception:
                pass
        runtime["tts_provider"].close(), runtime["backend"].close(), runtime["log"].close()


if __name__ == "__main__":
    main()
