"""PushProtocol payload builders & generalized action=13 speaker audio push (A23)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
import time
from typing import Any, Callable
import uuid

from baoserver.edge.h2tts import (
    YT_PREVIEW_SENTINEL_PREFIX,
    register_pending_tts_broadcast,
    register_pending_yt_preview,
)
from baoserver.edge.ports import alarm_uuid_to_int_id

_TAIPEI_TZ = timezone(timedelta(hours=8))
_SIMPLE_INV_ACTIONS: dict[str, tuple[str, dict[str, Any] | None]] = {
    "pause": ("0", None),
    "stop": ("0", None),
    "play": ("1", None),
    "next": ("4", {"domain": "general_command", "intent": "next_command"}),
    "prev": ("5", {"domain": "general_command", "intent": "previous_command"}),
    "previous": ("5", {"domain": "general_command", "intent": "previous_command"}),
    "mic_unmute": ("6", None),
    "mic_mute": ("7", None),
}


class MqttBrokerError(RuntimeError):
    """Typed MQTT broker/downlink error."""

    def __init__(self, code: str, message: str, *, http_status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, int(http_status)


def build_push_protocol_envelope(
    *, domain: str, intent: str, data: Any, ttl_s: int = 300, now_s: int | None = None, message_id: str = "",
) -> dict[str, Any]:
    """Build exact PushMsgHandler + PushProtocol wire JSON envelope."""
    base_now = int(now_s if now_s is not None else time.time())
    mid = (message_id or "").strip() or str(uuid.uuid4())
    return {
        "code": 200, "expiredDt": base_now + max(10, int(ttl_s)), "messageId": mid,
        "domain": domain, "english_domain": domain, "intent": intent, "data": data,
    }


def build_inverse_control_push(
    command: str, *, volume: int | None = None, delta: int = 1, text: str = "", now_s: int | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Map Portal remote control action into exact InverseBean / BizPush payload."""
    cmd = (command or "").strip().lower()
    ts, action_key = int(now_s if now_s is not None else time.time()), str(uuid.uuid4())

    def _inv(act: str, value: dict[str, Any] | None = None) -> tuple[str, str, dict[str, Any]]:
        bean: dict[str, Any] = {"action": act, "action_key": action_key, "ts_start": ts, "ts_expire": ts + 300}
        if value is not None:
            bean["value"] = value
        return "BizInverseControl", "pushAction", bean

    if cmd in _SIMPLE_INV_ACTIONS:
        act, val = _SIMPLE_INV_ACTIONS[cmd]
        return _inv(act, dict(val) if val is not None else None)
    if cmd == "vol_set":
        if volume is None or isinstance(volume, bool) or not (0 <= int(volume) <= 10):
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "volume must be an integer 0..10", http_status=400)
        return _inv("2", {"volume": str(int(volume))})
    if cmd in ("vol_up", "vol_down"):
        step = max(1, min(10, int(delta)))
        return _inv("14" if cmd == "vol_up" else "15", {"volumn_delta": str(step)})
    if cmd == "tts_broadcast":
        clean_t = (text or "").strip()
        if not clean_t or len(clean_t) > 200:
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "tts broadcast text must be 1..200 characters", http_status=400)
        return _inv("13", {"domain": "general_command", "intent": "speak", "text": clean_t})
    if cmd == "tts_push_activity":
        clean_t = (text or "").strip()
        if not clean_t or len(clean_t) > 200:
            raise MqttBrokerError("PORTAL_INVALID_INPUT", "tts broadcast text must be 1..200 characters", http_status=400)
        now_dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return "BizPush", "speaker", {
            "taskId": action_key, "pushType": 1, "title": "Portal 廣播", "ttsContent": clean_t,
            "operationType": "manual", "showPublishTimeBegin": "00:00", "showPublishTimeEnd": "23:59",
            "effectiveTime": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        }
    raise MqttBrokerError("PORTAL_INVALID_INPUT", f"unsupported MQTT control command {command!r}", http_status=400)


def _parse_repeat_week(repeat_mask: Any) -> list[int]:
    rep = str(repeat_mask or "").strip().lower()
    if rep == "daily":
        return [1, 2, 3, 4, 5, 6, 7]
    if rep == "weekdays":
        return [1, 2, 3, 4, 5]
    if rep == "weekends":
        return [6, 7]
    return sorted({int(x) for x in rep.split(",") if x.isdigit() and 1 <= int(x) <= 7}) if rep else []


