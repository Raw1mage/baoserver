"""NLU core facade: /intent/invoke on jp-ovs, speaker API on jp-xiaobaoapispeaker (A22)."""
from __future__ import annotations

import json
import re
import sys
from typing import Any

from baoserver.core.conversation import ConversationManager, DEFAULT_FILLER_TEXT
from baoserver.core.mapper import DEFAULT_MAPPER, ReplyMapper
from baoserver.core.media_queue import MediaQueueManager
from baoserver.core.rules import parse_device_command, parse_volume_command
from baoserver.core.turns import TurnStore
from baoserver.edge import http1, stubs
from baoserver.edge.http1 import json_resp, route, shape
from baoserver.edge.nlu_dispatch import dispatch_turn_with_state
from baoserver.edge.nlu_transport import (
    _extract_transport_intent,
    _is_auto_next_intent,
    _match_queue_nav,
    active_ytlite_coordinator as _active_ytlite_coordinator,
    queue_nav_reply as _queue_nav_reply,
)
from baoserver.edge.ports import extract_device_id, is_agent_error, is_pairing_utterance

HOOK = None  # legacy RuleTableHook / AgentHookBridge (set by baoserver.main)
AGENT: Any = None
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

LABEL_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
_BIZ_DOMAIN_RX = re.compile(r"\b(Biz[A-Za-z]+|DoNotDisturb|OpenPlatform|Voiceprint)\b")
_BIZ_FULL_INTENT_RX = re.compile(r"^(Biz[A-Za-z]+|DoNotDisturb|OpenPlatform|Voiceprint)\.([A-Za-z_][A-Za-z0-9_]{0,64})$")


