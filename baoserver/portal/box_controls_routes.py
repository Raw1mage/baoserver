"""HTTP routes for per-box alarms & timers CRUD (/api/portal/devices/{devid}/alarms|timers)."""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.box_controls import clean_tts_alarm_text
from baoserver.portal.db import PortalError, PortalValidationError
from baoserver.portal.mqtt_routes import trigger_alarm_ringtone_preview, try_push_alarm
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_shell import PortalHttpResponse, _get_header
from baoserver.providers.media.file_range import RangeUnsatisfiableError, parse_byte_range

_ALARMS_RX = re.compile(r"^/api/portal/devices/([^/]+)/alarms$")
_ALARM_PREVIEW_RX = re.compile(r"^/api/portal/devices/([^/]+)/alarms/preview-ringtone$")
_ALARM_BROWSER_TTS_RX = re.compile(r"^/api/portal/devices/([^/]+)/alarms/browser-tts-preview$")
_ALARM_ACK_RX = re.compile(r"^/api/portal/devices/([^/]+)/alarms/([^/]+)/ack$")
_ALARM_ITEM_RX = re.compile(r"^/api/portal/devices/([^/]+)/alarms/([^/]+)$")
_TIMERS_RX = re.compile(r"^/api/portal/devices/([^/]+)/timers$")
_TIMER_ITEM_RX = re.compile(r"^/api/portal/devices/([^/]+)/timers/([^/]+)$")


def _bytes_preview_resp(
    raw_bytes: bytes, content_type: str, headers: Mapping[str, str], *, method: str
) -> PortalHttpResponse:
    """Serve in-memory TTS preview audio with full RFC 9110 Range support."""
    total = len(raw_bytes)
    rng = _get_header(headers, "Range")
    hdrs: dict[str, str] = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    try:
        parsed = parse_byte_range(rng, total)
    except RangeUnsatisfiableError as exc:
        raise PortalError("RANGE_NOT_SATISFIABLE", str(exc), http_status=416) from exc
    if parsed is None:
        return PortalHttpResponse(
            status=200,
            body=(b"" if method == "HEAD" else raw_bytes),
            content_type=content_type,
            headers=hdrs,
        )
    start, end = parsed
    hdrs["Content-Range"] = f"bytes {start}-{end}/{total}"
    return PortalHttpResponse(
        status=206,
        body=(b"" if method == "HEAD" else raw_bytes[start : end + 1]),
        content_type=content_type,
        headers=hdrs,
    )


