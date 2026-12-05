"""Zero-AI deterministic command & alarm/timer/clock dispatcher executed BEFORE LLM quota (A5)."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from zoneinfo import ZoneInfo

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT, legacy_dict_to_turn_reply
from baoserver.core.rules import parse_device_command
from baoserver.core.turns import TurnReply
from baoserver.edge.ports import parse_utc_iso

_TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_TIME_STRIP_PUNCT_RX = re.compile(r"[\s,，.。!！?？、~～]+")
_ALARM_ACK_PHRASES = frozenset({
    "知道了", "我知道了", "收到", "好", "好的", "好了", "好啦",
    "停", "停止", "停止提醒", "閉嘴", "闭嘴", "我起來了", "我起来了",
})


def is_alarm_ack_utterance(text: str) -> bool:
    """Return True when cleaned ASR text matches a crisp Zero-AI alarm nag acknowledgement."""
    cleaned = _TIME_STRIP_PUNCT_RX.sub("", (text or "").strip())
    return bool(cleaned and cleaned in _ALARM_ACK_PHRASES)
_TIME_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:现在|現在|目前)?(?:台灣|臺灣)?(?:的)?(?:时间|時間|[几幾][点點][钟鐘]?(?:[了啦呢呀嗎吗])?|"
    r"现在[几幾][点點][钟鐘]?[了啦呢呀嗎吗]?|現在[几幾][点點][钟鐘]?[了啦呢呀嗎吗]?)$"
)
_DATE_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:今天|今日)(?:是)?(?:(?:[几幾]月)?[几幾][号號日][了啦呢呀嗎吗]?|哪一天|什么日子|什麼日子|日期(?:是多少)?)$"
)
_WEEKDAY_QUERY_RX = re.compile(
    r"^(?:请问|請問|帮我查一下|幫我查一下|告訴我|告诉我|查一下)?\s*"
    r"(?:今天|今日)(?:是)?(?:星期[几幾]|礼拜[几幾]|禮拜[几幾]|[周週][几幾])[了啦呢呀嗎吗]?$"
)
_DATE_AND_TIME_RX = re.compile(
    r"^(?:请问|請問)?(?:现在|現在)?(?:今天)?(?:几月几号|幾月幾號|幾號|几号|日期)(?:跟|和|與)?(?:时间|時間|[几幾][点點])$"
)


def _taipei_now() -> datetime:
    return datetime.now(_TAIPEI_TZ)


def _format_spoken_time(now: datetime, *, clock_24h: bool = False) -> str:
    local_dt = now.astimezone(_TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=_TAIPEI_TZ)
    h, m = local_dt.hour, local_dt.minute
    if clock_24h:
        tail = "點整。" if m == 0 else (f"點零{m}分。" if m < 10 else f"點{m}分。")
        return f"現在是台灣時間{h}{tail}"
    period = "凌晨" if h < 6 else ("上午" if h < 12 else ("中午" if h == 12 else ("下午" if h < 18 else "晚上")))
    h12 = h % 12 or 12
    tail = "點整。" if m == 0 else (f"點零{m}分。" if m < 10 else f"點{m}分。")
    return f"現在是台灣時間{period}{h12}{tail}"


def _format_spoken_date(now: datetime) -> str:
    local_dt = now.astimezone(_TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=_TAIPEI_TZ)
    return f"今天是{local_dt.year}年{local_dt.month}月{local_dt.day}日{_WEEKDAY_ZH[local_dt.weekday()]}。"


def _match_clock_fast_path(text: str, now: datetime, *, clock_24h: bool = False) -> TurnReply | None:
    cleaned = _TIME_STRIP_PUNCT_RX.sub("", (text or "").strip())
    if not cleaned:
        return None
    speak: str | None = None
    if _TIME_QUERY_RX.match(cleaned):
        speak = _format_spoken_time(now, clock_24h=clock_24h)
    elif _WEEKDAY_QUERY_RX.match(cleaned):
        local_dt = now.astimezone(_TAIPEI_TZ) if now.tzinfo is not None else now.replace(tzinfo=_TAIPEI_TZ)
        speak = f"今天是{_WEEKDAY_ZH[local_dt.weekday()]}，{local_dt.month}月{local_dt.day}日。"
    elif _DATE_QUERY_RX.match(cleaned):
        speak = _format_spoken_date(now)
    elif _DATE_AND_TIME_RX.match(cleaned):
        speak = _format_spoken_date(now) + _format_spoken_time(now, clock_24h=clock_24h)
    if speak is None:
        return None
    return TurnReply(speak_text=speak, commands=[], session="continue", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)


def _sync_voice_alarm_timer(carrier: dict[str, Any], *, portal: Any, user_id: str, devid: str) -> None:
    store = getattr(portal, "box_controls", None)
    if store is None or not user_id or not devid:
        return
    dom, intent = str(carrier.get("domain") or ""), str(carrier.get("intent") or "")
    meta = carrier.get("meta") if isinstance(carrier.get("meta"), dict) else {}
    try:
        if dom == "alarm" and intent == "set":
            hhmm = str(meta.get("time_hhmm") or "").strip()
            if hhmm:
                store.create_alarm(user_id=user_id, devid=devid, time_hhmm=hhmm, repeat_mask=str(meta.get("repeat_mask") or ""), label="語音鬧鐘", enabled=True)
        elif dom == "alarm" and intent == "list":
            alarms = [a for a in store.list_alarms(user_id=user_id, devid=devid) if a.get("enabled")]
            carrier["text"] = f"目前共有 {len(alarms)} 個鬧鐘，時間為 {'、'.join(a['time_hhmm'] for a in alarms[:5])}。" if alarms else "目前沒有設定任何鬧鐘。"
        elif dom == "alarm" and intent == "cancel":
            alarms = store.list_alarms(user_id=user_id, devid=devid)
            if alarms:
                store.delete_alarm(user_id=user_id, devid=devid, alarm_id=alarms[0]["alarm_id"])
                carrier["text"] = f"已取消 {alarms[0]['time_hhmm']} 的鬧鐘。"
            else:
                carrier["text"] = "目前沒有可取消的鬧鐘。"
        elif dom == "countdown" and intent == "set":
            dur = int(meta.get("duration_sec") or 0)
            if dur >= 1:
                store.create_timer(user_id=user_id, devid=devid, duration_sec=dur, label="語音計時")
        elif dom == "countdown" and intent == "cancel":
            timers = [t for t in store.list_timers(user_id=user_id, devid=devid) if t.get("status") == "armed"]
            for t in timers:
                store.cancel_timer(user_id=user_id, devid=devid, timer_id=t["timer_id"])
            carrier["text"] = "已取消倒數計時。" if timers else "目前沒有進行中的計時器。"
        elif dom == "countdown" and intent == "get_timer_time":
            timers = [t for t in store.list_timers(user_id=user_id, devid=devid) if t.get("status") == "armed"]
            if not timers:
                carrier["text"] = "目前沒有進行中的倒數計時器。"
            elif (fire_dt := parse_utc_iso(timers[0].get("fire_at"))) is not None:
                mins, secs = divmod(max(0, int((fire_dt - datetime.now(timezone.utc)).total_seconds())), 60)
                carrier["text"] = f"倒數計時還剩 {mins} 分 {secs} 秒。" if mins > 0 else f"倒數計時還剩 {secs} 秒。"
    except Exception:
        pass


def try_zero_ai_turn(
    clean_text: str, *, device_id: str, policy: Any = None, portal: Any = None, now_dt: datetime | None = None,
) -> TurnReply | None:
    """Resolve deterministic Zero-AI rules gated by per-box zero_ai_controls before LLM quota."""
    txt = (clean_text or "").strip()
    if not txt:
        return None
    raw_ctrl = getattr(policy, "zero_ai_controls", None)
    controls = raw_ctrl if isinstance(raw_ctrl, dict) else {
        "volume": True, "clock": True, "bluetooth": True, "playback": True, "sleep_timer": True, "alarms_timers": True,
    }
    if controls.get("clock", True):
        c24 = bool(getattr(policy, "clock_24h", True)) if policy is not None else True
        if (clock_reply := _match_clock_fast_path(txt, now_dt or _taipei_now(), clock_24h=c24)) is not None:
            return clock_reply
    carrier = parse_device_command(txt)
    if carrier is None or not controls.get(str(carrier.get("category") or "volume"), True):
        return None
    if str(carrier.get("category") or "volume") == "alarms_timers" and portal is not None and policy is not None:
        if owner_uid := str(getattr(policy, "owner_user_id", "") or "").strip():
            _sync_voice_alarm_timer(carrier, portal=portal, user_id=owner_uid, devid=device_id)
    return legacy_dict_to_turn_reply(carrier)
