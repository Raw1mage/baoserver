"""Portal HTTP routes & downlink helpers for MQTT remote control, alarms, and DND push (T8)."""
from __future__ import annotations

import re
import secrets
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.edge import h2tts
from baoserver.edge.mqtt_broker import (
    MqttBrokerError,
    build_alarm_push,
    build_alarm_push_sequence,
    build_dnd_push,
    build_inverse_control_push,
    check_tls_san,
    push_audio_to_speaker,
)
from baoserver.portal.box_controls import clean_tts_alarm_text, parse_youtube_alarm_video_id
from baoserver.portal.db import PortalError, PortalValidationError, utc_now_iso
from baoserver.portal.sessions import SessionContext
from baoserver.providers.media.ytlite import YtliteError

_MQTT_STATUS_RX = re.compile(r"^/api/portal/devices/([^/]+)/mqtt/status$")
_MQTT_CONTROL_RX = re.compile(r"^/api/portal/devices/([^/]+)/mqtt/control$")
_MQTT_SPEAK_RX = re.compile(r"^/api/portal/devices/([^/]+)/mqtt/speak$")


def _localize_mqtt_push_error(exc_code: str, exc_msg: str) -> str:
    raw = str(exc_msg or "").lower()
    if "not subscribed" in raw or "push topic" in raw:
        return "音箱已連線但尚未完成遠端推播訂閱，變更已儲存，待就緒後將自動同步。"
    if exc_code == "MQTT_DEVICE_OFFLINE" or "offline" in raw or "unreachable" in raw or "no live" in raw:
        return "音箱目前尚未連上遠端推播服務，變更已儲存，將於上線後同步。"
    return "無法即時推播至音箱，變更已儲存，請稍後檢查連線狀態。"


def _is_broker_push_ready(broker: Any, devid: str) -> bool:
    if broker is None or not broker.is_device_online(devid):
        return False
    sub_fn = getattr(broker, "is_device_subscribed", None)
    return bool(sub_fn(devid)) if callable(sub_fn) else True


def get_device_mqtt_status(runtime: Any, *, user_id: str, devid: str) -> dict[str, Any]:
    """Return owner-scoped live MQTT online/subscription status, last_seen, and TLS SAN readiness."""
    runtime.db.assert_device_owner(devid, user_id)
    broker = getattr(runtime, "mqtt_broker", None)
    live_online = broker.is_device_online(devid) if broker is not None else False
    live_subscribed = _is_broker_push_ready(broker, devid)
    st = runtime.mqtt_store.get_status(
        devid,
        live_online=live_online,
        live_subscribed=live_subscribed,
    )
    cert_file = (
        getattr(runtime.cfg.mqtt_broker, "tls_cert_file", "") or getattr(runtime.cfg.tls, "cert_file", "")
    ).strip()
    san_info = check_tls_san(cert_file, st["endpoint_host"]) if cert_file else {"ok": False, "configured": False}
    ctrl_state = runtime.mqtt_store.get_control_state(devid)
    return {
        **st,
        "mic_muted": bool(ctrl_state.get("mic_muted", False)),
        "volume": ctrl_state.get("volume"),
        "bluetooth_connected": ctrl_state.get("bluetooth_connected"),
        "bluetooth_status": ctrl_state.get("bluetooth_status"),
        "broker_enabled": bool(getattr(runtime.cfg.mqtt_broker, "enabled", False) or broker is not None),
        "broker_listening": bool(broker.is_listening()) if broker is not None else False,
        "tls_san": san_info,
    }


def _require_live_broker(runtime: Any) -> Any:
    broker = getattr(runtime, "mqtt_broker", None)
    if broker is None:
        raise PortalError(
            "MQTT_DEVICE_OFFLINE",
            "MQTT downlink broker is not active; speaker unreachable",
            http_status=409,
        )
    return broker


def _resolve_alarm_public_base(runtime: Any) -> str:
    coord = getattr(runtime, "ytlite_coordinator", None)
    if coord is not None:
        try:
            eff = coord.effective_config()
            if getattr(eff, "public_base_url", ""):
                return str(eff.public_base_url).strip().rstrip("/")
        except Exception:
            pass
    cfg_yt = getattr(getattr(runtime, "cfg", None), "ytlite", None)
    pub = str(getattr(cfg_yt, "public_base_url", "") or "").strip().rstrip("/")
    return pub or "http://192.168.50.12"


