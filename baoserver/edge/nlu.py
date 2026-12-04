"""NLU core: /intent/invoke on jp-ovs, speaker API on jp-xiaobaoapispeaker (seeded from server/replica/nlu.py)."""
from __future__ import annotations

import json
import re
import time
from typing import Any

from baoserver.agent.base import AgentError, BaseAgent
from baoserver.agent.hook import utterance
from baoserver.core.conversation import ConversationManager, DEFAULT_FILLER_TEXT, is_replay_trigger
from baoserver.core.mapper import (
    DEFAULT_MAPPER,
    FREEFORM_DOMAIN,
    FREEFORM_INTENT,
    ReplyMapper,
)
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.rules import parse_device_command, parse_volume_command
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore
from baoserver.edge import http1, stubs
from baoserver.edge.http1 import json_resp, route, shape
from baoserver.edge.zero_ai_dispatch import try_zero_ai_turn
from baoserver.portal.db import PortalQuotaError, PortalRateLimitError
from baoserver.portal.pairing import is_pairing_utterance
from baoserver.portal.settings import extract_device_id

HOOK = None  # legacy RuleTableHook / AgentHookBridge (set by baoserver.main)
AGENT: BaseAgent | None = None
TURN_STORE: TurnStore | None = None
CONVERSATION: ConversationManager | None = None
MAPPER: ReplyMapper = DEFAULT_MAPPER
AGENT_DEADLINE_MS: int = 4500
DEVICE_ID: str = "bao-01"
DEVICE_LOCALE: str = "zh-TW"
PORTAL: Any = None
MEDIA_QUEUE: MediaQueueManager | None = None
YTLITE_PUBLIC_BASE_URL: str = "http://192.168.50.12"
YTLITE_COORDINATOR: Any = None
HOLD_LINE_TEXT = DEFAULT_FILLER_TEXT
PROVIDER_ERROR_LINE_TEXT = "語音服務暫時有問題"
_FALLBACK_TURN_STORE = TurnStore()

LABEL_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_QUEUE_EDGE_STRIP_RX = re.compile(r"^[\s,，.。!！?？、~～]+|[\s,，.。!！?？、~～]+$")
_QUEUE_NEXT_RX = re.compile(
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:播放|听|聽|跳到|切到|换|換)?下一(?:首|曲|[个個])(?:歌|曲|[节節]目)?$|"
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:切歌|换一?首歌?|換一?首歌?)$"
)
_QUEUE_PREV_RX = re.compile(
    r"^(?:请|請|帮我|幫我|麻煩|麻烦)?(?:播放|听|聽|回到|跳到|切到|换|換)?(?:上一(?:首|曲|[个個])(?:歌|曲|[节節]目)?|前一首(?:歌)?)$"
)


class AgentHookBridge:
    """Legacy HOOK-compatible facade routing through nlu.dispatch_turn (for h2tts /healthz)."""

    def __init__(self, agent: BaseAgent):
        self.agent = agent
        if hasattr(agent, "t"):
            self.t = agent.t

    def handle(self, utt: dict[str, Any]) -> dict[str, Any]:
        bi = utt.get("business_intent")
        sid = str(utt.get("sid") or "")
        source = str(utt.get("source") or "invoke")
        text = None if bi else (utt.get("text") or "")
        ip, meta = nlu_dispatch_with_reply(
            sid=sid,
            source=source,
            text=text,
            business_intent=bi,
        )
        del ip
        return meta


