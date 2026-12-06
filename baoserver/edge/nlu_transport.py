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
    mq = state.MEDIA_QUEUE
    if mq is None:
        return None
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


def extract_playback_status_report(business_intent: str, intent_raw: str) -> dict[str, Any] | None:
    """Parse BizInverseControl/reportStatus or BizSpeaker/updateStatus telemetry payload."""
    low = (business_intent or "").strip().lower()
    if not any(sfx in low for sfx in _STATUS_REPORT_SUFFIXES):
        return None
    parsed: Any = None
    if intent_raw:
        try:
            parsed = json.loads(intent_raw)
        except Exception:
            parsed = None
    items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    raw_state = ""
    extra: dict[str, Any] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        for key in ("play_state", "playState", "status", "state", "player_status"):
            if data.get(key) is not None:
                raw_state = str(data.get(key)).strip().lower()
                break
        extra = dict(data)
        if raw_state:
            break
    return {
        "event": business_intent,
        "play_state": _STATUS_PLAY_MAP.get(raw_state, raw_state or None),
        "payload": extra,
    }


def ingest_business_status_notification(portal: Any, device_id: str, business_intent: str, intent_raw: str) -> None:
    """Notify PortalTurnPort / EdgeServices SSE listener on speaker playback status report."""
    report = extract_playback_status_report(business_intent, intent_raw)
    if report is None:
        return
    sync_fn = getattr(portal, "sync_playback_status", None) or SERVICES.sync_playback_status_fn
    if callable(sync_fn):
        try:
            sync_fn(device_id, report)
        except Exception:
            pass
