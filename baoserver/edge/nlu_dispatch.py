"""NLU turn orchestration, Zero-AI fast path, quota gating, and agent dispatch (A22)."""
from __future__ import annotations

import threading
import time
from typing import Any

from baoserver.core.conversation import is_replay_trigger
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore
from baoserver.edge import http1
from baoserver.edge.nlu_transport import (
    _match_queue_nav,
    handle_empty_text_transport,
    ingest_business_status_notification,
    queue_nav_reply,
)
from baoserver.edge.ports import (
    EdgeQuotaError,
    is_agent_error,
    is_pairing_utterance,
    is_quota_error,
    is_rate_limit_error,
    make_agent_error,
    make_utterance,
)
from baoserver.edge.zero_ai_dispatch import is_alarm_ack_utterance, is_explicit_stop_reminder_utterance, try_zero_ai_turn

_FALLBACK_TURN_STORE = TurnStore()
_DEVICE_OWNER_LOCK = threading.Lock()
_LAST_DEVICE_OWNER: dict[str, str] = {}


def _sync_conversation_tenant(conv: Any, device_id: str, policy: Any) -> None:
    """Isolate ConversationManager rolling history if a device changes tenant owner."""
    if conv is None or policy is None:
        return
    owner_uid = str(getattr(policy, "owner_user_id", "") or "").strip()
    if not owner_uid:
        return
    with _DEVICE_OWNER_LOCK:
        prev = _LAST_DEVICE_OWNER.get(device_id)
        _LAST_DEVICE_OWNER[device_id] = owner_uid
    if prev and prev != owner_uid and callable(getattr(conv, "clear_history", None)):
        conv.clear_history(device_id)


def _coerce_turn_reply(answer: Any) -> TurnReply:
    if isinstance(answer, TurnReply):
        return answer
    if isinstance(answer, dict):
        if "speak_text" in answer and "commands" in answer and "session" in answer:
            return TurnReply.from_dict(answer)
        if "text" in answer:
            return TurnReply(
                speak_text=str(answer.get("text") or ""), commands=[], session="end_session",
                domain=str(answer.get("domain") or FREEFORM_DOMAIN), intent=str(answer.get("intent") or FREEFORM_INTENT),
            )
    return TurnReply(speak_text=str(answer or ""), commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)


def _mapped_meta(mapped: Any, *, turn_id: str | None, turn_status: str, adapter: str, **extra: Any) -> dict[str, Any]:
    meta = {
        "reply_kind": mapped.reply_kind,
        "command_intent": mapped.command_intent,
        "dropped_commands": list(mapped.dropped_commands),
        "turn_id": turn_id,
        "turn_status": turn_status,
        "agent_adapter": adapter,
    }
    meta.update(extra)
    return meta


def _record_portal_turn(
    portal: Any, policy: Any, mapped: Any, *, turn_id: str | None, sid: str, clean_text: str,
    t_start: float, stt_ms: int, cmds: list[Any] | None = None, is_error: bool = False,
    error_code: str = "", reply_text_override: str | None = None,
) -> None:
    if portal is None or policy is None:
        return
    llm_ms = int(round(max(0.0, (time.monotonic() - t_start) * 1000.0)))
    ans = (mapped.intent_protocol.get("answer") or {}) if (mapped and isinstance(mapped.intent_protocol, dict)) else {}
    reply_txt = reply_text_override if reply_text_override is not None else str(ans.get("text") or "")
    dom = str((mapped.intent_protocol or {}).get("domain") or "") if mapped else ""
    intent_name = str((mapped.intent_protocol or {}).get("intent") or "") if mapped else ""
    portal.record_turn_result(
        policy=policy, turn_id=turn_id, sid=sid, transcript=clean_text, reply_text=reply_txt,
        domain=dom, intent=intent_name,
        tool_calls=[c.to_dict() if hasattr(c, "to_dict") else c for c in (cmds or [])],
        stt_ms=max(0, int(stt_ms)), llm_ms=llm_ms, tts_ms=0, total_ms=max(0, int(stt_ms)) + llm_ms,
        is_error=is_error, **({"error_code": error_code} if error_code else {}),
    )