def nlu_dispatch_with_reply(
    *,
    sid: str,
    source: str,
    text: str | None = None,
    business_intent: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ip, meta = dispatch_turn(
        sid=sid,
        source=source,
        text=text,
        business_intent=business_intent,
    )
    ans = ip.get("answer") or {}
    dom = ip.get("domain") or ""
    intent = ip.get("intent") or ""
    rkind = meta.get("reply_kind") or "none"
    if rkind == "command":
        legacy = {
            "kind": "command",
            "domain": dom,
            "intent": intent,
            "slots": ip.get("slots") or {},
            "text": ans.get("text") or "",
        }
    elif rkind == "play":
        legacy = {
            "kind": "play",
            "audio_url": ans.get("audio") or "",
            "text": ans.get("text") or "",
            "domain": dom,
            "intent": intent,
        }
    elif rkind == "speak":
        legacy = {
            "kind": "speak",
            "domain": dom,
            "intent": intent,
            "text": ans.get("text") or "",
        }
    else:
        legacy = {"kind": "none"}
    return ip, legacy


def configure(
    *,
    agent: BaseAgent | None = None,
    turn_store: TurnStore | None = None,
    conversation: ConversationManager | None = None,
    mapper: ReplyMapper | None = None,
    hook: Any = None,
    deadline_ms: int | None = None,
    device_id: str = "bao-01",
    locale: str = "zh-TW",
    portal: Any = None,
    media_queue: MediaQueueManager | None = None,
    ytlite_public_base_url: str = "http://192.168.50.12",
    ytlite_coordinator: Any = None,
) -> None:
    global HOOK, AGENT, TURN_STORE, CONVERSATION, MAPPER, AGENT_DEADLINE_MS, DEVICE_ID, DEVICE_LOCALE, PORTAL
    global MEDIA_QUEUE, YTLITE_PUBLIC_BASE_URL, YTLITE_COORDINATOR
    AGENT = agent
    TURN_STORE = turn_store
    CONVERSATION = conversation
    MAPPER = mapper or DEFAULT_MAPPER
    PORTAL = portal
    MEDIA_QUEUE = media_queue
    YTLITE_PUBLIC_BASE_URL = (ytlite_public_base_url or "http://192.168.50.12").strip().rstrip("/")
    YTLITE_COORDINATOR = ytlite_coordinator or getattr(portal, "ytlite_coordinator", None)
    if hook is not None:
        HOOK = hook
    elif agent is not None:
        HOOK = AgentHookBridge(agent)
    else:
        HOOK = None
    if deadline_ms is not None:
        AGENT_DEADLINE_MS = int(deadline_ms)
    elif conversation is not None:
        AGENT_DEADLINE_MS = conversation.compute_deadline_ms()
    else:
        AGENT_DEADLINE_MS = 4500
    DEVICE_ID = (device_id or "bao-01").strip()
    DEVICE_LOCALE = (locale or "zh-TW").strip()


def build_intent_protocol(reply, sid, text=""):
    return MAPPER.map(reply, sid=sid, transcript=text)


def _coerce_turn_reply(answer: Any) -> TurnReply:
    if isinstance(answer, TurnReply):
        return answer
    if isinstance(answer, dict):
        if "speak_text" in answer and "commands" in answer and "session" in answer:
            return TurnReply.from_dict(answer)
        if "text" in answer:
            return TurnReply(
                speak_text=str(answer.get("text") or ""),
                commands=[],
                session="end_session",
                domain=str(answer.get("domain") or FREEFORM_DOMAIN),
                intent=str(answer.get("intent") or FREEFORM_INTENT),
            )
    return TurnReply(
        speak_text=str(answer or ""),
        commands=[],
        session="end_session",
        domain=FREEFORM_DOMAIN,
        intent=FREEFORM_INTENT,
    )


def _is_auto_next_intent(intent_raw: str) -> bool:
    if not intent_raw or "auto_next" not in intent_raw:
        return False
    try:
        parsed = json.loads(intent_raw)
    except Exception:
        return False
    if isinstance(parsed, list):
        return any(isinstance(item, dict) and item.get("intent") == "auto_next" for item in parsed)
    if isinstance(parsed, dict):
        return parsed.get("intent") == "auto_next"
    return False


def _match_queue_nav(text: str) -> str | None:
    clean = _QUEUE_EDGE_STRIP_RX.sub("", (text or "").strip())
    if not clean:
        return None
    if _QUEUE_NEXT_RX.match(clean):
        return "next"
    if _QUEUE_PREV_RX.match(clean):
        return "previous"
    return None


def _active_ytlite_coordinator() -> Any:
    if YTLITE_COORDINATOR is not None:
        return YTLITE_COORDINATOR
    return getattr(PORTAL, "ytlite_coordinator", None) if PORTAL is not None else None


def _queue_nav_reply(device_id: str, action: str) -> TurnReply | None:
    if MEDIA_QUEUE is None or not MEDIA_QUEUE.has_active_queue(device_id):
        return None
    coord = _active_ytlite_coordinator()
    pub_base = YTLITE_PUBLIC_BASE_URL
    announce_title = True
    if coord is not None:
        pol = coord.evaluate_device_policy(device_id, for_auto_next=False)
        if not pol.is_permitted:
            coord.record_denial(pol.denial_reason or "disabled")
            return TurnReply(
                speak_text=pol.refusal_text or "抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。",
                commands=[],
                session="end_session",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )
        pub_base = pol.public_base_url or pub_base
        announce_title = bool(pol.announce_track_title)
    if action == "next":
        res = MEDIA_QUEUE.next_track(device_id)
        if res is None:
            return TurnReply(
                speak_text="已經是最後一首了",
                commands=[],
                session="end_session",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )
    elif action == "previous":
        res = MEDIA_QUEUE.prev_track(device_id)
        if res is None:
            return TurnReply(
                speak_text="已經是第一首了",
                commands=[],
                session="end_session",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )
    else:
        return None
    track, token, has_next = res
    spoken = f"為您播放{track.title}" if announce_title else "為您播放音樂"
    return TurnReply(
        speak_text=spoken,
        commands=[],
        session="end_session",
        audio_url=f"{pub_base}/ainirobot/yt/{token}.m4a",
        domain="music",
        intent="play_audio",
        has_next=has_next,
    )


def dispatch_turn(
    *,
    sid: str,
    source: str,
    text: str | None = None,
    business_intent: str | None = None,
    stt_provider: str = "",
    audio_ms: int = 0,
    elapsed_ms: int = 0,
    deadline_ms: int | None = None,
    device_id: str | None = None,
    stt_ms: int = 0,
    intent_raw: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one turn through BaseAgent + TurnStore + ConversationManager + ReplyMapper."""
    eff_device_id = (device_id or DEVICE_ID).strip() or DEVICE_ID
    if business_intent:
        if PORTAL is not None:
            try:
                PORTAL.record_business_heartbeat(device_id=eff_device_id)
            except Exception:
                pass
        if AGENT is not None:
            reply = AGENT.handle_business(business_intent)
            if reply is None:
                reply = TurnReply(speak_text="", commands=[], session="end_session")
            mapped = MAPPER.map_with_meta(reply, sid=sid, transcript="")
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": None,
                "turn_status": "business",
                "agent_adapter": AGENT.name,
            }
            return mapped.intent_protocol, meta
        if HOOK is not None:
            raw_reply = HOOK.handle(utterance(sid, source, None, business_intent))
            mapped = MAPPER.map_with_meta(raw_reply, sid=sid, transcript="")
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": None,
                "turn_status": "business",
                "agent_adapter": "legacy_hook",
            }
            return mapped.intent_protocol, meta
        raise AgentError("not_initialized", "neither AGENT nor HOOK is configured")

    clean_text = text or ""
    if not clean_text.strip() and _is_auto_next_intent(intent_raw) and MEDIA_QUEUE is not None:
        coord = _active_ytlite_coordinator()
        pub_base = YTLITE_PUBLIC_BASE_URL
        announce_title = True
        auto_permitted = True
        if coord is not None:
            pol = coord.evaluate_device_policy(eff_device_id, for_auto_next=True)
            pub_base = pol.public_base_url or pub_base
            announce_title = bool(pol.announce_track_title)
            if not pol.is_permitted:
                auto_permitted = False
                coord.record_denial(pol.denial_reason or "disabled")
        nxt = MEDIA_QUEUE.next_track(eff_device_id) if auto_permitted else None
        if nxt is not None:
            track, token, has_next = nxt
            spoken = f"為您播放{track.title}" if announce_title else "為您播放音樂"
            auto_reply = TurnReply(
                speak_text=spoken,
                commands=[],
                session="end_session",
                audio_url=f"{pub_base}/ainirobot/yt/{token}.m4a",
                domain="music",
                intent="play_audio",
                has_next=has_next,
            )
        else:
            auto_reply = TurnReply(speak_text="", commands=[], session="end_session")
        mapped = MAPPER.map_with_meta(auto_reply, sid=sid, transcript="")
        meta = {
            "reply_kind": mapped.reply_kind,
            "command_intent": mapped.command_intent,
            "dropped_commands": list(mapped.dropped_commands),
            "turn_id": None,
            "turn_status": "auto_next",
            "agent_adapter": "media_queue",
        }
        return mapped.intent_protocol, meta

    nav_action = _match_queue_nav(clean_text)
    if nav_action is not None:
        nav_reply = _queue_nav_reply(eff_device_id, nav_action)
        if nav_reply is not None:
            mapped = MAPPER.map_with_meta(nav_reply, sid=sid, transcript=clean_text)
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": None,
                "turn_status": "media_queue",
                "agent_adapter": "media_queue",
            }
            return mapped.intent_protocol, meta

    t_turn_start = time.monotonic()
    if PORTAL is not None and is_pairing_utterance(clean_text):
        PORTAL.registry.register_or_touch(eff_device_id, touch_turn=False)
        try:
            issue_res = PORTAL.pairing.issue_voice_code(eff_device_id)
            spoken = issue_res.spoken_text
        except PortalRateLimitError:
            spoken = "配對碼請求太頻繁，請稍後再試。"
        PORTAL.telemetry.record_heartbeat(devid=eff_device_id)
        pair_reply = TurnReply(
            speak_text=spoken,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )
        mapped = MAPPER.map_with_meta(pair_reply, sid=sid, transcript=clean_text)
        meta = {
            "reply_kind": mapped.reply_kind,
            "command_intent": mapped.command_intent,
            "dropped_commands": list(mapped.dropped_commands),
            "turn_id": None,
            "turn_status": "portal_pairing",
            "agent_adapter": "portal_pairing",
        }
        return mapped.intent_protocol, meta

    policy = PORTAL.before_turn(device_id=eff_device_id, sid=sid) if PORTAL is not None else None

    def _record_portal_ok(mapped_res: Any, tid: str | None, cmds: list[Any] | None = None) -> None:
        if PORTAL is None or policy is None:
            return
        llm_ms = int(round(max(0.0, (time.monotonic() - t_turn_start) * 1000.0)))
        ans = (mapped_res.intent_protocol.get("answer") or {}) if isinstance(mapped_res.intent_protocol, dict) else {}
        reply_txt = str(ans.get("text") or "")
        dom = str((mapped_res.intent_protocol or {}).get("domain") or "")
        intent_name = str((mapped_res.intent_protocol or {}).get("intent") or "")
        PORTAL.record_turn_result(
            policy=policy,
            turn_id=tid,
            sid=sid,
            transcript=clean_text,
            reply_text=reply_txt,
            domain=dom,
            intent=intent_name,
            tool_calls=[c.to_dict() if hasattr(c, "to_dict") else c for c in (cmds or [])],
            stt_ms=max(0, int(stt_ms)),
            llm_ms=llm_ms,
            tts_ms=0,
            total_ms=max(0, int(stt_ms)) + llm_ms,
            is_error=False,
        )

    def _record_portal_err(exc: AgentError, tid: str | None) -> None:
        if PORTAL is None or policy is None:
            return
        llm_ms = int(round(max(0.0, (time.monotonic() - t_turn_start) * 1000.0)))
        PORTAL.record_turn_result(
            policy=policy,
            turn_id=tid,
            sid=sid,
            transcript=clean_text,
            reply_text="",
            stt_ms=max(0, int(stt_ms)),
            llm_ms=llm_ms,
            tts_ms=0,
            total_ms=max(0, int(stt_ms)) + llm_ms,
            is_error=True,
            error_code=exc.code,
        )

    # A5 Step 1: Deterministic Zero-AI local rules ALWAYS execute BEFORE cloud LLM quota check.
    local_reply = (
        try_zero_ai_turn(clean_text, device_id=eff_device_id, policy=policy, portal=PORTAL)
        if PORTAL is not None
        else None
    )
    if local_reply is not None:
        mapped = MAPPER.map_with_meta(local_reply, sid=sid, transcript=clean_text)
        _record_portal_ok(mapped, None, local_reply.commands)
        meta = {
            "reply_kind": mapped.reply_kind,
            "command_intent": mapped.command_intent,
            "dropped_commands": list(mapped.dropped_commands),
            "turn_id": None,
            "turn_status": "local_handled",
            "agent_adapter": "zero_ai_rules",
        }
        return mapped.intent_protocol, meta

    llm_target = None
    if PORTAL is not None and clean_text.strip():
        try:
            llm_target = PORTAL.resolve_llm_execution(eff_device_id, policy=policy)
            if getattr(llm_target, "mode", "") == "none":
                raise PortalQuotaError(
                    "QUOTA_BYOK_REQUIRED",
                    "本音箱目前為純本機模式，請先到管理後台設定並綁定 API 金鑰 / 憑證槽位。",
                    http_status=402,
                )
        except PortalQuotaError as qexc:
            llm_ms = int(round(max(0.0, (time.monotonic() - t_turn_start) * 1000.0)))
            if policy is not None:
                PORTAL.record_turn_result(
                    policy=policy,
                    turn_id=None,
                    sid=sid,
                    transcript=clean_text,
                    reply_text=qexc.message,
                    domain=FREEFORM_DOMAIN,
                    intent=FREEFORM_INTENT,
                    stt_ms=max(0, int(stt_ms)),
                    llm_ms=llm_ms,
                    tts_ms=0,
                    total_ms=max(0, int(stt_ms)) + llm_ms,
                    is_error=True,
                    error_code=qexc.code,
                )
            quota_reply = TurnReply(
                speak_text=qexc.message,
                commands=[],
                session="end_session",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )
            mapped = MAPPER.map_with_meta(quota_reply, sid=sid, transcript=clean_text)
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": None,
                "turn_status": "quota_denied",
                "error_code": qexc.code,
                "agent_adapter": "portal_quota",
            }
            return mapped.intent_protocol, meta

    if AGENT is not None:
        store = TURN_STORE or _FALLBACK_TURN_STORE
        conv = CONVERSATION
        if conv is not None and is_replay_trigger(clean_text, conv.replay_triggers):
            outcome = conv.consume_late_reply(
                eff_device_id,
                sid or None,
                user_text=clean_text,
            )
            replay_reply = _coerce_turn_reply(outcome.answer)
            mapped = MAPPER.map_with_meta(replay_reply, sid=sid, transcript=clean_text)
            _record_portal_ok(mapped, outcome.turn_id, replay_reply.commands)
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": outcome.turn_id,
                "turn_status": outcome.status,
                "agent_adapter": AGENT.name,
                "agent_deadline": False,
                "replayed": outcome.replayed,
            }
            return mapped.intent_protocol, meta

        history = conv.get_context_history(eff_device_id) if conv is not None else []
        if policy is not None:
            max_h = getattr(policy, "max_history_turns", None)
            if isinstance(max_h, int) and max_h >= 0:
                history = [] if max_h == 0 else history[-(max_h * 2) :]
        eff_locale = str(getattr(policy, "locale", "") or "").strip() or DEVICE_LOCALE
        if deadline_ms is not None:
            eff_deadline_ms = int(deadline_ms)
        elif conv is not None:
            eff_deadline_ms = conv.compute_deadline_ms(elapsed_ms=elapsed_ms)
        else:
            eff_deadline_ms = AGENT_DEADLINE_MS

        turn_req = TurnRequest.new(
            text=clean_text,
            session_id=sid,
            device_id=eff_device_id,
            locale=eff_locale,
            stt_provider=stt_provider,
            audio_ms=audio_ms,
            deadline_ms=eff_deadline_ms,
            history=history,
        )
        if policy is not None:
            setattr(turn_req, "_runtime_policy", policy)
        if llm_target is not None:
            setattr(turn_req, "_llm_execution_target", llm_target)
        turn_id = AGENT.submit(turn_req, store)

        if conv is not None:
            capture_wait_s = max(1.0, conv.late_capture_timeout_s + 5.0)

            def _await_agent() -> TurnReply:
                rec = store.await_reply(turn_id, timeout_s=capture_wait_s)
                if rec is None:
                    raise AgentError("turn_missing", f"turn {turn_id} disappeared", adapter=AGENT.name)
                if rec.status == "failed":
                    raise AgentError("turn_failed", rec.error or "agent execution failed", adapter=AGENT.name)
                if rec.reply is None:
                    raise AgentError("turn_incomplete", f"turn {turn_id} ended without reply", adapter=AGENT.name)
                return rec.reply

            try:
                outcome = conv.execute_turn(
                    device_id=eff_device_id,
                    user_text=clean_text,
                    handler=_await_agent,
                    session_id=sid,
                    turn_id=turn_id,
                    elapsed_ms=elapsed_ms,
                    deadline_ms=eff_deadline_ms,
                )
            except AgentError as exc:
                _record_portal_err(exc, turn_id)
                raise
            if outcome.status == "deadline_filler":
                store.mark_timed_out(turn_id)
                hold_reply = TurnReply(
                    speak_text=str(outcome.answer),
                    commands=[],
                    session="continue",
                    domain=FREEFORM_DOMAIN,
                    intent=FREEFORM_INTENT,
                )
                mapped = MAPPER.map_with_meta(hold_reply, sid=sid, transcript=clean_text)
                _record_portal_ok(mapped, turn_id, hold_reply.commands)
                meta = {
                    "reply_kind": mapped.reply_kind,
                    "command_intent": mapped.command_intent,
                    "dropped_commands": list(mapped.dropped_commands),
                    "turn_id": turn_id,
                    "turn_status": "timed_out",
                    "agent_adapter": AGENT.name,
                    "agent_deadline": True,
                    "replayed": False,
                    "deadline_ms": outcome.deadline_ms,
                }
                return mapped.intent_protocol, meta
            final_reply = _coerce_turn_reply(outcome.answer)
            mapped = MAPPER.map_with_meta(final_reply, sid=sid, transcript=clean_text)
            _record_portal_ok(mapped, turn_id, final_reply.commands)
            if mapped.dropped_commands:
                http1.LOG.write(
                    {
                        "kind": "dropped_command",
                        "role": "mapper",
                        "turn_id": turn_id,
                        "dropped": list(mapped.dropped_commands),
                    }
                )
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": turn_id,
                "turn_status": "completed",
                "agent_adapter": AGENT.name,
                "agent_deadline": False,
                "replayed": False,
                "deadline_ms": outcome.deadline_ms,
            }
            return mapped.intent_protocol, meta

        rec = store.await_reply(turn_id, timeout_s=max(0.05, eff_deadline_ms / 1000.0))
        if rec is None:
            exc = AgentError("turn_missing", f"turn {turn_id} disappeared", adapter=AGENT.name)
            _record_portal_err(exc, turn_id)
            raise exc
        if rec.status == "failed":
            exc = AgentError("turn_failed", rec.error or "agent execution failed", adapter=AGENT.name)
            _record_portal_err(exc, turn_id)
            raise exc
        if rec.status == "pending" or rec.reply is None:
            store.mark_timed_out(turn_id)
            hold_reply = TurnReply(
                speak_text=HOLD_LINE_TEXT,
                commands=[],
                session="continue",
                domain=FREEFORM_DOMAIN,
                intent=FREEFORM_INTENT,
            )
            mapped = MAPPER.map_with_meta(hold_reply, sid=sid, transcript=clean_text)
            _record_portal_ok(mapped, turn_id, hold_reply.commands)
            meta = {
                "reply_kind": mapped.reply_kind,
                "command_intent": mapped.command_intent,
                "dropped_commands": list(mapped.dropped_commands),
                "turn_id": turn_id,
                "turn_status": "timed_out",
                "agent_adapter": AGENT.name,
                "agent_deadline": True,
                "replayed": False,
            }
            return mapped.intent_protocol, meta

        mapped = MAPPER.map_with_meta(rec.reply, sid=sid, transcript=clean_text)
        _record_portal_ok(mapped, turn_id, rec.reply.commands)
        if mapped.dropped_commands:
            http1.LOG.write(
                {
                    "kind": "dropped_command",
                    "role": "mapper",
                    "turn_id": turn_id,
                    "dropped": list(mapped.dropped_commands),
                }
            )
        meta = {
            "reply_kind": mapped.reply_kind,
            "command_intent": mapped.command_intent,
            "dropped_commands": list(mapped.dropped_commands),
            "turn_id": turn_id,
            "turn_status": "completed",
            "agent_adapter": AGENT.name,
            "agent_deadline": False,
            "replayed": False,
        }
        return mapped.intent_protocol, meta

    if HOOK is not None:
        raw_reply = HOOK.handle(utterance(sid, source, clean_text, None))
        mapped = MAPPER.map_with_meta(raw_reply, sid=sid, transcript=clean_text)
        _record_portal_ok(mapped, None, None)
        meta = {
            "reply_kind": mapped.reply_kind,
            "command_intent": mapped.command_intent,
            "dropped_commands": list(mapped.dropped_commands),
            "turn_id": None,
            "turn_status": "legacy_hook",
            "agent_adapter": "legacy_hook",
        }
        return mapped.intent_protocol, meta

    raise AgentError("not_initialized", "neither AGENT nor HOOK is configured")


def business_label(text, intent_raw):
    """BizSpeaker.<method> when `text` is a method label; else None (user utterance)."""
    dom = None
    try:
        arr = json.loads(intent_raw) if intent_raw else None
        s = json.dumps(arr, ensure_ascii=False)
        m = re.search(r"\b(Biz[A-Za-z]+|DoNotDisturb|OpenPlatform|Voiceprint)\b", s)
        dom = m.group(1) if m else None
    except Exception:
        arr = None
    if text and LABEL_RX.match(text) and text != "no_TTS":
        return "%s.%s" % (dom or "BizSpeaker", text)
    if dom:
        return dom + ".*"
    return None


@route("front", "POST", r"/intent/invoke")
def intent_invoke(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    f = req.form
    sid, text, intent_raw = f.get("sid", ""), f.get("text", ""), f.get("intent", "")
    devid = extract_device_id(form=f, default_id=DEVICE_ID)
    bi = business_label(text, intent_raw)
    if bi == "BizSpeaker.pushServiceRegister" or (text or "").strip() == "pushServiceRegister":
        return stubs.handle_push_service_register(req)
    req.note.update(
        sign_present=bool(f.get("sign")),
        business_intent=bi,
        transcript_len=0 if bi else len(text),
        text_len=len(text),
        intent_shape=_intent_shape(intent_raw),
    )
    try:
        ip, meta = dispatch_turn(
            sid=sid,
            source="invoke",
            text=None if bi else text,
            business_intent=bi,
            device_id=devid,
            intent_raw=intent_raw,
        )
    except AgentError as exc:
        req.note["reply_kind"] = "agent_error"
        req.note["agent_error"] = exc.code
        http1.LOG.write(
            {
                "kind": "provider_error",
                "role": "agent",
                "provider": exc.adapter or "unknown",
                "code": exc.code,
                "detail": exc.message[:160],
            }
        )
        return json_resp({"code": "500", "sid": sid, "error": exc.code, "desc": str(exc)}, 500)
    req.note["reply_kind"] = meta["reply_kind"]
    req.note["command_intent"] = meta["command_intent"]
    req.note["turn_id"] = meta["turn_id"]
    req.note["turn_status"] = meta["turn_status"]
    req.note["agent_adapter"] = meta["agent_adapter"]
    return json_resp(ip)


def _intent_shape(raw):
    try:
        return shape(json.loads(raw))
    except Exception:
        return None


@route("front", "GET", r"/.*")
def front_get(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    return json_resp({"code": "404", "desc": "replica: no route"}, 404)


@route("front", "POST", r"/.*")
def front_post(req):
    if "xiaobaoapispeaker" in req.host:
        return stubs.speaker_api(req)
    return json_resp({"code": "200", "sid": req.form.get("sid", "")})