def handle_box_controls_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: Mapping[str, list[str]] | bytes = b"",
    body: bytes | Mapping[str, str] = b"",
    headers: Mapping[str, str] | None = None,
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Handle /api/portal/devices/{devid}/(alarms|timers)* endpoints cleanly."""
    if isinstance(qparams, (bytes, bytearray)):
        eff_q: Mapping[str, list[str]] = {}
        eff_body = bytes(qparams)
        eff_headers: Mapping[str, str] = body if isinstance(body, Mapping) else {}
    else:
        eff_q = qparams or {}
        eff_body = body if isinstance(body, (bytes, bytearray)) else b""
        eff_headers = headers or {}
    body = eff_body
    headers = eff_headers
    store = router.runtime.box_controls

    m_al = _ALARMS_RX.match(path)
    if m_al:
        devid = urllib.parse.unquote(m_al.group(1))
        if method == "GET":
            items = store.list_alarms(user_id=ctx.user_id, devid=devid)
            sched = getattr(router.runtime, "alarm_scheduler", None)
            active_nags = sched.list_active_nags(devid=devid, user_id=ctx.user_id) if sched is not None else []
            return json_resp_fn(200, {"ok": True, "devid": devid, "alarms": items, "active_nags": active_nags})
        if method == "POST":
            payload = parse_json_fn(body, headers, required=True)
            item = store.create_alarm(
                user_id=ctx.user_id,
                devid=devid,
                time_hhmm=str(payload.get("time_hhmm") or ""),
                repeat_mask=str(payload.get("repeat_mask") or ""),
                label=str(payload.get("label") or ""),
                enabled=payload.get("enabled", True),
                ringtone_type=str(payload.get("ringtone_type") or "default"),
                ringtone_source=str(payload.get("ringtone_source") or ""),
                ringtone_title=str(payload.get("ringtone_title") or ""),
                alarm_mode=str(payload.get("alarm_mode") or "announce"),
                nag_interval_s=payload.get("nag_interval_s"),
                nag_max_attempts=payload.get("nag_max_attempts"),
                override_dnd=payload.get("override_dnd", False) if "override_dnd" in payload else False,
            )
            push_res = (
                try_push_alarm(router.runtime, user_id=ctx.user_id, devid=devid, op="set_alarm", alarm=item)
                if item.get("enabled", True)
                else {"pushed": False, "reason": "disabled"}
            )
            return json_resp_fn(201, {"ok": True, "devid": devid, "alarm": item, "mqtt_push": push_res})

    m_al_brw_tts = _ALARM_BROWSER_TTS_RX.match(path)
    if m_al_brw_tts and method in ("GET", "HEAD"):
        devid = urllib.parse.unquote(m_al_brw_tts.group(1))
        router.runtime.db.assert_device_owner(devid, ctx.user_id)
        if hasattr(router, "tts_preview_limiter") and router.tts_preview_limiter is not None:
            router.tts_preview_limiter.consume(f"tts-preview:{ctx.user_id}")
        alarm_id = str((eff_q.get("alarm_id") or [""])[0] or "").strip()
        raw_text = str((eff_q.get("text") or [""])[0] or "").strip()
        alarm_row = store.get_alarm(user_id=ctx.user_id, devid=devid, alarm_id=alarm_id) if alarm_id else None
        if not raw_text and alarm_row is not None and alarm_row.get("ringtone_type") == "tts":
            raw_text = str(alarm_row.get("ringtone_source") or "").strip()
        clean_txt = clean_tts_alarm_text(raw_text)
        tts_cache = getattr(router.runtime, "alarm_tts_cache", None)
        if (
            alarm_row is not None
            and alarm_row.get("ringtone_type") == "tts"
            and str(alarm_row.get("ringtone_source") or "").strip() == clean_txt
            and tts_cache is not None
            and tts_cache.is_cached(alarm_row)
        ):
            cache_path = tts_cache.cache_path(alarm_row)
            if cache_path and os.path.isfile(cache_path):
                with open(cache_path, "rb") as fh:
                    return _bytes_preview_resp(fh.read(), "audio/mp4", headers, method=method)
        audio_bytes, ctype, _meta = router.runtime.synthesize_tts_preview(
            user_id=ctx.user_id,
            host_quota_entitled=False,
            devid=devid,
            text=clean_txt,
            max_text_len=200,
        )
        return _bytes_preview_resp(audio_bytes, ctype, headers, method=method)

    m_al_prev = _ALARM_PREVIEW_RX.match(path)
    if m_al_prev and method == "POST":
        devid = urllib.parse.unquote(m_al_prev.group(1))
        payload = parse_json_fn(body, headers, required=True)
        raw_src = payload.get("ringtone_source")
        if raw_src is None or str(raw_src).strip() == "":
            raw_src = payload.get("input", "")
        preview_res = trigger_alarm_ringtone_preview(
            router.runtime,
            user_id=ctx.user_id,
            devid=devid,
            ringtone_source=str(raw_src or ""),
            ringtone_title=str(payload.get("ringtone_title") or ""),
            ringtone_type=str(payload.get("ringtone_type") or "youtube"),
        )
        return json_resp_fn(200, {"ok": True, "devid": devid, **preview_res})

    m_al_ack = _ALARM_ACK_RX.match(path)
    if m_al_ack and method == "POST":
        devid = urllib.parse.unquote(m_al_ack.group(1))
        alarm_id = urllib.parse.unquote(m_al_ack.group(2))
        store.get_alarm(user_id=ctx.user_id, devid=devid, alarm_id=alarm_id)
        sched = getattr(router.runtime, "alarm_scheduler", None)
        ack_res = (
            sched.ack_alarm(alarm_id=alarm_id, devid=devid, user_id=ctx.user_id, reason="portal_manual")
            if sched is not None
            else {"alarm_id": alarm_id, "devid": devid, "acked": False, "status": "idle", "ack_reason": "portal_manual", "acked_at": None}
        )
        return json_resp_fn(200, {"ok": True, **ack_res})

    m_al_it = _ALARM_ITEM_RX.match(path)
    if m_al_it:
        devid = urllib.parse.unquote(m_al_it.group(1))
        alarm_id = urllib.parse.unquote(m_al_it.group(2))
        if method in ("PATCH", "PUT"):
            payload = parse_json_fn(body, headers, required=True)
            prev_alarm = store.get_alarm(user_id=ctx.user_id, devid=devid, alarm_id=alarm_id)
            item = store.update_alarm(
                user_id=ctx.user_id,
                devid=devid,
                alarm_id=alarm_id,
                time_hhmm=payload.get("time_hhmm"),
                repeat_mask=payload.get("repeat_mask"),
                label=payload.get("label"),
                enabled=payload.get("enabled"),
                ringtone_type=str(payload["ringtone_type"]) if "ringtone_type" in payload and payload["ringtone_type"] is not None else None,
                ringtone_source=str(payload["ringtone_source"]) if "ringtone_source" in payload and payload["ringtone_source"] is not None else None,
                ringtone_title=str(payload["ringtone_title"]) if "ringtone_title" in payload and payload["ringtone_title"] is not None else None,
                alarm_mode=str(payload["alarm_mode"]) if "alarm_mode" in payload and payload["alarm_mode"] is not None else None,
                nag_interval_s=payload.get("nag_interval_s") if "nag_interval_s" in payload else None,
                nag_max_attempts=payload.get("nag_max_attempts") if "nag_max_attempts" in payload else None,
                override_dnd=payload.get("override_dnd") if "override_dnd" in payload else None,
            )
            op = "modify_alarm" if item.get("enabled", True) else "delete_alarm"
            push_res = try_push_alarm(
                router.runtime,
                user_id=ctx.user_id,
                devid=devid,
                op=op,
                alarm=item,
                prev_ringtone_type=str(prev_alarm.get("ringtone_type") or "default"),
                prev_alarm_mode=str(prev_alarm.get("alarm_mode") or "announce"),
            )
            return json_resp_fn(200, {"ok": True, "devid": devid, "alarm": item, "mqtt_push": push_res})
        if method == "DELETE":
            prev_alarm = store.get_alarm(user_id=ctx.user_id, devid=devid, alarm_id=alarm_id)
            store.delete_alarm(user_id=ctx.user_id, devid=devid, alarm_id=alarm_id)
            push_res = try_push_alarm(
                router.runtime,
                user_id=ctx.user_id,
                devid=devid,
                op="delete_alarm",
                alarm=prev_alarm,
                prev_ringtone_type=str(prev_alarm.get("ringtone_type") or "default"),
                prev_alarm_mode=str(prev_alarm.get("alarm_mode") or "announce"),
            )
            return json_resp_fn(200, {"ok": True, "devid": devid, "deleted": True, "alarm_id": alarm_id, "mqtt_push": push_res})

    m_tm = _TIMERS_RX.match(path)
    if m_tm:
        devid = urllib.parse.unquote(m_tm.group(1))
        if method == "GET":
            items = store.list_timers(user_id=ctx.user_id, devid=devid)
            return json_resp_fn(200, {"ok": True, "devid": devid, "timers": items})
        if method == "POST":
            payload = parse_json_fn(body, headers, required=True)
            item = store.create_timer(
                user_id=ctx.user_id,
                devid=devid,
                duration_sec=payload.get("duration_sec"),
                label=str(payload.get("label") or ""),
            )
            return json_resp_fn(201, {"ok": True, "devid": devid, "timer": item})

    m_tm_it = _TIMER_ITEM_RX.match(path)
    if m_tm_it:
        devid = urllib.parse.unquote(m_tm_it.group(1))
        timer_id = urllib.parse.unquote(m_tm_it.group(2))
        if method == "DELETE":
            item = store.cancel_timer(user_id=ctx.user_id, devid=devid, timer_id=timer_id)
            return json_resp_fn(200, {"ok": True, "devid": devid, "timer": item})

    return None