def _sync_device_alarms(runtime: Any, broker: Any, *, user_id: str, devid: str) -> list[dict[str, Any]]:
    alarms = runtime.box_controls.list_alarms(user_id=user_id, devid=devid)
    pub_base = _resolve_alarm_public_base(runtime)
    results: list[dict[str, Any]] = []
    for al in alarms:
        op = "set_alarm" if al.get("enabled", True) else "delete_alarm"
        seq = build_alarm_push_sequence(op, al, public_base_url=pub_base)
        for dom, intent, data in seq:
            results.append(broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data))
        runtime.box_controls.mark_alarm_synced(user_id=user_id, devid=devid, alarm_id=al["alarm_id"])
    return results


def resync_device_alarms_on_ready(runtime: Any, devid: str) -> int:
    """Re-push enabled box alarms on speaker MQTT CONNECT/SUBSCRIBE (compensates ScheduleManager.o)."""
    broker = getattr(runtime, "mqtt_broker", None)
    if not _is_broker_push_ready(broker, devid):
        return 0
    alarms = runtime.box_controls.list_alarms_for_device(devid)
    if not alarms:
        return 0
    pub_base = _resolve_alarm_public_base(runtime)
    pushed = 0
    for al in alarms:
        seq = build_alarm_push_sequence("set_alarm", al, public_base_url=pub_base)
        for dom, intent, data in seq:
            broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
            pushed += 1
        uid = str(al.get("user_id") or "").strip()
        if uid:
            runtime.box_controls.mark_alarm_synced(user_id=uid, devid=devid, alarm_id=al["alarm_id"])
    return pushed