def _sync_voice_volume(portal: Any, device_id: str, commands: list[Any] | None) -> None:
    """Persist and broadcast absolute voice volume commands immediately to portal SSE."""
    if portal is None or not commands:
        return
    mqtt_store = getattr(portal, "mqtt_store", None)
    rec_fn = getattr(mqtt_store, "record_control_state", None)
    if not callable(rec_fn):
        return
    target_vol: int | None = None
    for cmd in commands:
        name = str(getattr(cmd, "name", "") or "").strip()
        if name == "volume_set":
            raw_v = getattr(cmd, "value", None)
            if raw_v is not None:
                try:
                    target_vol = max(0, min(10, int(raw_v)))
                except (TypeError, ValueError):
                    pass
        elif name == "volume_max":
            target_vol = 10
        elif name == "volume_min":
            target_vol = 0
    if target_vol is None:
        return
    try:
        rec_fn(device_id, "vol_set", volume=target_vol)
    except Exception:
        return
    pub_fn = getattr(portal, "publish_device_bus_snapshot", None)
    if callable(pub_fn):
        try:
            pub_fn(device_id, source="voice_volume")
        except Exception:
            pass


def _dispatch_business(state: Any, *, sid: str, source: str, eff_device_id: str, business_intent: str, intent_raw: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if state.PORTAL is not None:
        try:
            state.PORTAL.record_business_heartbeat(device_id=eff_device_id)
        except Exception:
            pass
    ingest_business_status_notification(state.PORTAL, eff_device_id, business_intent, intent_raw)
    if state.AGENT is not None:
        reply = state.AGENT.handle_business(business_intent) or TurnReply(speak_text="", commands=[], session="end_session")
        mapped = state.MAPPER.map_with_meta(reply, sid=sid, transcript="")
        return mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="business", adapter=state.AGENT.name)
    if state.HOOK is not None:
        raw_reply = state.HOOK.handle(make_utterance(sid, source, None, business_intent))
        mapped = state.MAPPER.map_with_meta(raw_reply, sid=sid, transcript="")
        return mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="business", adapter="legacy_hook")
    raise make_agent_error("not_initialized", "neither AGENT nor HOOK is configured")


