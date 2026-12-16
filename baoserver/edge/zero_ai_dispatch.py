"""Zero-AI deterministic command & alarm/timer/clock dispatcher executed BEFORE LLM quota (A5)."""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any
from zoneinfo import ZoneInfo

from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT, legacy_dict_to_turn_reply
from baoserver.core.rules import parse_device_command
from baoserver.core.turns import TurnReply
from baoserver.edge.nlu_transport import ensure_hydrated_queue
from baoserver.edge.ports import parse_utc_iso

_ZERO_AI_PLAY_MODE_MAP: dict[str, str] = {
    "single": "repeat_one",
    "random": "shuffle",
    "loop": "repeat_all",
    "sequential": "sequential",
}

_TAIPEI_TZ = ZoneInfo("Asia/Taipei")
_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_TIME_STRIP_PUNCT_RX = re.compile(r"[\s,，.。!！?？、~～…·\-—'\"「」『』]+")
_ALARM_ACK_PHRASES = frozenset({
    # Conversational acknowledgement particles & short confirmations (TW & CN)
    "嗯", "嗯嗯", "嗯啊", "嗯好", "喔", "哦", "喔喔", "哦哦", "欸", "對", "对",
    "好", "好的", "好了", "好啦", "好喔", "好哦", "好啊", "好呀", "好吧", "好滴", "好嘞", "好咧",
    "可以", "可以了", "行", "行了", "沒問題", "没问题", "ok", "okay",
    # Explicit knowledge / receipt acknowledgements (TW & CN)
    "知道", "知道啦", "知道囉", "知道啰", "知道了",
    "我知道", "我知道啦", "我知道囉", "我知道啰", "我知道了", "有知道",
    "收到", "收到了", "收到啦",
    "明白", "明白了", "我明白了",
    "了解", "了解了", "我了解了",
    "曉得了", "晓得了",
    # Immediate compliance / action acknowledgements (TW & CN)
    "馬上", "马上", "馬上去", "马上去", "我馬上去", "我马上去",
    "現在去", "现在去", "現在就去", "现在就去", "我現在就去", "我现在就去",
    "這就去", "这就去", "我這就去", "我这就去", "馬上做", "马上做",
    "去做了", "處理了", "处理了", "弄好了", "我起來了", "我起来了", "起來了", "起来了", "起床了",
    # Explicit stop / close / cancel reminder & alarm commands (TW & CN)
    "停", "停止", "停掉", "停了", "停下來", "停下来",
    "停止提醒", "關掉", "关掉", "關閉", "关闭",
    "關閉提醒", "关闭提醒", "關掉提醒", "关掉提醒", "關提醒", "关提醒", "取消提醒",
    "取消鬧鐘", "取消闹钟", "關鬧鐘", "关闹钟", "關掉鬧鐘", "关掉闹钟", "關閉鬧鐘", "关闭闹钟", "停止鬧鐘", "停止闹钟",
    "別叫了", "别叫了", "不要叫了", "不要再叫了", "別再叫了", "别再叫了",
    "別提醒了", "别提醒了", "不要提醒了", "不用提醒了", "不用再提醒了", "不要再提醒了",
    "別響了", "别响了", "不要響了", "不要响了", "不要再響了", "不要再响了",
    "不用了", "好了不用了", "閉嘴", "闭嘴",
})
_ALARM_ACK_LEAD_RX = re.compile(
    r"^(?:嗯+|喔+|哦+|欸+|"
    r"好(?:的|啦|喔|哦|啊|呀|吧|滴|嘞|咧)?|"
    r"行(?:的|啦)?|"
    r"[對对](?:啊|啦)?|"
    r"那|請|请|幫我|帮我|麻煩|麻烦|可以|"
    r"(?:我)?知道(?:了|啦|囉|啰)?|"
    r"(?:我)?收到(?:了|啦)?|"
    r"(?:我)?明白(?:了)?|"
    r"(?:我)?了解(?:了)?|"
    r"[曉晓]得了)"
    r"(.+)$"
)
_ALARM_ACK_TRAIL_RX = re.compile(
    r"^(.+?)(?:[謝谢][謝谢]|感[謝谢]|麻[煩烦]你?|一下|了|吧|啦|喔|哦|啊|呀)+$"
)
_EXPLICIT_STOP_REMINDER_RX = re.compile(
    r"^(?:"
    r"(?:把)?提醒(?:[关關]掉|[关關][闭閉]|停掉|停止|取消)|"
    r"(?:[关關]掉|[关關][闭閉]|停掉|停止|取消)提醒|"
    r"(?:別|别|不要|不用)(?:再)?提醒"
    r")$"
)
_EXPLICIT_STOP_ALARM_RX = re.compile(
    r"^(?:"
    r"(?:把)?[闹鬧][钟鐘](?:[关關]掉|[关關][闭閉]|停掉|停止|取消)|"
    r"(?:[关關]掉|[关關][闭閉]|停掉|停止|取消)[闹鬧][钟鐘]"
    r")$"
)


def _iter_ack_candidates(text: str, *, max_prefix_steps: int = 4) -> list[str]:
    cleaned = _TIME_STRIP_PUNCT_RX.sub("", (text or "").strip()).lower()
    if not cleaned:
        return []
    candidates: list[str] = []
    cur = cleaned
    for _ in range(max_prefix_steps + 1):
        candidates.append(cur)
        m_trail = _ALARM_ACK_TRAIL_RX.match(cur)
        if m_trail and m_trail.group(1):
            candidates.append(m_trail.group(1))
        m_lead = _ALARM_ACK_LEAD_RX.match(cur)
        if not m_lead or not m_lead.group(1):
            break
        cur = m_lead.group(1)
    return candidates


