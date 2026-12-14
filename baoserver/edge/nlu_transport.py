"""Speaker transport navigation, RAM-miss queue hydration, and status report ingestion (A22)."""
from __future__ import annotations

import json
import re
from typing import Any

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.media_models import MediaTrack
from baoserver.core.turns import TurnReply
from baoserver.edge.ports import SERVICES

_QUEUE_EDGE_STRIP_RX = re.compile(r"^[\s,，.。!！?？、~～]+|[\s,，.。!！?？、~～]+$")
_QUEUE_NEXT_RX = re.compile(
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:播放|听|聽|跳到|切到|换|換)?下一(?:首|曲|[个個])(?:歌|曲|[节節]目)?$|"
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:切歌|换一?首歌?|換一?首歌?)$"
)
_QUEUE_PREV_RX = re.compile(
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:播放|听|聽|回到|跳到|切到|换|換)?(?:上一(?:首|曲|[个個])(?:歌|曲|[节節]目)?|前一首(?:歌)?)$"
)

_TRANSPORT_INTENT_MAP: dict[str, str] = {
    "auto_next": "next",
    "next_command": "next",
    "key_next": "next",
    "previous_command": "previous",
    "key_previous": "previous",
}

_STATUS_REPORT_SUFFIXES = ("reportstatus", "updatestatus")
_STATUS_PLAY_MAP: dict[str, str] = {
    "playing": "playing", "play": "playing", "1": "playing", "started": "playing", "resume": "playing",
    "paused": "paused", "pause": "paused", "0": "paused",
    "stopped": "stopped", "stop": "stopped", "idle": "stopped", "ended": "stopped", "2": "stopped",
}


def extract_transport_event(intent_raw: str) -> tuple[str, str] | None:
    """Return (direction='next'|'previous', raw_intent_name) from speaker intent JSON, else None."""
    if not intent_raw:
        return None
    try:
        parsed = json.loads(intent_raw)
    except Exception:
        return None
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("intent") or "").strip()
        if raw_name in _TRANSPORT_INTENT_MAP:
            return _TRANSPORT_INTENT_MAP[raw_name], raw_name
    return None


def _extract_transport_intent(intent_raw: str) -> str | None:
    ev = extract_transport_event(intent_raw)
    return ev[0] if ev is not None else None


def _is_auto_next_intent(intent_raw: str) -> bool:
    ev = extract_transport_event(intent_raw)
    return ev is not None and ev[1] == "auto_next"


def _match_queue_nav(text: str) -> str | None:
    clean = _QUEUE_EDGE_STRIP_RX.sub("", (text or "").strip())
    if not clean:
        return None
    if _QUEUE_NEXT_RX.match(clean):
        return "next"
    if _QUEUE_PREV_RX.match(clean):
        return "previous"
    return None


def active_ytlite_coordinator(state: Any) -> Any:
    if state.YTLITE_COORDINATOR is not None:
        return state.YTLITE_COORDINATOR
    return getattr(state.PORTAL, "ytlite_coordinator", None) if state.PORTAL is not None else None


def ensure_hydrated_queue(media_queue: Any, device_id: str, portal: Any) -> None:
    """Populate RAM MediaQueueManager via PortalTurnPort / EdgeServices on cold miss."""
    if media_queue is None or media_queue.has_active_queue(device_id):
        return
    hook = getattr(portal, "hydrate_device_queue", None) or SERVICES.hydrate_queue_fn
    if not callable(hook):
        return
    try:
        res = hook(device_id)
    except TypeError:
        res = hook(device_id, media_queue)
    except Exception:
        return
    if not media_queue.has_active_queue(device_id) and isinstance(res, dict) and res.get("tracks"):
        tracks = [t if isinstance(t, MediaTrack) else MediaTrack.from_dict(dict(t)) for t in res["tracks"]]
        tracks = [t for t in tracks if t.video_id]
        if tracks:
            media_queue.set_queue(
                device_id, tracks,
                playlist_id=str(res.get("playlist_id") or ""),
                playlist_title=str(res.get("playlist_title") or ""),
                play_mode=res.get("play_mode"),
                current_index=int(res.get("current_index") or 0),
                play_state=str(res.get("play_state") or "playing"),
            )