def _dispatch_pairing(state: Any, *, sid: str, clean_text: str, eff_device_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    state.PORTAL.registry.register_or_touch(eff_device_id, touch_turn=False)
    try:
        spoken = state.PORTAL.pairing.issue_voice_code(eff_device_id).spoken_text
    except Exception as exc:
        if not is_rate_limit_error(exc):
            raise
        spoken = "配對碼請求太頻繁，請稍後再試。"
    state.PORTAL.telemetry.record_heartbeat(devid=eff_device_id)
    pair_reply = TurnReply(speak_text=spoken, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    mapped = state.MAPPER.map_with_meta(pair_reply, sid=sid, transcript=clean_text)
    return mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="portal_pairing", adapter="portal_pairing")


def _dispatch_agent_turn(
    state: Any, *, sid: str, clean_text: str, eff_device_id: str, stt_provider: str,
    audio_ms: int, elapsed_ms: int, deadline_ms: int | None, stt_ms: int, policy: Any, llm_target: Any, t_turn_start: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    store = state.TURN_STORE or _FALLBACK_TURN_STORE
    conv = state.CONVERSATION
    agent = state.AGENT
    if conv is not None and is_replay_trigger(clean_text, conv.replay_triggers):
        outcome = conv.consume_late_reply(eff_device_id, sid or None, user_text=clean_text)
        replay_reply = _coerce_turn_reply(outcome.answer)
        mapped = state.MAPPER.map_with_meta(replay_reply, sid=sid, transcript=clean_text)
        _sync_voice_volume(state.PORTAL, eff_device_id, replay_reply.commands)
        _record_portal_turn(state.PORTAL, policy, mapped, turn_id=outcome.turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=replay_reply.commands)
        return mapped.intent_protocol, _mapped_meta(mapped, turn_id=outcome.turn_id, turn_status=outcome.status, adapter=agent.name, agent_deadline=False, replayed=outcome.replayed)

    history = conv.get_context_history(eff_device_id) if conv is not None else []
    if policy is not None and isinstance(max_h := getattr(policy, "max_history_turns", None), int) and max_h >= 0:
        history = [] if max_h == 0 else history[-(max_h * 2):]
    eff_locale = str(getattr(policy, "locale", "") or "").strip() or state.DEVICE_LOCALE
    eff_deadline_ms = int(deadline_ms) if deadline_ms is not None else (conv.compute_deadline_ms(elapsed_ms=elapsed_ms) if conv is not None else state.AGENT_DEADLINE_MS)
    turn_req = TurnRequest.new(
        text=clean_text, session_id=sid, device_id=eff_device_id, locale=eff_locale,
        stt_provider=stt_provider, audio_ms=audio_ms, deadline_ms=eff_deadline_ms, history=history,
    )
    if policy is not None:
        setattr(turn_req, "_runtime_policy", policy)
    if llm_target is not None:
        setattr(turn_req, "_llm_execution_target", llm_target)
    cancel_ev = threading.Event()
    setattr(turn_req, "_cancel_event", cancel_ev)
    setattr(turn_req, "_deadline_monotonic", time.monotonic() + (eff_deadline_ms / 1000.0))
    turn_id = agent.submit(turn_req, store)

    if conv is not None:
        capture_wait_s = max(1.0, conv.late_capture_timeout_s + 5.0)

        def _await_agent() -> TurnReply:
            rec = store.await_reply(turn_id, timeout_s=capture_wait_s)
            if rec is None:
                raise make_agent_error("turn_missing", f"turn {turn_id} disappeared", adapter=agent.name)
            if rec.status == "failed":
                raise make_agent_error("turn_failed", rec.error or "agent execution failed", adapter=agent.name)
            if rec.reply is None:
                raise make_agent_error("turn_incomplete", f"turn {turn_id} ended without reply", adapter=agent.name)
            return rec.reply

        try:
            outcome = conv.execute_turn(
                device_id=eff_device_id, user_text=clean_text, handler=_await_agent,
                session_id=sid, turn_id=turn_id, elapsed_ms=elapsed_ms, deadline_ms=eff_deadline_ms,
                cancel_event=cancel_ev,
            )
        except Exception as exc:
            cancel_ev.set()
            if is_agent_error(exc):
                _record_portal_turn(state.PORTAL, policy, None, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, is_error=True, error_code=str(getattr(exc, "code", "")), reply_text_override="")
            raise
        if outcome.status == "deadline_filler":
            cancel_ev.set()
            store.mark_timed_out(turn_id)
            hold = TurnReply(speak_text=str(outcome.answer), commands=[], session="continue", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
            mapped = state.MAPPER.map_with_meta(hold, sid=sid, transcript=clean_text)
            _record_portal_turn(state.PORTAL, policy, mapped, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=hold.commands)
            return mapped.intent_protocol, _mapped_meta(mapped, turn_id=turn_id, turn_status="timed_out", adapter=agent.name, agent_deadline=True, replayed=False, deadline_ms=outcome.deadline_ms)
        final_reply = _coerce_turn_reply(outcome.answer)
        mapped = state.MAPPER.map_with_meta(final_reply, sid=sid, transcript=clean_text)
        _sync_voice_volume(state.PORTAL, eff_device_id, final_reply.commands)
        _record_portal_turn(state.PORTAL, policy, mapped, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=final_reply.commands)
        if mapped.dropped_commands:
            http1.LOG.write({"kind": "dropped_command", "role": "mapper", "turn_id": turn_id, "dropped": list(mapped.dropped_commands)})
        return mapped.intent_protocol, _mapped_meta(mapped, turn_id=turn_id, turn_status="completed", adapter=agent.name, agent_deadline=False, replayed=False, deadline_ms=outcome.deadline_ms)

    rec = store.await_reply(turn_id, timeout_s=max(0.05, eff_deadline_ms / 1000.0))
    if rec is None or rec.status == "failed":
        code = "turn_missing" if rec is None else "turn_failed"
        msg = f"turn {turn_id} disappeared" if rec is None else (rec.error or "agent execution failed")
        _record_portal_turn(state.PORTAL, policy, None, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, is_error=True, error_code=code, reply_text_override="")
        raise make_agent_error(code, msg, adapter=agent.name)
    if rec.status == "pending" or rec.reply is None:
        cancel_ev.set()
        store.mark_timed_out(turn_id)
        hold = TurnReply(speak_text=state.HOLD_LINE_TEXT, commands=[], session="continue", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
        mapped = state.MAPPER.map_with_meta(hold, sid=sid, transcript=clean_text)
        _record_portal_turn(state.PORTAL, policy, mapped, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=hold.commands)
        return mapped.intent_protocol, _mapped_meta(mapped, turn_id=turn_id, turn_status="timed_out", adapter=agent.name, agent_deadline=True, replayed=False)
    mapped = state.MAPPER.map_with_meta(rec.reply, sid=sid, transcript=clean_text)
    _sync_voice_volume(state.PORTAL, eff_device_id, rec.reply.commands)
    _record_portal_turn(state.PORTAL, policy, mapped, turn_id=turn_id, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=rec.reply.commands)
    if mapped.dropped_commands:
        http1.LOG.write({"kind": "dropped_command", "role": "mapper", "turn_id": turn_id, "dropped": list(mapped.dropped_commands)})
    return mapped.intent_protocol, _mapped_meta(mapped, turn_id=turn_id, turn_status="completed", adapter=agent.name, agent_deadline=False, replayed=False)


def _finish_alarm_nag_ack(
    state: Any,
    *,
    sid: str,
    clean_text: str,
    eff_device_id: str,
    t_turn_start: float,
    stt_ms: int,
    actor: Any,
    ack_cnt: int,
    ack_reason: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    policy = state.PORTAL.before_turn(device_id=eff_device_id, sid=sid) if state.PORTAL is not None else None
    ack_reply = TurnReply(speak_text="好的，已停止提醒。", commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
    mapped = state.MAPPER.map_with_meta(ack_reply, sid=sid, transcript=clean_text)
    _record_portal_turn(state.PORTAL, policy, mapped, turn_id=None, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=ack_reply.commands)
    if actor is not None:
        try:
            actor.interrupt_end(eff_device_id, "wakeup")
        except Exception:
            pass
    return mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="alarm_nag_ack", adapter="zero_ai_rules", nag_ack_count=ack_cnt, nag_ack_reason=ack_reason)


def dispatch_turn_with_state(
    state: Any, *, sid: str, source: str, text: str | None = None, business_intent: str | None = None,
    stt_provider: str = "", audio_ms: int = 0, elapsed_ms: int = 0, deadline_ms: int | None = None,
    device_id: str | None = None, stt_ms: int = 0, intent_raw: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one turn through Zero-AI, Portal quota guard, BaseAgent, ConversationManager, and ReplyMapper."""
    eff_device_id = (device_id or state.DEVICE_ID).strip() or state.DEVICE_ID
    if business_intent:
        return _dispatch_business(state, sid=sid, source=source, eff_device_id=eff_device_id, business_intent=business_intent, intent_raw=intent_raw)

    clean_text = text or ""
    if not clean_text.strip():
        if (empty_nav := handle_empty_text_transport(state, sid=sid, device_id=eff_device_id, intent_raw=intent_raw)) is not None:
            return empty_nav

    t_turn_start = time.monotonic()
    actor = getattr(state.PORTAL, "playback_actor", None) if state.PORTAL is not None else None
    sched = getattr(state.PORTAL, "alarm_scheduler", None) if state.PORTAL is not None else None
    nag_ack_meta: dict[str, Any] = {}
    if clean_text.strip() and sched is not None and sched.has_active_nags(eff_device_id):
        if is_alarm_ack_utterance(clean_text):
            ack_cnt = int(sched.ack_active_nags_for_device(eff_device_id, reason="asr_ack") or 0)
            return _finish_alarm_nag_ack(
                state,
                sid=sid,
                clean_text=clean_text,
                eff_device_id=eff_device_id,
                t_turn_start=t_turn_start,
                stt_ms=stt_ms,
                actor=actor,
                ack_cnt=ack_cnt,
                ack_reason=("asr_ack" if ack_cnt > 0 else None),
            )
        ack_cnt = int(sched.ack_active_nags_for_device(eff_device_id, reason="asr_speech") or 0)
        if ack_cnt > 0:
            nag_ack_meta = {"nag_ack_count": ack_cnt, "nag_ack_reason": "asr_speech"}
    elif clean_text.strip() and is_explicit_stop_reminder_utterance(clean_text):
        return _finish_alarm_nag_ack(
            state,
            sid=sid,
            clean_text=clean_text,
            eff_device_id=eff_device_id,
            t_turn_start=t_turn_start,
            stt_ms=stt_ms,
            actor=actor,
            ack_cnt=0,
            ack_reason=None,
        )

    def _finish_non_media_wakeup(ip_out: dict[str, Any], meta_out: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if nag_ack_meta:
            meta_out.update(nag_ack_meta)
        if actor is not None and meta_out.get("reply_kind") != "play":
            try:
                actor.interrupt_end(eff_device_id, "wakeup")
            except Exception:
                pass
        return ip_out, meta_out

    if (nav_action := _match_queue_nav(clean_text)) is not None:
        if (nav_reply := queue_nav_reply(state, eff_device_id, nav_action)) is not None:
            mapped = state.MAPPER.map_with_meta(nav_reply, sid=sid, transcript=clean_text)
            return _finish_non_media_wakeup(mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="media_queue", adapter="media_queue"))

    if state.PORTAL is not None and is_pairing_utterance(clean_text):
        return _finish_non_media_wakeup(*_dispatch_pairing(state, sid=sid, clean_text=clean_text, eff_device_id=eff_device_id))

    policy = state.PORTAL.before_turn(device_id=eff_device_id, sid=sid) if state.PORTAL is not None else None
    _sync_conversation_tenant(state.CONVERSATION, eff_device_id, policy)
    local_reply = (
        try_zero_ai_turn(clean_text, device_id=eff_device_id, policy=policy, portal=state.PORTAL, media_queue=state.MEDIA_QUEUE)
        if (state.PORTAL is not None or state.MEDIA_QUEUE is not None)
        else None
    )
    if local_reply is not None:
        mapped = state.MAPPER.map_with_meta(local_reply, sid=sid, transcript=clean_text)
        _sync_voice_volume(state.PORTAL, eff_device_id, local_reply.commands)
        _record_portal_turn(state.PORTAL, policy, mapped, turn_id=None, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, cmds=local_reply.commands)
        return _finish_non_media_wakeup(mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="local_handled", adapter="zero_ai_rules"))

    llm_target = None
    if state.PORTAL is not None and clean_text.strip():
        try:
            llm_target = state.PORTAL.resolve_llm_execution(eff_device_id, policy=policy)
            if getattr(llm_target, "mode", "") == "none":
                raise EdgeQuotaError("QUOTA_BYOK_REQUIRED", "本音箱目前為純本機模式，請先到管理後台設定並綁定 API 金鑰 / 憑證槽位。", http_status=402)
        except Exception as exc:
            if not is_quota_error(exc):
                raise
            q_msg = str(getattr(exc, "message", exc))
            q_code = str(getattr(exc, "code", "QUOTA_ERROR"))
            quota_reply = TurnReply(speak_text=q_msg, commands=[], session="end_session", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT)
            mapped = state.MAPPER.map_with_meta(quota_reply, sid=sid, transcript=clean_text)
            _record_portal_turn(state.PORTAL, policy, mapped, turn_id=None, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms, is_error=True, error_code=q_code, reply_text_override=q_msg)
            return _finish_non_media_wakeup(mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="quota_denied", adapter="portal_quota", error_code=q_code))

    if state.AGENT is not None:
        try:
            ip_ag, meta_ag = _dispatch_agent_turn(
                state, sid=sid, clean_text=clean_text, eff_device_id=eff_device_id, stt_provider=stt_provider,
                audio_ms=audio_ms, elapsed_ms=elapsed_ms, deadline_ms=deadline_ms, stt_ms=stt_ms, policy=policy,
                llm_target=llm_target, t_turn_start=t_turn_start,
            )
            return _finish_non_media_wakeup(ip_ag, meta_ag)
        except Exception:
            if actor is not None:
                try:
                    actor.interrupt_end(eff_device_id, "wakeup")
                except Exception:
                    pass
            raise

    if state.HOOK is not None:
        raw_reply = state.HOOK.handle(make_utterance(sid, source, clean_text, None))
        mapped = state.MAPPER.map_with_meta(raw_reply, sid=sid, transcript=clean_text)
        _record_portal_turn(state.PORTAL, policy, mapped, turn_id=None, sid=sid, clean_text=clean_text, t_start=t_turn_start, stt_ms=stt_ms)
        return _finish_non_media_wakeup(mapped.intent_protocol, _mapped_meta(mapped, turn_id=None, turn_status="legacy_hook", adapter="legacy_hook"))

    raise make_agent_error("not_initialized", "neither AGENT nor HOOK is configured")
