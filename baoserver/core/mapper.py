"""Reply mapper: frozen AgentReply -> Baobao IntentProtocol wire JSON (design §5.1, §7, D-5)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from baoserver.core.turns import CommandAction, TurnReply


class MapperError(ValueError):
    """Raised when an AgentReply cannot be mapped to a valid IntentProtocol."""


# Design §5.1 + W1a carrier table (docs/reverse-engineering/nlu-intent-dispatch.md §7).
# Domain MUST be "general_command" (outside h.java:124-128 exclusion list bluetooth/eq_skill/smart_home).
COMMAND_INTENTS: dict[str, str] = {
    "volume_set": "set_command",
    "volume_up": "up_command",
    "volume_down": "down_command",
    "volume_max": "max_command",
    "volume_min": "min_command",
    "mute": "mute",
    "unmute": "unmute",
    "ask_volume": "ask_volume",
    "bt_open": "open_command",
    "bt_close": "close_command",
    "bt_connect": "connect_command",
    "play": "play",
    "pause": "pause",
    "stop": "stop",
    "next": "next",
    "previous": "previous",
}

EXTENDED_COMMAND_SPECS: dict[str, tuple[str, str]] = {
    "bt_switch": ("general_command", "switch_command"),
    "bt_play": ("general_command", "play_bluetooth"),
    "set_play_mode": ("general_command", "set_play_mode"),
    "what_are_playing": ("general_command", "what_are_playing"),
    "power_off": ("general_command", "power_off"),
    "go_to_sleep": ("general_command", "go_to_sleep"),
    "alarm_set": ("alarm", "set"),
    "alarm_cancel": ("alarm", "cancel"),
    "alarm_list": ("alarm", "list"),
    "timer_set": ("countdown", "set"),
    "timer_cancel": ("countdown", "cancel"),
    "timer_get": ("countdown", "get_timer_time"),
    "reminder_set": ("reminder", "set"),
}

INTENT_TO_COMMAND: dict[str, str] = {v: k for k, v in COMMAND_INTENTS.items()}
_DOMAIN_INTENT_TO_COMMAND: dict[tuple[str, str], str] = {
    **{("general_command", v): k for k, v in COMMAND_INTENTS.items()},
    **{dom_int: k for k, dom_int in EXTENDED_COMMAND_SPECS.items()},
}

FREEFORM_DOMAIN = "chat"
FREEFORM_INTENT = "chat_reply"
DEVICE_COMMAND_DOMAIN = "general_command"

# Stage 1 continuous dialog uses the stock APK QuerySession 10s window (is_middle_result=1, is_timeout=1).
# Stage 2 APK mods can override timeout_flag (e.g. 60) via this constant/helper without refactoring callers.
DEFAULT_OPEN_MIC_MIDDLE_RESULT = 1
DEFAULT_OPEN_MIC_TIMEOUT_FLAG = 1
_SESSION_END_COMMAND_INTENTS = frozenset({"pause", "stop", "power_off", "go_to_sleep"})


def apply_open_mic_protocol_flags(
    ip: dict[str, Any],
    *,
    session: str,
    reply_kind: str,
    timeout_flag: int = DEFAULT_OPEN_MIC_TIMEOUT_FLAG,
) -> bool:
    """Attach QuerySession open-mic flags strictly for spoken answer.type=='T' replies with session=='continue'."""
    if session != "continue" or reply_kind == "play":
        return False
    if reply_kind == "command" and str(ip.get("intent") or "") in _SESSION_END_COMMAND_INTENTS:
        return False
    ans = ip.get("answer")
    if not isinstance(ans, dict):
        return False
    if str(ans.get("type") or "").strip().upper() != "T":
        return False
    text = str(ans.get("text") or "")
    if not text.strip():
        return False
    # Guard against APK ContentPlayHelper.e() regex `(购买)*(确认)` hijacking QuerySession into Voiceprint.
    if "确认" in text:
        ans["text"] = text.replace("确认", "確認")
    ip["is_middle_result"] = DEFAULT_OPEN_MIC_MIDDLE_RESULT
    ip["is_timeout"] = int(timeout_flag)
    return True


@dataclass(frozen=True)
class MappedProtocol:
    intent_protocol: dict[str, Any]
    reply_kind: str
    command_intent: str | None = None
    dropped_commands: tuple[str, ...] = ()


def _volume_slots(val: int) -> dict[str, Any]:
    sval = str(val)
    return {"command_value": [{"slot_type": "number", "text": sval, "value": sval}]}


def command_to_carrier(cmd: CommandAction) -> tuple[str, str, dict[str, Any]]:
    """Map one CommandAction to (domain, intent, slots)."""
    if cmd.name in EXTENDED_COMMAND_SPECS:
        domain, intent = EXTENDED_COMMAND_SPECS[cmd.name]
        return domain, intent, dict(getattr(cmd, "params", None) or {})
    if cmd.name not in COMMAND_INTENTS:
        raise MapperError(f"unsupported command name: {cmd.name!r}")
    intent = COMMAND_INTENTS[cmd.name]
    domain = DEVICE_COMMAND_DOMAIN

    if cmd.name == "volume_set":
        if cmd.value is None or not (0 <= cmd.value <= 10):
            raise MapperError(f"volume_set requires integer value 0..10, got {cmd.value!r}")
        return domain, intent, _volume_slots(cmd.value)

    if cmd.name in ("volume_up", "volume_down"):
        if cmd.value is not None:
            if not (1 <= cmd.value <= 10):
                raise MapperError(f"{cmd.name} step value must be 1..10, got {cmd.value!r}")
            return domain, intent, _volume_slots(cmd.value)
        return domain, intent, {}

    if cmd.value is not None:
        raise MapperError(f"{cmd.name} does not accept value={cmd.value!r}")
    return domain, intent, {}


def legacy_dict_to_turn_reply(reply: dict[str, Any]) -> TurnReply:
    """Convert a legacy replica/RuleTableHook reply dict into a frozen TurnReply."""
    kind = str(reply.get("kind") or "none")
    text = str(reply.get("text") or "")
    dom = str(reply.get("domain") or "")
    intent = str(reply.get("intent") or "")
    if kind == "command":
        cmd_name = _DOMAIN_INTENT_TO_COMMAND.get((dom or DEVICE_COMMAND_DOMAIN, intent)) or INTENT_TO_COMMAND.get(intent)
        if not cmd_name:
            raise MapperError(f"unknown legacy command intent: {dom}/{intent!r}")
        slots = reply.get("slots") or {}
        val: int | None = None
        cmd_vals = slots.get("command_value") if isinstance(slots, dict) else None
        if isinstance(cmd_vals, list) and cmd_vals:
            raw_v = (cmd_vals[0] or {}).get("value")
            if raw_v is not None and str(raw_v).strip() != "":
                try:
                    val = int(str(raw_v).strip())
                except ValueError as e:
                    raise MapperError(f"non-integer command_value: {raw_v!r}") from e
        extra_params = dict(slots) if (isinstance(slots, dict) and cmd_name not in ("volume_set", "volume_up", "volume_down")) else {}
        return TurnReply(
            speak_text=text,
            commands=[CommandAction(name=cmd_name, value=val, params=extra_params)],
            session="end_session",
            domain=dom or DEVICE_COMMAND_DOMAIN,
            intent=intent,
        )
    if kind == "play":
        return TurnReply(
            speak_text=text,
            commands=[],
            session="end_session",
            audio_url=reply.get("audio_url"),
            domain=dom or "music",
            intent=intent.strip() or "play_audio",
            has_next=bool(reply.get("has_next", False)),
        )
    if kind == "speak":
        return TurnReply(
            speak_text=text,
            commands=[],
            session="end_session",
            domain=dom or FREEFORM_DOMAIN,
            intent=intent or FREEFORM_INTENT,
        )
    return TurnReply(
        speak_text="",
        commands=[],
        session="end_session",
        domain=dom,
        intent=intent,
    )


class ReplyMapper:
    """Stateless mapper from frozen TurnReply -> Baobao IntentProtocol JSON."""

    def map_with_meta(
        self,
        reply: TurnReply | dict[str, Any],
        *,
        sid: str,
        transcript: str = "",
    ) -> MappedProtocol:
        if isinstance(reply, dict):
            if "speak_text" in reply and "commands" in reply and "session" in reply:
                tr = TurnReply.from_dict(reply)
            else:
                tr = legacy_dict_to_turn_reply(reply)
        elif isinstance(reply, TurnReply):
            tr = reply
        else:
            raise MapperError(f"expected TurnReply or dict, got {type(reply).__name__}")

        ip: dict[str, Any] = {
            "code": "200",
            "sid": sid or "",
            "text": transcript or "",
        }

        if tr.commands:
            primary = tr.commands[0]
            dropped = tuple(c.name for c in tr.commands[1:])
            dom, intent, slots = command_to_carrier(primary)
            ip["english_domain"] = dom
            ip["domain"] = dom
            ip["intent"] = intent
            ip["slots"] = slots
            ip["answer"] = {"type": "T", "text": tr.speak_text}
            apply_open_mic_protocol_flags(ip, session=tr.session, reply_kind="command")
            return MappedProtocol(
                intent_protocol=ip,
                reply_kind="command",
                command_intent=intent,
                dropped_commands=dropped,
            )

        if tr.audio_url:
            dom = (tr.domain or "").strip() or "music"
            intent = (tr.intent or "").strip() or "play_audio"
            ip["english_domain"] = dom
            ip["domain"] = dom
            ip["intent"] = intent
            answer_type = "TA" if (tr.speak_text or "").strip() else "A"
            ip["answer"] = {
                "type": answer_type,
                "audio": tr.audio_url,
                "text": tr.speak_text,
                "needHistoryReport": False,
            }
            if tr.has_next:
                ip["data"] = {"next": True}
            return MappedProtocol(intent_protocol=ip, reply_kind="play")

        if tr.speak_text:
            dom = tr.domain or FREEFORM_DOMAIN
            intent = tr.intent or FREEFORM_INTENT
            ip["english_domain"] = dom
            ip["domain"] = dom
            ip["intent"] = intent
            ip["answer"] = {"type": "T", "text": tr.speak_text}
            apply_open_mic_protocol_flags(ip, session=tr.session, reply_kind="speak")
            return MappedProtocol(intent_protocol=ip, reply_kind="speak")

        if tr.domain:
            ip["english_domain"] = tr.domain
            ip["domain"] = tr.domain
        if tr.intent:
            ip["intent"] = tr.intent
        return MappedProtocol(intent_protocol=ip, reply_kind="none")

    def map(
        self,
        reply: TurnReply | dict[str, Any],
        *,
        sid: str,
        transcript: str = "",
    ) -> dict[str, Any]:
        return self.map_with_meta(reply, sid=sid, transcript=transcript).intent_protocol


DEFAULT_MAPPER = ReplyMapper()


def turn_reply_to_legacy_dict(reply: TurnReply) -> dict[str, Any]:
    """Convert a frozen TurnReply back into a legacy dict with 'kind' for old callers (e.g. h2tts /text-asr/v1)."""
    if reply.commands:
        dom, intent, slots = command_to_carrier(reply.commands[0])
        return {
            "kind": "command",
            "domain": dom,
            "intent": intent,
            "slots": slots,
            "text": reply.speak_text,
        }
    if reply.audio_url:
        out = {
            "kind": "play",
            "audio_url": reply.audio_url,
            "text": reply.speak_text,
            "domain": (reply.domain or "").strip() or "music",
            "intent": (reply.intent or "").strip() or "play_audio",
        }
        if reply.has_next:
            out["has_next"] = True
        return out
    if reply.speak_text:
        return {
            "kind": "speak",
            "domain": reply.domain or FREEFORM_DOMAIN,
            "intent": reply.intent or FREEFORM_INTENT,
            "text": reply.speak_text,
        }
    return {"kind": "none"}


def map_reply_to_intent_protocol(
    reply: TurnReply | dict[str, Any],
    *,
    sid: str,
    transcript: str = "",
) -> dict[str, Any]:
    return DEFAULT_MAPPER.map(reply, sid=sid, transcript=transcript)
