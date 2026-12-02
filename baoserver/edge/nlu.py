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
from baoserver.core.rules import parse_device_command, parse_volume_command
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore
from baoserver.edge import http1, stubs
from baoserver.edge.http1 import json_resp, route, shape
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
HOLD_LINE_TEXT = DEFAULT_FILLER_TEXT
PROVIDER_ERROR_LINE_TEXT = "語音服務暫時有問題"
_FALLBACK_TURN_STORE = TurnStore()

LABEL_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")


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
) -> None:
    global HOOK, AGENT, TURN_STORE, CONVERSATION, MAPPER, AGENT_DEADLINE_MS, DEVICE_ID, DEVICE_LOCALE, PORTAL
    AGENT = agent
    TURN_STORE = turn_store
    CONVERSATION = conversation
    MAPPER = mapper or DEFAULT_MAPPER
    PORTAL = portal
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
    t_turn_start = time.monotonic()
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
            locale=DEVICE_LOCALE,
            stt_provider=stt_provider,
            audio_ms=audio_ms,
            deadline_ms=eff_deadline_ms,
            history=history,
        )
        if policy is not None:
            setattr(turn_req, "_runtime_policy", policy)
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