def _nav_result_to_reply(state: Any, device_id: str, action: str, *, allow_empty_boundary: bool, for_auto_next: bool) -> TurnReply | None:
    actor = getattr(state.PORTAL, "playback_actor", None) if state.PORTAL is not None else None
    mq = actor.media_queue if actor is not None else state.MEDIA_QUEUE
    if mq is None:
        return None
    if actor is not None:
        actor.get_snapshot(device_id, hydrate=True)
    ensure_hydrated_queue(mq, device_id, state.PORTAL)
    if not mq.has_active_queue(device_id):
        return None
    coord = active_ytlite_coordinator(state)
    pub_base, announce_title = state.YTLITE_PUBLIC_BASE_URL, False
    if coord is not None:
        pol = coord.evaluate_device_policy(device_id, for_auto_next=for_auto_next)
        if not pol.is_permitted:
            coord.record_denial(pol.denial_reason or "disabled")
            spoken = "" if for_auto_next else (pol.refusal_text or "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。")
            return TurnReply(speak_text=spoken, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
        pub_base = pol.public_base_url or pub_base
        announce_title = bool(pol.announce_track_title)
    if actor is not None:
        src = "auto_next" if for_auto_next else "edge_transport"
        if action == "next":
            p_res = actor.next_track(device_id, auto_next=for_auto_next, source=src)
        elif action == "previous":
            p_res = actor.prev_track(device_id, source=src)
        else:
            return None
        res = (p_res.track, p_res.token, p_res.has_next) if (p_res.committed and p_res.track is not None and p_res.token) else None
    else:
        res = mq.next_track(device_id) if action == "next" else (mq.prev_track(device_id) if action == "previous" else None)
    if res is None:
        msg = "" if allow_empty_boundary else ("已經是最後一首了" if action == "next" else "已經是第一首了")
        return TurnReply(speak_text=msg, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    track, token, has_next = res
    if state.PORTAL is not None:
        pl_store = getattr(state.PORTAL, "playlists", None)
        resolve_ctx = getattr(state.PORTAL, "resolve_device_owner_media_context", None)
        if pl_store is not None and callable(getattr(pl_store, "record_history", None)) and callable(resolve_ctx):
            try:
                owner_uid = str((resolve_ctx(device_id) or {}).get("owner_user_id") or "").strip()
                if owner_uid:
                    pl_store.record_history(
                        owner_uid, video_id=track.video_id, title=track.title, devid=device_id,
                        channel_title=track.author, duration_sec=track.length_seconds, source="speaker",
                    )
            except Exception:
                pass
    spoken = f"為您播放{track.title}" if announce_title else ""
    return TurnReply(
        speak_text=spoken, commands=[], session="end_session",
        audio_url=f"{pub_base}/ainirobot/yt/{token}.m4a", domain="music", intent="play_audio", has_next=has_next,
    )


def queue_nav_reply(state: Any, device_id: str, action: str) -> TurnReply | None:
    return _nav_result_to_reply(state, device_id, action, allow_empty_boundary=False, for_auto_next=False)


def handle_empty_text_transport(
    state: Any, *, sid: str, device_id: str, intent_raw: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Handle auto_next, next_command, previous_command, key_next, key_previous when text==''."""
    ev = extract_transport_event(intent_raw)
    if ev is None or state.MEDIA_QUEUE is None:
        return None
    action, raw_name = ev
    is_auto = raw_name == "auto_next"
    reply = _nav_result_to_reply(state, device_id, action, allow_empty_boundary=True, for_auto_next=is_auto)
    if reply is None:
        reply = TurnReply(speak_text="", commands=[], session="end_session")
    mapped = state.MAPPER.map_with_meta(reply, sid=sid, transcript="")
    meta = {
        "reply_kind": mapped.reply_kind,
        "command_intent": mapped.command_intent,
        "dropped_commands": list(mapped.dropped_commands),
        "turn_id": None,
        "turn_status": "auto_next" if is_auto else "media_queue",
        "transport_intent": raw_name,
        "agent_adapter": "media_queue",
    }
    return mapped.intent_protocol, meta


def _clean_opt_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def extract_playback_status_report(business_intent: str, intent_raw: str) -> dict[str, Any] | None:
    """Parse BizInverseControl/reportStatus or BizSpeaker/updateStatus telemetry payload."""
    low = (business_intent or "").strip().lower()
    if not any(sfx in low for sfx in _STATUS_REPORT_SUFFIXES):
        return None
    is_update_status = "updatestatus" in low
    parsed: Any = None
    if intent_raw:
        try:
            parsed = json.loads(intent_raw) if isinstance(intent_raw, str) else intent_raw
        except Exception:
            parsed = None
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    raw_state, action_val, extra = "", None, {}
    for item in items:
        if not isinstance(item, dict):
            continue
        slots = item.get("slots")
        if isinstance(slots, list) and slots and isinstance(slots[0], dict):
            data = slots[0]
        elif isinstance(slots, dict):
            data = slots
        elif isinstance(item.get("data"), dict):
            data = item["data"]
        else:
            data = item
        if data.get("action") is not None:
            action_val = str(data.get("action")).strip()
        for key in ("play_state", "playState", "status", "state", "player_status"):
            if data.get(key) is not None:
                raw_state = str(data.get(key)).strip().lower()
                break
        extra = dict(data)
        if action_val is not None or raw_state or extra:
            break
    if action_val == "1":
        eff_play_state: str | None = "playing"
    elif action_val == "0":
        eff_play_state = "stopped" if is_update_status else "paused"
    else:
        eff_play_state = _STATUS_PLAY_MAP.get(raw_state, raw_state or None)
    return {
        "event": business_intent,
        "play_state": eff_play_state,
        "action": action_val,
        "action_key": extra.get("action_key") if extra.get("action_key") is not None else extra.get("actionKey"),
        "volume": _clean_opt_int(extra.get("volume")),
        "mic_status": extra.get("mic_status"),
        "bluetooth_status": extra.get("bluetooth_status"),
        "action_vod": extra.get("action_vod"),
        "is_update_status": is_update_status,
        "payload": extra,
    }


def _sync_mqtt_telemetry(portal: Any, device_id: str, report: dict[str, Any]) -> tuple[bool, bool | None]:
    mqtt_store = getattr(portal, "mqtt_store", None) or SERVICES.mqtt_store
    rec_fn = getattr(mqtt_store, "record_control_state", None)
    if not callable(rec_fn):
        return False, None
    get_fn = getattr(mqtt_store, "get_control_state", None)
    prev = dict(get_fn(device_id)) if callable(get_fn) else {}
    bt_conn: bool | None = prev.get("bluetooth_connected")
    changed = False
    if report.get("volume") is not None:
        try:
            st = rec_fn(device_id, "vol_set", volume=int(report["volume"]))
            changed = changed or (st.get("volume") != prev.get("volume"))
        except Exception:
            pass
    if report.get("mic_status") is not None:
        ms = str(report["mic_status"]).strip().lower()
        cmd = "mic_mute" if ms in ("1", "true", "mute", "muted", "7", "on") else ("mic_unmute" if ms in ("0", "false", "unmute", "unmuted", "6", "off") else "")
        if cmd:
            try:
                st = rec_fn(device_id, cmd)
                changed = changed or (bool(st.get("mic_muted")) != bool(prev.get("mic_muted")))
            except Exception:
                pass
    if report.get("bluetooth_status") is not None:
        try:
            st = rec_fn(device_id, "bluetooth_status", bluetooth_status=report["bluetooth_status"])
            bt_conn = st.get("bluetooth_connected")
            bt_changed = bt_conn != prev.get("bluetooth_connected")
            changed = changed or bt_changed or (st.get("bluetooth_status") != prev.get("bluetooth_status"))
            if bt_changed:
                log_fn = getattr(portal, "_log_fn", None) or getattr(mqtt_store, "_log_fn", None)
                if callable(log_fn):
                    log_fn({
                        "kind": "speaker.bluetooth.state",
                        "devid": device_id,
                        "bluetooth_connected": bt_conn,
                        "prev_bluetooth_connected": prev.get("bluetooth_connected"),
                        "source": str(report.get("event") or "status"),
                    })
        except TypeError:
            pass
        except Exception:
            pass
    return changed, bt_conn


def ingest_business_status_notification(portal: Any, device_id: str, business_intent: str, intent_raw: str) -> None:
    """Route speaker telemetry report to `DevicePlaybackActor` and sync `mqtt_store` controls."""
    report = extract_playback_status_report(business_intent, intent_raw)
    if report is None:
        return
    mqtt_changed, bt_conn = _sync_mqtt_telemetry(portal, device_id, report)
    if bt_conn is not None and "bluetooth_connected" not in report:
        report["bluetooth_connected"] = bt_conn
    actor = getattr(portal, "playback_actor", None)
    if actor is not None:
        try:
            prev_seq = actor.get_snapshot(device_id, hydrate=True).get("state_seq")
            is_upd = bool(report.get("is_update_status"))
            after = actor.reconcile_box_status(
                device_id,
                report,
                is_update_status=is_upd,
                debounce=(report.get("action") is not None and not is_upd),
            )
            if mqtt_changed and after.get("state_seq") == prev_seq:
                pub_fn = getattr(portal, "publish_device_bus_snapshot", None)
                if callable(pub_fn):
                    pub_fn(device_id, source="box_telemetry")
            return
        except Exception:
            pass
    sync_fn = getattr(portal, "sync_playback_status", None) or SERVICES.sync_playback_status_fn
    if callable(sync_fn):
        try:
            sync_fn(device_id, report)
        except Exception:
            pass