class AgentHookBridge:
    """Legacy HOOK-compatible facade routing through nlu.dispatch_turn (for h2tts /healthz)."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent
        if hasattr(agent, "t"):
            self.t = agent.t

    def handle(self, utt: dict[str, Any]) -> dict[str, Any]:
        bi = utt.get("business_intent")
        ip, meta = nlu_dispatch_with_reply(
            sid=str(utt.get("sid") or ""),
            source=str(utt.get("source") or "invoke"),
            text=None if bi else (utt.get("text") or ""),
            business_intent=bi,
        )
        del ip
        return meta


def nlu_dispatch_with_reply(
    *, sid: str, source: str, text: str | None = None, business_intent: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ip, meta = dispatch_turn(sid=sid, source=source, text=text, business_intent=business_intent)
    ans, dom, intent = ip.get("answer") or {}, ip.get("domain") or "", ip.get("intent") or ""
    rkind = meta.get("reply_kind") or "none"
    if rkind == "command":
        legacy = {"kind": "command", "domain": dom, "intent": intent, "slots": ip.get("slots") or {}, "text": ans.get("text") or ""}
    elif rkind == "play":
        legacy = {"kind": "play", "audio_url": ans.get("audio") or "", "text": ans.get("text") or "", "domain": dom, "intent": intent}
    elif rkind == "speak":
        legacy = {"kind": "speak", "domain": dom, "intent": intent, "text": ans.get("text") or ""}
    else:
        legacy = {"kind": "none"}
    return ip, legacy


def configure(
    *, agent: Any = None, turn_store: TurnStore | None = None, conversation: ConversationManager | None = None,
    mapper: ReplyMapper | None = None, hook: Any = None, deadline_ms: int | None = None,
    device_id: str = "bao-01", locale: str = "zh-TW", portal: Any = None,
    media_queue: MediaQueueManager | None = None, ytlite_public_base_url: str = "http://192.168.50.12",
    ytlite_coordinator: Any = None,
) -> None:
    global HOOK, AGENT, TURN_STORE, CONVERSATION, MAPPER, AGENT_DEADLINE_MS, DEVICE_ID, DEVICE_LOCALE, PORTAL
    global MEDIA_QUEUE, YTLITE_PUBLIC_BASE_URL, YTLITE_COORDINATOR
    AGENT, TURN_STORE, CONVERSATION = agent, turn_store, conversation
    MAPPER, PORTAL, MEDIA_QUEUE = mapper or DEFAULT_MAPPER, portal, media_queue
    YTLITE_PUBLIC_BASE_URL = (ytlite_public_base_url or "http://192.168.50.12").strip().rstrip("/")
    YTLITE_COORDINATOR = ytlite_coordinator or getattr(portal, "ytlite_coordinator", None)
    HOOK = hook if hook is not None else (AgentHookBridge(agent) if agent is not None else None)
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


def dispatch_turn(
    *, sid: str, source: str, text: str | None = None, business_intent: str | None = None,
    stt_provider: str = "", audio_ms: int = 0, elapsed_ms: int = 0, deadline_ms: int | None = None,
    device_id: str | None = None, stt_ms: int = 0, intent_raw: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    return dispatch_turn_with_state(
        sys.modules[__name__], sid=sid, source=source, text=text, business_intent=business_intent,
        stt_provider=stt_provider, audio_ms=audio_ms, elapsed_ms=elapsed_ms, deadline_ms=deadline_ms,
        device_id=device_id, stt_ms=stt_ms, intent_raw=intent_raw,
    )


def business_label(text, intent_raw):
    """Extract `<Domain>.<method>` for business notifications, or None for user utterances."""
    dom, exact_bi = None, None
    try:
        arr = json.loads(intent_raw) if (isinstance(intent_raw, str) and intent_raw) else (intent_raw if isinstance(intent_raw, (list, dict)) else None)
        if arr is not None:
            items = arr if isinstance(arr, list) else ([arr] if isinstance(arr, dict) else [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_int = str(item.get("intent") or "").strip()
                raw_dom = str(item.get("domain") or item.get("english_domain") or "").strip()
                if m_full := _BIZ_FULL_INTENT_RX.match(raw_int):
                    dom, exact_bi = m_full.group(1), raw_int
                    break
                if raw_dom and _BIZ_DOMAIN_RX.fullmatch(raw_dom) and raw_int and LABEL_RX.match(raw_int) and raw_int != "no_TTS":
                    dom, exact_bi = raw_dom, f"{raw_dom}.{raw_int}"
                    break
            if dom is None:
                m = _BIZ_DOMAIN_RX.search(json.dumps(arr, ensure_ascii=False))
                dom = m.group(1) if m else None
    except Exception:
        pass
    if text and LABEL_RX.match(text) and text != "no_TTS":
        return f"{dom or 'BizSpeaker'}.{text}"
    if exact_bi:
        return exact_bi
    return (dom + ".*") if dom else None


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
        sign_present=bool(f.get("sign")), business_intent=bi,
        transcript_len=0 if bi else len(text), text_len=len(text), intent_shape=_intent_shape(intent_raw),
    )
    try:
        ip, meta = dispatch_turn(sid=sid, source="invoke", text=None if bi else text, business_intent=bi, device_id=devid, intent_raw=intent_raw)
    except Exception as exc:
        if not is_agent_error(exc):
            raise
        code, adapter, msg = getattr(exc, "code", "agent_error"), getattr(exc, "adapter", "") or "unknown", getattr(exc, "message", str(exc))
        req.note["reply_kind"], req.note["agent_error"] = "agent_error", code
        http1.LOG.write({"kind": "provider_error", "role": "agent", "provider": adapter, "code": code, "detail": msg[:160]})
        return json_resp({"code": "500", "sid": sid, "error": code, "desc": str(exc)}, 500)
    req.note["reply_kind"], req.note["command_intent"] = meta["reply_kind"], meta["command_intent"]
    req.note["turn_id"], req.note["turn_status"], req.note["agent_adapter"] = meta["turn_id"], meta["turn_status"], meta["agent_adapter"]
    return json_resp(ip)


def _intent_shape(raw):
    try:
        return shape(json.loads(raw))
    except Exception:
        return None


@route("front", "GET", r"/.*")
def front_get(req):
    return stubs.speaker_api(req) if "xiaobaoapispeaker" in req.host else json_resp({"code": "404", "desc": "replica: no route"}, 404)


@route("front", "POST", r"/.*")
def front_post(req):
    return stubs.speaker_api(req) if "xiaobaoapispeaker" in req.host else json_resp({"code": "200", "sid": req.form.get("sid", "")})