def send_device_mqtt_control(
    runtime: Any,
    *,
    user_id: str,
    devid: str,
    command: str,
    payload: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify strict device ownership, map control command, and push over live TLSv1.2 MQTT session."""
    runtime.db.assert_device_owner(devid, user_id)
    broker = _require_live_broker(runtime)
    body = payload or {}
    cmd = (command or "").strip().lower()
    if cmd == "alarm_sync":
        results = _sync_device_alarms(runtime, broker, user_id=user_id, devid=devid)
        return {"command": cmd, "count": len(results), "deliveries": results}

    actor = getattr(runtime, "playback_actor", None)
    if cmd == "play" and actor is not None:
        pre_snap = actor.get_snapshot(devid, hydrate=True)
        if str(pre_snap.get("media_state") or "") in ("error", "stopped", "idle") and pre_snap.get("tracks"):
            mq = getattr(runtime, "media_queue", None)
            idx = max(0, int(pre_snap.get("current_index") or 0))
            jres = actor.jump_to(devid, idx, source="mqtt_control_reissue")
            if jres.committed and jres.track is not None and mq is not None:
                tok = mq.issue_preview_token(jres.track.video_id, ttl_s=float(getattr(mq, "ttl_s", 3600.0)))
                audio_url = f"{_resolve_alarm_public_base(runtime)}/ainirobot/yt/{tok}.m4a"
                try:
                    push_res = push_audio_to_speaker(broker, devid, audio_url, title=jres.track.title, has_next=jres.has_next, epoch_id=jres.snapshot.get("epoch_id"))
                except MqttBrokerError as exc:
                    raise PortalError(exc.code, exc.message, http_status=exc.http_status) from exc
                ctrl_state = runtime.mqtt_store.get_control_state(devid)
                mqtt_summary = (
                    runtime._device_mqtt_summary(devid)
                    if callable(getattr(runtime, "_device_mqtt_summary", None))
                    else {
                        "online": True,
                        "subscribed": True,
                        "volume": ctrl_state.get("volume"),
                        "mic_muted": bool(ctrl_state.get("mic_muted", False)),
                        "bluetooth_connected": ctrl_state.get("bluetooth_connected"),
                        "bluetooth_status": ctrl_state.get("bluetooth_status"),
                    }
                )
                pb_snap = jres.snapshot
                boot_id = getattr(runtime, "server_boot_id", "")
                if boot_id:
                    pb_snap = {**pb_snap, "server_boot_id": boot_id}
                return {
                    "command": cmd,
                    **push_res,
                    "mic_muted": ctrl_state["mic_muted"],
                    "volume": ctrl_state["volume"],
                    "mqtt": mqtt_summary,
                    "state_seq": int(pb_snap.get("state_seq") or 0),
                    "server_boot_id": boot_id,
                    "playback": pb_snap,
                }

    if cmd == "dnd_sync":
        pol = runtime.settings.get_settings_for_user(user_id=user_id, devid=devid)
        dom, intent, data = build_dnd_push(pol.dnd_config)
    else:
        try:
            dom, intent, data = build_inverse_control_push(
                cmd,
                volume=body.get("volume"),
                delta=body.get("delta", 1) if body.get("delta") is not None else 1,
                text=str(body.get("text") or ""),
            )
        except MqttBrokerError as exc:
            raise PortalError(exc.code, exc.message, http_status=exc.http_status) from exc

    if cmd == "tts_broadcast":
        h2tts.register_pending_tts_broadcast(str((data.get("value") or {}).get("text") or ""), devid=devid)
    try:
        res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
    except MqttBrokerError as exc:
        raise PortalError(exc.code, exc.message, http_status=exc.http_status) from exc
    raw_vol = body.get("volume")
    parsed_vol = int(raw_vol) if raw_vol is not None and str(raw_vol).strip().lstrip("-").isdigit() else None
    raw_delta = body.get("delta", 1)
    parsed_delta = int(raw_delta) if raw_delta is not None and str(raw_delta).strip().isdigit() else 1
    ctrl_state = runtime.mqtt_store.record_control_state(devid, cmd, volume=parsed_vol, delta=parsed_delta)
    actor = getattr(runtime, "playback_actor", None)
    pb_snap: dict[str, Any] | None = None
    actor_handled = False
    if actor is not None:
        try:
            if cmd == "play":
                pb_res = actor.play(devid, source="mqtt_control")
                pb_snap = pb_res.snapshot
                actor_handled = bool(pb_res.committed)
            elif cmd == "pause":
                pb_snap = actor.pause(devid, source="mqtt_control")
                actor_handled = True
            elif cmd == "stop":
                pb_snap = actor.stop(devid, source="mqtt_control")
                actor_handled = True
            elif cmd == "next":
                pb_snap = actor.next_track(devid, source="mqtt_control").snapshot
                actor_handled = True
            elif cmd in ("prev", "previous"):
                pb_snap = actor.prev_track(devid, source="mqtt_control").snapshot
                actor_handled = True
            elif cmd == "tts_broadcast":
                pb_snap = actor.interrupt_start(devid, "tts_broadcast", source="mqtt_control")
                actor.mark_preload_window(devid)
                actor_handled = True
        except Exception:
            pass
    if not actor_handled and cmd in ("vol_set", "vol_up", "vol_down", "mic_mute", "mic_unmute", "play"):
        pub_fn = getattr(runtime, "publish_device_bus_snapshot", None)
        if callable(pub_fn):
            try:
                pb_snap = pub_fn(devid, source="mqtt_control")
            except Exception:
                pass
    if pb_snap is None and actor is not None:
        try:
            pb_snap = actor.get_snapshot(devid, hydrate=True)
        except Exception:
            pb_snap = None
    mqtt_summary = (
        runtime._device_mqtt_summary(devid)
        if callable(getattr(runtime, "_device_mqtt_summary", None))
        else {
            "online": True,
            "subscribed": True,
            "volume": ctrl_state.get("volume"),
            "mic_muted": bool(ctrl_state.get("mic_muted", False)),
            "bluetooth_connected": ctrl_state.get("bluetooth_connected"),
            "bluetooth_status": ctrl_state.get("bluetooth_status"),
        }
    )
    out: dict[str, Any] = {
        "command": cmd,
        **res,
        "mic_muted": ctrl_state["mic_muted"],
        "volume": ctrl_state["volume"],
        "mqtt": mqtt_summary,
        "server_boot_id": getattr(runtime, "server_boot_id", ""),
    }
    if pb_snap is not None:
        if out["server_boot_id"]:
            pb_snap = {**pb_snap, "server_boot_id": out["server_boot_id"]}
        out["state_seq"] = int(pb_snap.get("state_seq") or 0)
        out["playback"] = pb_snap
    return out


def try_push_alarm(
    runtime: Any,
    *,
    user_id: str,
    devid: str,
    op: str,
    alarm: dict[str, Any],
    prev_ringtone_type: str | None = None,
    prev_alarm_mode: str | None = None,
) -> dict[str, Any]:
    """Best-effort immediate MQTT push on box_alarms CRUD (never breaks SQLite save when offline)."""
    broker = getattr(runtime, "mqtt_broker", None)
    if not _is_broker_push_ready(broker, devid):
        unsub_hint = "not subscribed" if (broker is not None and broker.is_device_online(devid)) else "offline"
        return {
            "pushed": False,
            "reason": "MQTT_DEVICE_OFFLINE",
            "message": _localize_mqtt_push_error("MQTT_DEVICE_OFFLINE", unsub_hint),
        }
    try:
        pub_base = _resolve_alarm_public_base(runtime)
        seq = build_alarm_push_sequence(
            op,
            alarm,
            prev_ringtone_type=prev_ringtone_type,
            prev_alarm_mode=prev_alarm_mode,
            public_base_url=pub_base,
        )
        res: dict[str, Any] = {}
        for dom, intent, data in seq:
            res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
        if op != "delete_alarm" and alarm.get("alarm_id"):
            runtime.box_controls.mark_alarm_synced(user_id=user_id, devid=devid, alarm_id=alarm["alarm_id"])
            alarm["synced_at"] = utc_now_iso()
        return {"pushed": True, "packet_count": len(seq), **res}
    except MqttBrokerError as exc:
        return {"pushed": False, "reason": exc.code, "message": _localize_mqtt_push_error(exc.code, exc.message)}


def trigger_alarm_ringtone_preview(
    runtime: Any, *, user_id: str, devid: str, ringtone_source: str, ringtone_title: str = "", ringtone_type: str = "youtube",
) -> dict[str, Any]:
    """Probe/stage custom alarm audio (YouTube or synthesized TTS) and trigger non-destructive speaker preview."""
    runtime.db.assert_device_owner(devid, user_id)
    rtype = str(ringtone_type or "youtube").strip().lower() or "youtube"
    if rtype not in ("youtube", "tts"):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "ringtone_type must be 'youtube' or 'tts'")
    vid = "" if rtype == "tts" else parse_youtube_alarm_video_id(ringtone_source)
    tts_txt = clean_tts_alarm_text(ringtone_source) if rtype == "tts" else ""

    broker = getattr(runtime, "mqtt_broker", None)
    if not _is_broker_push_ready(broker, devid):
        unsub_hint = "not subscribed" if (broker is not None and broker.is_device_online(devid)) else "offline"
        raise PortalError("MQTT_DEVICE_OFFLINE", _localize_mqtt_push_error("MQTT_DEVICE_OFFLINE", unsub_hint), http_status=409)

    pub_base = _resolve_alarm_public_base(runtime)
    if rtype == "tts":
        tts_cache = getattr(runtime, "alarm_tts_cache", None)
        if tts_cache is None or not tts_cache.enabled:
            raise PortalError("TTS_SYNTHESIS_FAILED", "目前未啟用鬧鐘語音快取服務，無法預聽。", http_status=503)
        tok, _ = tts_cache.stage_preview(user_id=user_id, devid=devid, text=tts_txt)
        audio_url, label_out = f"{pub_base}/ainirobot/alarm_tts_preview/{tok}.m4a", str(ringtone_title or tts_txt[:36]).strip()
    else:
        yt_client, media_queue = getattr(runtime, "ytlite_client", None), getattr(runtime, "media_queue", None)
        if yt_client is None or not getattr(yt_client, "enabled", True) or not hasattr(yt_client, "open_audio_stream") or media_queue is None:
            raise PortalError("YTLITE_UNAVAILABLE", "目前未啟用 YouTube 音訊預聽服務，無法測試播放。", http_status=503)
        try:
            stream = yt_client.open_audio_stream(vid, method="GET", range_header="bytes=0-1023")
        except YtliteError as exc:
            st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
            raise PortalError("YT_PREVIEW_PROBE_FAILED", f"無法取得該 YouTube 音訊串流（{exc.message}）", http_status=st) from exc
        except Exception as exc:
            raise PortalError("YT_PREVIEW_PROBE_FAILED", f"無法取得該 YouTube 音訊串流（{exc}）", http_status=502) from exc
        try:
            st_code = int(getattr(stream, "status", 0) or 0)
            if st_code not in (200, 206):
                raise PortalError("YT_PREVIEW_PROBE_FAILED", f"無法取得該 YouTube 音訊串流（HTTP {st_code or 'unknown'}）", http_status=502)
        finally:
            if callable(close_fn := getattr(stream, "close", None)):
                try:
                    close_fn()
                except Exception:
                    pass
        token = media_queue.issue_preview_token(vid, ttl_s=300.0)
        audio_url, label_out = f"{pub_base}/ainirobot/yt/{token}.m4a", str(ringtone_title or vid).strip()

    actor = getattr(runtime, "playback_actor", None)
    epoch_id = actor.current_epoch_id(devid) if actor is not None else None
    sentinel = f"{h2tts.YT_PREVIEW_SENTINEL_PREFIX}{secrets.token_urlsafe(12)}"
    h2tts.register_pending_yt_preview(sentinel, audio_url, title=label_out, ttl_s=30.0, devid=devid, epoch_id=epoch_id)
    dom, intent, data = build_inverse_control_push("tts_broadcast", text=sentinel)
    try:
        push_res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
    except MqttBrokerError as exc:
        raise PortalError(exc.code, exc.message, http_status=exc.http_status) from exc
    return {"ringtone_type": rtype, "video_id": vid, "ringtone_title": label_out, "audio_url": audio_url, "mqtt_push": {"pushed": True, **push_res}}


def try_push_dnd(
    runtime: Any,
    *,
    devid: str,
    dnd_config: dict[str, Any],
) -> dict[str, Any]:
    """Best-effort immediate MQTT push on dnd_config update."""
    broker = getattr(runtime, "mqtt_broker", None)
    if not _is_broker_push_ready(broker, devid):
        unsub_hint = "not subscribed" if (broker is not None and broker.is_device_online(devid)) else "offline"
        return {
            "pushed": False,
            "reason": "MQTT_DEVICE_OFFLINE",
            "message": _localize_mqtt_push_error("MQTT_DEVICE_OFFLINE", unsub_hint),
        }
    try:
        dom, intent, data = build_dnd_push(dnd_config)
        res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
        return {"pushed": True, **res}
    except MqttBrokerError as exc:
        return {"pushed": False, "reason": exc.code, "message": _localize_mqtt_push_error(exc.code, exc.message)}


def handle_mqtt_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Handle /api/portal/devices/{devid}/mqtt/* routes strictly owner-scoped."""
    m_st = _MQTT_STATUS_RX.match(path)
    if m_st and method == "GET":
        devid = urllib.parse.unquote(m_st.group(1))
        st = get_device_mqtt_status(router.runtime, user_id=ctx.user_id, devid=devid)
        return json_resp_fn(200, {"ok": True, "devid": devid, "mqtt": st})

    m_spk = _MQTT_SPEAK_RX.match(path)
    if m_spk and method == "POST":
        devid = urllib.parse.unquote(m_spk.group(1))
        payload = parse_json_fn(body, headers, required=False)
        txt = str(payload.get("text") or "").strip() or "哈囉，我是小豹音箱，已經準備好為您服務！"
        delivery = send_device_mqtt_control(
            router.runtime,
            user_id=ctx.user_id,
            devid=devid,
            command="tts_broadcast",
            payload={"text": txt},
        )
        return json_resp_fn(200, {"ok": True, "devid": devid, "delivery": delivery})

    m_ctl = _MQTT_CONTROL_RX.match(path)
    if m_ctl and method == "POST":
        devid = urllib.parse.unquote(m_ctl.group(1))
        payload = parse_json_fn(body, headers, required=True)
        cmd = str(payload.get("command") or "").strip()
        if not cmd:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "command is required")
        delivery = send_device_mqtt_control(
            router.runtime,
            user_id=ctx.user_id,
            devid=devid,
            command=cmd,
            payload=payload,
        )
        return json_resp_fn(200, {"ok": True, "devid": devid, "delivery": delivery})

    return None
