"""Zero-AI deterministic command & alarm/timer/clock dispatcher executed BEFORE LLM quota (A5)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from baoserver.agent.llm_prompts import _default_taipei_now, match_taipei_time_fast_path
from baoserver.core.mapper import legacy_dict_to_turn_reply
from baoserver.core.rules import parse_device_command
from baoserver.core.turns import TurnReply
from baoserver.portal.db import parse_utc_iso


def _sync_voice_alarm_timer(
    carrier: dict[str, Any],
    *,
    portal: Any,
    user_id: str,
    devid: str,
) -> None:
    store = getattr(portal, "box_controls", None)
    if store is None or not user_id or not devid:
        return
    dom = str(carrier.get("domain") or "")
    intent = str(carrier.get("intent") or "")
    meta = carrier.get("meta") if isinstance(carrier.get("meta"), dict) else {}

    try:
        if dom == "alarm" and intent == "set":
            hhmm = str(meta.get("time_hhmm") or "").strip()
            if hhmm:
                store.create_alarm(
                    user_id=user_id,
                    devid=devid,
                    time_hhmm=hhmm,
                    repeat_mask=str(meta.get("repeat_mask") or ""),
                    label="語音鬧鐘",
                    enabled=True,
                )
        elif dom == "alarm" and intent == "list":
            alarms = [a for a in store.list_alarms(user_id=user_id, devid=devid) if a.get("enabled")]
            if not alarms:
                carrier["text"] = "目前沒有設定任何鬧鐘。"
            else:
                parts = [f"{a['time_hhmm']}" for a in alarms[:5]]
                carrier["text"] = f"目前共有 {len(alarms)} 個鬧鐘，時間為 {'、'.join(parts)}。"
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
            else:
                fire_dt = parse_utc_iso(timers[0].get("fire_at"))
                if fire_dt is not None:
                    rem = max(0, int((fire_dt - datetime.now(timezone.utc)).total_seconds()))
                    mins, secs = divmod(rem, 60)
                    carrier["text"] = (
                        f"倒數計時還剩 {mins} 分 {secs} 秒。" if mins > 0 else f"倒數計時還剩 {secs} 秒。"
                    )
    except Exception:
        pass


def try_zero_ai_turn(
    clean_text: str,
    *,
    device_id: str,
    policy: Any = None,
    portal: Any = None,
    now_dt: datetime | None = None,
) -> TurnReply | None:
    """Resolve deterministic Zero-AI rules gated by per-box zero_ai_controls before LLM quota."""
    txt = (clean_text or "").strip()
    if not txt:
        return None
    controls = getattr(policy, "zero_ai_controls", None)
    if not isinstance(controls, dict):
        controls = {
            "volume": True,
            "clock": True,
            "bluetooth": True,
            "playback": True,
            "sleep_timer": True,
            "alarms_timers": True,
        }

    # 1. Clock/Date fast path (respects per-box clock_24h and clock toggle)
    if controls.get("clock", True):
        now = now_dt if now_dt is not None else _default_taipei_now()
        c24 = bool(getattr(policy, "clock_24h", True)) if policy is not None else True
        clock_reply = match_taipei_time_fast_path(txt, now, clock_24h=c24)
        if clock_reply is not None:
            return clock_reply

    # 2. Local command rules (volume, bluetooth, playback, sleep_timer, alarms_timers)
    carrier = parse_device_command(txt)
    if carrier is None:
        return None
    category = str(carrier.get("category") or "volume")
    if not controls.get(category, True):
        return None

    if category == "alarms_timers" and portal is not None and policy is not None:
        owner_uid = str(getattr(policy, "owner_user_id", "") or "").strip()
        if owner_uid:
            _sync_voice_alarm_timer(carrier, portal=portal, user_id=owner_uid, devid=device_id)

    return legacy_dict_to_turn_reply(carrier)