def _parse_alarm_time_and_date(alarm: dict[str, Any], *, now_dt: datetime | None = None) -> tuple[int, int, list[int], datetime]:
    h_str, _, m_str = str(alarm.get("time_hhmm") or "07:00").strip().partition(":")
    week = _parse_repeat_week(alarm.get("repeat_mask"))
    if now_dt is None:
        dt = datetime.now(_TAIPEI_TZ)
    else:
        dt = (now_dt.replace(tzinfo=timezone.utc) if now_dt.tzinfo is None else now_dt).astimezone(_TAIPEI_TZ)
    return int(h_str), int(m_str), week, dt


def build_bigmaster_alarm_push(
    alarm: dict[str, Any], *, public_base_url: str = "http://192.168.50.12", now_dt: datetime | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Build BizSchedule/setBigMaster AlarmBigMasterSlots payload for YouTube/custom ringtone alarms."""
    aid_str = str(alarm.get("alarm_id") or "").strip()
    aid_int = alarm_uuid_to_int_id(aid_str)
    hour, minute, week, tpe_now = _parse_alarm_time_and_date(alarm, now_dt=now_dt)
    if not week:
        super_type, sub_type = 1, 0
        date_dt = tpe_now + timedelta(days=1) if (hour, minute) <= (tpe_now.hour, tpe_now.minute) else tpe_now
        loop_dates: list[dict[str, Any]] = []
    elif week == [1, 2, 3, 4, 5, 6, 7]:
        super_type, sub_type, date_dt, loop_dates = 3, 3, tpe_now, []
    else:
        super_type, sub_type, date_dt = 3, 4, tpe_now
        loop_dates = [{"loopWeek": ",".join(str(d) for d in week), "loopHour": hour, "loopMinute": minute, "loopSecond": 0}]
    pub = (public_base_url or "http://192.168.50.12").strip().rstrip("/")
    intent_time: dict[str, Any] = {
        "superType": super_type, "subType": sub_type,
        "dateYear": date_dt.year, "dateMonth": date_dt.month, "dateDay": date_dt.day,
        "dateHour": hour, "dateMinute": minute, "dateSecond": 0,
    }
    if loop_dates:
        intent_time["loopDates"] = loop_dates
    return "BizSchedule", "setBigMaster", {"alarmId": aid_int, "soundUrl": f"{pub}/ainirobot/alarm/{aid_str}.m4a", "intentTime": intent_time}


def build_alarm_push(op: str, alarm: dict[str, Any], *, now_dt: datetime | None = None) -> tuple[str, str, dict[str, Any]]:
    """Build exact PushAlertProcessor AlarmBean / cancelBigMaster payload (schedule/e.java:104-186)."""
    clean_op = (op or "").strip().lower()
    if clean_op not in ("set_alarm", "modify_alarm", "delete_alarm", "cancelbigmaster", "cancel_big_master"):
        raise ValueError(f"unsupported alarm push op {op!r}")
    aid_int = alarm_uuid_to_int_id(str(alarm.get("alarm_id") or ""))
    if clean_op == "delete_alarm":
        return "BizSchedule", "delete_alarm", {"alarm_id": str(aid_int)}
    if clean_op in ("cancelbigmaster", "cancel_big_master"):
        return "BizSchedule", "cancelBigMaster", {"alarmId": aid_int}
    hour, minute, week, dt = _parse_alarm_time_and_date(alarm, now_dt=now_dt)
    return "BizSchedule", clean_op, {
        "alarm_id": aid_int, "old_alarm_id": aid_int if clean_op == "modify_alarm" else -1,
        "alarm_type": 1, "type": 3 if week else 1, "sub_type": 0, "text": str(alarm.get("label") or ""),
        "time": {"hour": hour, "minute": minute, "second": 0}, "date": {"year": dt.year, "month": dt.month, "day": dt.day}, "week": week,
    }


def build_alarm_push_sequence(
    op: str, alarm: dict[str, Any], *, prev_ringtone_type: str | None = None,
    prev_alarm_mode: str | None = None,
    public_base_url: str = "http://192.168.50.12", now_dt: datetime | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return ordered BizSchedule packets handling setBigMaster duplicate-entry, delete, and nag mode guards."""
    clean_op = (op or "").strip().lower()
    new_mode = str(alarm.get("alarm_mode") or "announce").strip().lower() or "announce"
    prev_mode = str(prev_alarm_mode or new_mode or "announce").strip().lower() or "announce"
    new_rtype = str(alarm.get("ringtone_type") or "default").strip().lower()
    prev_rtype = str(prev_ringtone_type or new_rtype or "default").strip().lower()
    involves_bigmaster = (new_rtype in ("youtube", "tts")) or (prev_rtype in ("youtube", "tts"))
    cleanup_pair = [build_alarm_push("cancel_big_master", alarm, now_dt=now_dt), build_alarm_push("delete_alarm", alarm, now_dt=now_dt)]

    if new_mode == "nag":
        return cleanup_pair if prev_mode == "announce" else []
    if clean_op == "delete_alarm" or not bool(alarm.get("enabled", True)):
        if prev_mode == "nag":
            return []
        return cleanup_pair if involves_bigmaster else [build_alarm_push("delete_alarm", alarm, now_dt=now_dt)]
    active = build_bigmaster_alarm_push(alarm, public_base_url=public_base_url, now_dt=now_dt) if new_rtype in ("youtube", "tts") else build_alarm_push("set_alarm" if involves_bigmaster else clean_op, alarm, now_dt=now_dt)
    if involves_bigmaster:
        return [*cleanup_pair, active]
    return [active]


def build_dnd_push(dnd_config: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    """Build exact BizPush/doNotDisturbConfig DisturbConfigBean data payload."""
    s_h, _, s_m = str(dnd_config.get("start_hhmm") or "23:00").partition(":")
    e_h, _, e_m = str(dnd_config.get("end_hhmm") or "07:00").partition(":")
    return "BizPush", "doNotDisturbConfig", {
        "status": 1 if bool(dnd_config.get("enabled")) else 0,
        "config": {"from": {"hour": int(s_h), "minute": int(s_m)}, "to": {"hour": int(e_h), "minute": int(e_m)}},
    }


def push_audio_to_speaker(
    broker: Any, devid: str, audio_url: str, *, title: str = "", has_next: bool = False,
    open_mic: bool = False, ttl_s: float = 30.0, register_sentinel_fn: Callable[..., Any] | None = None,
    epoch_id: int | None = None,
) -> dict[str, Any]:
    """Push any direct audio URL to a live speaker via action=13 + /text-asr/v1 sentinel."""
    clean_url = (audio_url or "").strip()
    if not clean_url:
        raise MqttBrokerError("PORTAL_INVALID_INPUT", "audio_url must not be empty", http_status=400)
    if broker is None:
        raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "MQTT broker is not running", http_status=503)
    sentinel = f"{YT_PREVIEW_SENTINEL_PREFIX}{secrets.token_urlsafe(12)}"
    reg_fn = register_sentinel_fn or register_pending_yt_preview
    reg_kw: dict[str, Any] = {"title": str(title or "").strip(), "ttl_s": ttl_s, "has_next": bool(has_next)}
    if open_mic:
        reg_kw["open_mic"] = True
    if register_sentinel_fn is None:
        if devid:
            reg_kw["devid"] = devid
        if epoch_id is not None:
            reg_kw["epoch_id"] = int(epoch_id)
    reg_fn(sentinel, clean_url, **reg_kw)
    dom, intent, data = build_inverse_control_push("tts_broadcast", text=sentinel)
    push_res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
    return {"pushed": True, "sentinel": sentinel, "audio_url": clean_url, "has_next": bool(has_next), "open_mic": bool(open_mic), **push_res}


def push_tts_to_speaker(
    broker: Any, devid: str, text: str, *, open_mic: bool = False, ttl_s: float = 60.0,
    source_kind: str = "tts_broadcast",
) -> dict[str, Any]:
    """Push a direct TTS broadcast (`action=13` -> `/text-asr/v1` speak) with optional QuerySession open-mic."""
    if broker is None:
        raise MqttBrokerError("MQTT_DEVICE_OFFLINE", "MQTT broker is not running", http_status=503)
    clean_t = str(text or "").strip()
    if open_mic:
        clean_t = clean_t.replace("确认", "確認")
    dom, intent, data = build_inverse_control_push("tts_broadcast", text=clean_t)
    spoken = str((data.get("value") or {}).get("text") or clean_t)
    register_pending_tts_broadcast(spoken, ttl_s=ttl_s, open_mic=bool(open_mic), devid=devid, source_kind=source_kind)
    push_res = broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)
    return {"pushed": True, "text": spoken, "open_mic": bool(open_mic), **push_res}