def is_explicit_stop_reminder_utterance(text: str) -> bool:
    """Return True when text is an explicit stop/close/cancel reminder command (safe post-wake_ptc_200)."""
    for cand in _iter_ack_candidates(text):
        if _EXPLICIT_STOP_REMINDER_RX.match(cand):
            return True
    return False


def is_alarm_ack_utterance(text: str) -> bool:
    """Return True when cleaned ASR text matches a crisp Zero-AI alarm nag acknowledgement."""
    for cand in _iter_ack_candidates(text):
        if cand in _ALARM_ACK_PHRASES or _EXPLICIT_STOP_REMINDER_RX.match(cand) or _EXPLICIT_STOP_ALARM_RX.match(cand):
            return True
    return False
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


def _sync_voice_playback(
    carrier: dict[str, Any], *, device_id: str, policy: Any, portal: Any, media_queue: Any
) -> TurnReply | None:
    mq = media_queue if media_queue is not None else getattr(portal, "media_queue", None)
    actor = getattr(portal, "playback_actor", None) if portal is not None else None
    use_actor = actor is not None and (mq is None or actor.media_queue is mq)
    intent = str(carrier.get("intent") or "")
    slots = carrier.get("slots") if isinstance(carrier.get("slots"), dict) else {}
    if mq is not None:
        ensure_hydrated_queue(mq, device_id, portal)
    has_q = bool(mq is not None and mq.has_active_queue(device_id))

    if intent in ("pause", "stop"):
        next_state = "paused" if intent == "pause" else "stopped"
        if use_actor:
            actor.pause(device_id, source="zero_ai") if intent == "pause" else actor.stop(device_id, source="zero_ai")
        elif has_q:
            mq.set_play_state(device_id, next_state)
        elif portal is not None and callable(getattr(portal, "sync_playback_status", None)):
            portal.sync_playback_status(device_id, {"play_state": next_state})
        return None

    if intent == "set_play_mode":
        eff_mode = _ZERO_AI_PLAY_MODE_MAP.get(str(slots.get("play_mode") or "").strip().lower())
        if eff_mode:
            if use_actor and has_q:
                actor.set_play_mode(device_id, eff_mode, source="zero_ai")
            else:
                if has_q:
                    mq.set_play_mode(device_id, eff_mode)
                if portal is not None and callable(getattr(portal, "set_device_play_mode", None)):
                    if getattr(portal, "media_queue", None) is not mq or not has_q:
                        portal.set_device_play_mode(device_id, eff_mode)
        return None

    if intent == "what_are_playing" and has_q:
        snap = actor.get_snapshot(device_id, hydrate=False) if use_actor else mq.snapshot(device_id, hydrate=False)
        cur_tr = snap.get("current_track") if isinstance(snap, dict) else None
        cur_state = snap.get("media_state") or snap.get("play_state") if isinstance(snap, dict) else ""
        if cur_tr and cur_state in ("playing", "paused"):
            verb = "正在播放" if cur_state == "playing" else "已暫停"
            carrier["text"] = f"目前{verb}「{cur_tr.get('title') or ''}」。"
        return None

    if intent == "play" and mq is not None:
        if not has_q:
            return TurnReply(
                speak_text="目前沒有可播放的音樂，請告訴我想聽的歌曲或播放清單。",
                commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT,
            )
        snap = actor.get_snapshot(device_id, hydrate=False) if use_actor else mq.snapshot(device_id, hydrate=False)
        cur_state = snap.get("media_state") or snap.get("play_state") if isinstance(snap, dict) else "stopped"
        if cur_state in ("paused", "interrupted"):
            if use_actor:
                actor.resume(device_id, source="zero_ai")
            else:
                mq.set_play_state(device_id, "playing")
            return None
        coord = getattr(portal, "ytlite_coordinator", None) if portal is not None else None
        pub_base, announce_title = "http://192.168.50.12", False
        if coord is not None:
            pol = coord.evaluate_device_policy(device_id, for_auto_next=False)
            if not pol.is_permitted:
                coord.record_denial(pol.denial_reason or "disabled")
                return TurnReply(
                    speak_text=pol.refusal_text or "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。",
                    commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT,
                )
            pub_base = (pol.public_base_url or pub_base).strip().rstrip("/")
            announce_title = bool(pol.announce_track_title)
        try:
            if use_actor:
                p_res = actor.jump_to(device_id, int(snap.get("current_index") or 0), source="zero_ai")
                if not p_res.committed or p_res.track is None or not p_res.token:
                    return None
                track, token, has_next = p_res.track, p_res.token, p_res.has_next
            else:
                track, token, has_next = mq.jump_to(device_id, int(snap.get("current_index") or 0))
        except Exception:
            return None
        owner_uid = str(getattr(policy, "owner_user_id", "") or "").strip()
        pl_store = getattr(portal, "playlists", None) if portal is not None else None
        if owner_uid and pl_store is not None and callable(getattr(pl_store, "record_history", None)):
            try:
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
    return None


def try_zero_ai_turn(
    clean_text: str,
    *,
    device_id: str,
    policy: Any = None,
    portal: Any = None,
    media_queue: Any = None,
    now_dt: datetime | None = None,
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
    cat = str(carrier.get("category") or "volume") if carrier is not None else ""
    if carrier is None or not controls.get(cat, True):
        return None
    if cat == "playback":
        if (pb_reply := _sync_voice_playback(carrier, device_id=device_id, policy=policy, portal=portal, media_queue=media_queue)) is not None:
            return pb_reply
    elif cat == "alarms_timers" and portal is not None and policy is not None:
        if owner_uid := str(getattr(policy, "owner_user_id", "") or "").strip():
            _sync_voice_alarm_timer(carrier, portal=portal, user_id=owner_uid, devid=device_id)
    return legacy_dict_to_turn_reply(carrier)
