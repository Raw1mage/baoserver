"""Extended deterministic Zero-AI rules: bluetooth, play modes, sleep timer, alarms, timers, reminders."""
from __future__ import annotations

import re
from typing import Any

_CN_DIGIT_MAP = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

_BT_SWITCH_RX = re.compile(r"^(?:切换|切換)[到至]?[蓝藍][牙芽](?:设备|設備|模式|连接|連接)?$")
_BT_PLAY_RX = re.compile(r"^(?:播放|放)[蓝藍][牙芽](?:音乐|音樂|音频|音訊)?$")

_MODE_PREFIX = (
    r"^(?:請|请|幫我|帮我|麻煩|麻烦)?\s*(?:把播放模式|播放模式)?\s*"
    r"(?:切換(?:成|為|到)?|切换(?:成|为|到)?|改(?:成|為)?|設(?:成|為)?|设(?:成|为)?|開啟|开启|用)?"
)
_MODE_SUFFIX = r"\s*(?:模式)?$"
_PLAY_MODE_SINGLE_RX = re.compile(rf"{_MODE_PREFIX}\s*(?:单曲|單曲)(?:循环|循環|重复|重複){_MODE_SUFFIX}")
_PLAY_MODE_RANDOM_RX = re.compile(rf"{_MODE_PREFIX}\s*(?:随机|隨機)播放{_MODE_SUFFIX}")
_PLAY_MODE_SEQ_RX = re.compile(rf"{_MODE_PREFIX}\s*(?:顺序|順序)播放{_MODE_SUFFIX}")
_PLAY_MODE_LOOP_RX = re.compile(
    rf"{_MODE_PREFIX}\s*(?:(?:列表|全部|顺序|順序)?(?:循环|循環)播放|(?:列表|全部)(?:循环|循環)){_MODE_SUFFIX}"
)
_WHAT_PLAYING_RX = re.compile(r"^(?:[现現]在|[这這]首)?(?:在|正在)?播(?:放)?(?:的是)?(?:什么|什麼)(?:歌|曲|[内內]容)?[?？]?$")

_SLEEP_OFF_RX = re.compile(
    r"(\d+|[一二兩两三四五六七八九十半]+)\s*(?:个|個)?(小[时時]|分[钟鐘]|秒[钟鐘]?)\s*(?:之)?[后後].*?(?:[关關][机機閉閉]|[暂暫]?停|停止|睡覺|睡觉|休眠)"
)
_GO_SLEEP_RX = re.compile(r"^(?:我(?:要|想)?(?:睡[觉覺]|休息)了?|晚安(?:喽|囉|了)?)$")

_ALARM_LIST_RX = re.compile(r"(?:[查檢]看|[查询查詢]|查看|我有[几幾][个個]|列出).{0,6}[闹鬧][钟鐘]|^[闹鬧][钟鐘]列表$")
_ALARM_CANCEL_RX = re.compile(r"^(?:取消|关闭|關閉|[删刪]除|关掉|關掉)(?:所有|全部|明早|明天|[今早晚]上?)?(?:的)?(\d{1,2}[:點点](?:\d{1,2}|半)?)?(?:的)?[闹鬧][钟鐘]$")
_ALARM_SET_RX = re.compile(
    r"(?:设|設|定|[设設]置|[设設]定|提醒|叫我).{0,8}?(早[上]?|上午|中午|下午|晚上|明早|明天|[今]?晚)?\s*(\d{1,2}|[一二兩两三四五六七八九十]{1,3})\s*(?:[:：點点]\s*(\d{1,2}|半|[一二三四五六七八九十]{1,3})分?)\s*(?:的)?(?:[闹鬧][钟鐘]|起床|提醒(.*))?"
)

_TIMER_GET_RX = re.compile(r"^(?:[计計][时時]|倒[数數](?:[计計][时時])?)[还還]剩(?:多少|[几幾]分[钟鐘]?|多久)")
_TIMER_CANCEL_RX = re.compile(r"^(?:取消|停止|关掉|關閉)(?:全部|所有)?(?:倒[数數][计計][时時]?|倒[数數]|[计計][时時]器?)$")
_TIMER_SET_RX = re.compile(
    r"^(?:帮我|幫我|请|請)?(?:设|設|定|[设設]置|[设設]定|开启|開啟)?(?:[一]?[个個])?(?:倒[数數][计計][时時]?|倒[数數]|[计計][时時])\s*(\d+|[一二兩两三四五六七八九十半]+)\s*(?:个|個)?(小[时時]|分[钟鐘]|秒[钟鐘]?)"
)
_REMINDER_RX = re.compile(r"^(?:记得|提醒我)\s*(.+)$")


def _cn_int(raw: str) -> int | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in _CN_DIGIT_MAP:
        return _CN_DIGIT_MAP[s]
    if "十" in s:
        a, b = s.split("十", 1)
        tens = 1 if a == "" else _CN_DIGIT_MAP.get(a)
        ones = 0 if b == "" else _CN_DIGIT_MAP.get(b)
        if tens is not None and ones is not None:
            return tens * 10 + ones
    return None


def _duration_to_seconds(num_tok: str, unit_tok: str) -> int | None:
    if num_tok == "半":
        val_f = 0.5
    else:
        n = _cn_int(num_tok)
        if n is None or n <= 0:
            return None
        val_f = float(n)
    if "時" in unit_tok or "时" in unit_tok:
        sec = int(round(val_f * 3600))
    elif "分" in unit_tok:
        sec = int(round(val_f * 60))
    else:
        sec = int(round(val_f))
    return sec if 1 <= sec <= 86400 else None


def _carrier(domain: str, intent: str, category: str, text: str, slots: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    out = {
        "kind": "command",
        "domain": domain,
        "intent": intent,
        "category": category,
        "slots": slots or {},
        "text": text,
    }
    if extra:
        out["meta"] = extra
    return out


def match_zero_ai_extra(core: str, raw: str) -> dict[str, Any] | None:
    """Match extended Zero-AI commands beyond core volume/bt/playback rules."""
    if _BT_SWITCH_RX.match(core) or _BT_SWITCH_RX.match(raw):
        return _carrier("general_command", "switch_command", "bluetooth", "正在切換藍牙裝置")
    if _BT_PLAY_RX.match(core) or _BT_PLAY_RX.match(raw):
        return _carrier("general_command", "play_bluetooth", "bluetooth", "正在播放藍牙音訊")

    if _PLAY_MODE_SINGLE_RX.match(core) or _PLAY_MODE_SINGLE_RX.match(raw):
        return _carrier("general_command", "set_play_mode", "playback", "已切換為單曲循環", {"play_mode": "single"})
    if _PLAY_MODE_RANDOM_RX.match(core) or _PLAY_MODE_RANDOM_RX.match(raw):
        return _carrier("general_command", "set_play_mode", "playback", "已切換為隨機播放", {"play_mode": "random"})
    if _PLAY_MODE_SEQ_RX.match(core) or _PLAY_MODE_SEQ_RX.match(raw):
        return _carrier("general_command", "set_play_mode", "playback", "已切換為順序播放", {"play_mode": "sequential"})
    if _PLAY_MODE_LOOP_RX.match(core) or _PLAY_MODE_LOOP_RX.match(raw):
        return _carrier("general_command", "set_play_mode", "playback", "已切換為列表循環", {"play_mode": "loop"})
    if _WHAT_PLAYING_RX.match(core) or _WHAT_PLAYING_RX.match(raw):
        return _carrier("general_command", "what_are_playing", "playback", "目前沒有在播放音樂")

    m_sleep = _SLEEP_OFF_RX.search(raw)
    if m_sleep:
        sec = _duration_to_seconds(m_sleep.group(1), m_sleep.group(2))
        if sec is not None:
            return _carrier("general_command", "power_off", "sleep_timer", f"好的，將在 {sec} 秒後關閉播放。", {"duration_sec": sec}, duration_sec=sec)
    if _GO_SLEEP_RX.match(core) or _GO_SLEEP_RX.match(raw):
        return _carrier("general_command", "go_to_sleep", "sleep_timer", "晚安，祝你好夢。")

    if _ALARM_LIST_RX.search(raw):
        return _carrier("alarm", "list", "alarms_timers", "正在為您查詢鬧鐘。")
    m_ac = _ALARM_CANCEL_RX.match(core) or _ALARM_CANCEL_RX.match(raw)
    if m_ac:
        t_hint = (m_ac.group(1) or "").strip()
        return _carrier("alarm", "cancel", "alarms_timers", "已為您取消鬧鐘。", {"time_hint": t_hint}, time_hint=t_hint)

    m_tm_get = _TIMER_GET_RX.match(core) or _TIMER_GET_RX.match(raw)
    if m_tm_get:
        return _carrier("countdown", "get_timer_time", "alarms_timers", "正在查詢倒數計時器。")
    if _TIMER_CANCEL_RX.match(core) or _TIMER_CANCEL_RX.match(raw):
        return _carrier("countdown", "cancel", "alarms_timers", "已取消倒數計時。")
    m_tm = _TIMER_SET_RX.match(core) or _TIMER_SET_RX.match(raw)
    if m_tm:
        sec = _duration_to_seconds(m_tm.group(1), m_tm.group(2))
        if sec is not None:
            mins = sec // 60
            spoken = f"好的，已設定 {mins} 分鐘倒數計時。" if (sec % 60 == 0 and mins > 0) else f"好的，已設定 {sec} 秒倒數計時。"
            return _carrier("countdown", "set", "alarms_timers", spoken, {"duration_sec": sec}, duration_sec=sec)

    m_al = _ALARM_SET_RX.search(raw)
    if m_al and ("鬧鐘" in raw or "闹钟" in raw or "起床" in raw):
        period = (m_al.group(1) or "").strip()
        h = _cn_int(m_al.group(2))
        m_raw = (m_al.group(3) or "0").strip()
        m = 30 if m_raw == "半" else (_cn_int(m_raw) or 0)
        if h is not None and 0 <= h <= 23 and 0 <= m <= 59:
            if any(p in period for p in ("下午", "晚上", "晚")) and h < 12:
                h += 12
            elif ("凌晨" in period or "早上" in period) and h == 12:
                h = 0
            hhmm = f"{h:02d}:{m:02d}"
            rep = "daily" if ("每天" in raw or "每日" in raw) else ""
            return _carrier(
                "alarm",
                "set",
                "alarms_timers",
                f"好的，已設定 {hhmm} 鬧鐘。",
                {"time_hhmm": hhmm, "repeat_mask": rep},
                time_hhmm=hhmm,
                repeat_mask=rep,
            )

    m_rem = _REMINDER_RX.match(raw)
    if m_rem:
        body = m_rem.group(1).strip()
        if body:
            return _carrier("reminder", "set", "alarms_timers", f"好的，已記下提醒：{body}。", {"label": body}, label=body)

    return None
