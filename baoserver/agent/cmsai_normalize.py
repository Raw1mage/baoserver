"""CMSAI Wave 1B command normalization, reply extraction, and error parsing (A41)."""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping

from baoserver.agent.cmsai_auth import CmsaiHookError, redact_text
from baoserver.core.turns import CommandAction, TurnContractError, TurnReply, TurnStore

MAX_WAIT_MS = 15000
FORBIDDEN_OVERRIDE_FIELDS: frozenset[str] = frozenset(
    {"agent", "model", "tools", "system", "sessionID", "directory", "noReply"}
)
CANONICAL_COMMAND_KINDS: frozenset[str] = frozenset({"volume", "bluetooth", "playback"})
KNOWN_EXT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "EXT_COOKIE_FORBIDDEN", "EXT_FIELD_FORBIDDEN", "EXT_REQUEST_IN_FLIGHT",
        "EXT_TURN_CONFLICT", "EXT_QUEUE_FULL", "EXT_QUOTA_EXCEEDED", "EXT_SOURCE_UNBOUND",
        "EXT_TURN_NOT_FOUND", "EXT_AGENT_TIMEOUT", "EXT_PROVIDER_TIMEOUT", "EXT_NO_REPLY",
    }
)
_VOL_ACTION_MAP = {
    "set": "volume_set", "volume_set": "volume_set", "up": "volume_up", "volume_up": "volume_up",
    "down": "volume_down", "volume_down": "volume_down", "max": "volume_max", "volume_max": "volume_max",
    "min": "volume_min", "volume_min": "volume_min", "mute": "mute", "unmute": "unmute",
    "ask": "ask_volume", "ask_volume": "ask_volume",
}
_BT_ACTION_MAP = {
    "open": "bt_open", "bt_open": "bt_open", "close": "bt_close", "bt_close": "bt_close",
    "connect": "bt_connect", "bt_connect": "bt_connect",
}
_PB_ACTION_MAP = {
    "play": "play", "pause": "pause", "stop": "stop", "next": "next",
    "previous": "previous", "prev": "previous",
}


@dataclass(frozen=True)
class CallbackResult:
    """Structured result returned by `CmsaiHookAgent.handle_callback`."""

    status: int
    body: dict[str, Any]
    turn_id: str = ""
    kind: str = ""
    duplicate: bool = False
    late_reply: bool = False


def normalize_command_entry(cmd: Any) -> CommandAction:
    """Map either frozen CommandAction dicts or Wave 1B canonical kind commands."""
    if isinstance(cmd, CommandAction):
        return cmd
    if not isinstance(cmd, dict):
        raise TurnContractError(f"invalid command entry: {cmd!r}")
    kind = cmd.get("kind")
    if kind is None:
        return CommandAction.from_dict(cmd)
    norm_kind = str(kind).strip().lower()
    if norm_kind not in CANONICAL_COMMAND_KINDS:
        raise TurnContractError(f"unsupported command kind: {kind!r}")
    raw_action, raw_name = cmd.get("action"), cmd.get("name")
    act = str(raw_action).strip().lower() if raw_action is not None else ""
    explicit_name = str(raw_name).strip() if raw_name is not None else ""
    if norm_kind == "volume":
        val = cmd.get("value")
        if val is None and "steps" in cmd:
            val = cmd.get("steps")
        if val is None and "level" in cmd:
            val = cmd.get("level")
        action_map = _VOL_ACTION_MAP
    elif norm_kind == "bluetooth":
        val, action_map = None, _BT_ACTION_MAP
    else:
        val, action_map = None, _PB_ACTION_MAP
    target_name = action_map.get(act or explicit_name.lower())
    if not target_name:
        raise TurnContractError(f"unsupported {norm_kind} command action/name: {cmd!r}")
    if act and explicit_name and action_map.get(explicit_name.lower()) != target_name:
        raise TurnContractError(f"mismatched {norm_kind} command name {explicit_name!r} vs action {act!r}")
    return CommandAction(name=target_name, value=val)


def normalize_reply_dict(reply_dict: dict[str, Any]) -> TurnReply:
    """Validate and coerce an inbound reply dictionary to `TurnReply`."""
    if not isinstance(reply_dict, dict):
        raise TurnContractError("AgentReply must be an object")
    for req_key in ("speak_text", "commands", "session"):
        if req_key not in reply_dict:
            raise TurnContractError(f"missing required AgentReply field: {req_key}")
    raw_cmds = reply_dict["commands"]
    if not isinstance(raw_cmds, list):
        raise TurnContractError("reply.commands must be a list")
    return TurnReply(
        speak_text=reply_dict["speak_text"],
        commands=[normalize_command_entry(c) for c in raw_cmds],
        session=str(reply_dict["session"]),
        audio_url=reply_dict.get("audio_url"),
        domain=str(reply_dict.get("domain") or ""),
        intent=str(reply_dict.get("intent") or ""),
    )


def extract_reply_payload(obj: Any, *, expected_turn_id: str | None = None) -> tuple[str | None, TurnReply]:
    """Extract optional `turn_id` and normalized `TurnReply` from response wrapper."""
    if not isinstance(obj, dict):
        raise TurnContractError("response payload must be a JSON object")
    raw_tid, tid = obj.get("turn_id"), None
    if raw_tid is not None:
        if not isinstance(raw_tid, str) or not raw_tid.strip():
            raise TurnContractError("turn_id must be a non-empty string")
        tid = raw_tid.strip()
        if expected_turn_id is not None and tid != expected_turn_id:
            raise TurnContractError(f"turn_id mismatch: expected {expected_turn_id!r}, got {tid!r}")
    if "payload" in obj and isinstance(obj["payload"], dict):
        reply_dict = obj["payload"]
    elif "reply" in obj and isinstance(obj["reply"], dict):
        reply_dict = obj["reply"]
    elif all(k in obj for k in ("speak_text", "commands", "session")):
        reply_dict = obj
    else:
        raise TurnContractError("missing TurnReply object ('payload', 'reply', or direct TurnReply fields)")
    return tid, normalize_reply_dict(reply_dict)


def extract_ext_error(status: int, raw: bytes, redact: tuple[str, ...]) -> tuple[str, str]:
    """Extract Wave 1B `EXT_*` error code and safe detail from an HTTP error response."""
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = None
    ext_code, msg = "", ""
    if isinstance(parsed, dict):
        err_obj = parsed.get("error")
        if isinstance(err_obj, dict):
            ext_code = str(err_obj.get("code") or "").strip() if isinstance(err_obj.get("code"), str) else ""
            msg = str(err_obj.get("message") or "").strip() if isinstance(err_obj.get("message"), str) else ""
        elif isinstance(err_obj, str) and err_obj.strip():
            if err_obj.strip().startswith("EXT_"):
                ext_code = err_obj.strip()
            else:
                msg = err_obj.strip()
        if not ext_code and isinstance(parsed.get("code"), str):
            ext_code = parsed["code"].strip()
        if not msg and isinstance(parsed.get("message"), str):
            msg = parsed["message"].strip()
    if not ext_code:
        for known in KNOWN_EXT_ERROR_CODES:
            if known in text:
                ext_code = known
                break
    return (ext_code or f"http_{status}"), redact_text((msg or text)[:240], redact)


def validate_wait_ms(wait_ms: Any) -> int | None:
    if wait_ms is None:
        return None
    if isinstance(wait_ms, bool) or not isinstance(wait_ms, int):
        raise CmsaiHookError("invalid_config", f"wait_ms must be a non-negative integer <= {MAX_WAIT_MS}, got {wait_ms!r}")
    if wait_ms < 0 or wait_ms > MAX_WAIT_MS:
        raise CmsaiHookError("invalid_config", f"wait_ms must be within 0..{MAX_WAIT_MS}, got {wait_ms!r}")
    return wait_ms


def assert_no_forbidden_fields(payload: Mapping[str, Any]) -> None:
    found = sorted(k for k in payload.keys() if k in FORBIDDEN_OVERRIDE_FIELDS)
    if found:
        raise CmsaiHookError("EXT_FIELD_FORBIDDEN", f"request body contains forbidden override field(s): {', '.join(found)}")


def extract_known_code_prefix(text: str | None) -> str | None:
    if not text:
        return None
    for known in KNOWN_EXT_ERROR_CODES:
        if text == known or text.startswith(f"{known}:") or known in text:
            return known
    return None


def _is_ext_no_reply(obj: Mapping[str, Any]) -> bool:
    st, code = str(obj.get("status") or "").strip(), str(obj.get("code") or "").strip()
    err_obj = obj.get("error")
    err_code = err_obj.get("code") if isinstance(err_obj, dict) else (err_obj if isinstance(err_obj, str) else "")
    return st == "EXT_NO_REPLY" or st.lower() == "no_reply" or code == "EXT_NO_REPLY" or str(err_code).strip() == "EXT_NO_REPLY"


def check_ext_no_reply_dict(obj: Mapping[str, Any], *, status: int, redact: tuple[str, ...]) -> None:
    if _is_ext_no_reply(obj):
        detail = redact_text(str(obj.get("message") or "agent returned EXT_NO_REPLY")[:240], redact)
        raise CmsaiHookError("EXT_NO_REPLY", f"cmsai_hook turn produced EXT_NO_REPLY: {detail}", http_status=status, detail=detail)


def _decode_json(raw: bytes, *, status: int, redact: tuple[str, ...]) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        detail = redact_text(raw.decode("utf-8", "replace")[:200], redact)
        raise CmsaiHookError("bad_payload", f"cmsai_hook returned invalid JSON: {e}", http_status=status, detail=detail) from e


def parse_sync_reply(raw: bytes, *, status: int, redact: tuple[str, ...], turn_id: str) -> TurnReply:
    decoded = _decode_json(raw, status=status, redact=redact)
    if isinstance(decoded, dict):
        check_ext_no_reply_dict(decoded, status=status, redact=redact)
    try:
        _, reply = extract_reply_payload(decoded, expected_turn_id=turn_id)
        return reply
    except TurnContractError as e:
        raise CmsaiHookError("bad_payload", f"cmsai_hook reply violated frozen contract: {e}", http_status=status) from e


def parse_async_ack(raw: bytes, *, status: int, redact: tuple[str, ...], expected_turn_id: str) -> str | None:
    if not raw.strip():
        return None
    ack = _decode_json(raw, status=status, redact=redact)
    if not isinstance(ack, dict):
        raise CmsaiHookError("bad_payload", "cmsai_hook 202 ack must be a JSON object", http_status=status)
    check_ext_no_reply_dict(ack, status=status, redact=redact)
    if ack.get("turn_id") is not None:
        ack_tid = str(ack["turn_id"]).strip()
        if ack_tid and ack_tid != expected_turn_id:
            raise CmsaiHookError("turn_id_mismatch", f"202 ack turn_id mismatch: expected {expected_turn_id!r}, got {ack_tid!r}", http_status=status)
    if "effective_wait_ms" in ack and ack["effective_wait_ms"] is not None:
        ew = ack["effective_wait_ms"]
        if isinstance(ew, bool) or not isinstance(ew, int) or ew < 0:
            raise CmsaiHookError("bad_payload", f"202 ack effective_wait_ms must be a non-negative integer, got {ew!r}", http_status=status)
    raw_poll = ack.get("poll_url")
    if raw_poll is not None:
        if not isinstance(raw_poll, str):
            raise CmsaiHookError("bad_payload", "202 ack poll_url must be a string", http_status=status)
        if raw_poll.strip():
            return raw_poll.strip()
    return None


def process_callback_payload(payload_obj: dict[str, Any], active_store: TurnStore) -> CallbackResult:
    """Process a verified JSON dict inbound callback payload against `active_store`."""
    raw_kind = payload_obj.get("kind")
    norm_kind = str(raw_kind).strip().lower() if raw_kind is not None else ""
    if norm_kind == "binding":
        return CallbackResult(
            status=200, kind="binding", turn_id=str(payload_obj.get("turn_id") or "").strip(),
            body={"ok": True, "kind": "binding", "acknowledged": True},
        )
    if norm_kind and norm_kind != "reply":
        return CallbackResult(status=400, kind=norm_kind, body={"ok": False, "error": f"unsupported callback kind: {raw_kind!r}"})

    if _is_ext_no_reply(payload_obj):
        tid_raw = payload_obj.get("turn_id")
        if not isinstance(tid_raw, str) or not tid_raw.strip():
            return CallbackResult(status=400, kind="reply", body={"ok": False, "error": "missing required turn_id"})
        turn_id = tid_raw.strip()
        if active_store.get(turn_id) is None:
            return CallbackResult(status=404, kind="reply", turn_id=turn_id, body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id})
        active_store.fail(turn_id, "EXT_NO_REPLY")
        return CallbackResult(status=200, kind="reply", turn_id=turn_id, body={"ok": True, "kind": "reply", "turn_id": turn_id, "status": "failed", "error": "EXT_NO_REPLY"})

    try:
        turn_id, reply = extract_reply_payload(payload_obj, expected_turn_id=None)
    except TurnContractError as e:
        return CallbackResult(status=400, kind="reply", body={"ok": False, "error": f"invalid contract: {e}"})
    if not turn_id:
        return CallbackResult(status=400, kind="reply", body={"ok": False, "error": "missing required turn_id"})
    existing = active_store.get(turn_id)
    if existing is None:
        return CallbackResult(status=404, kind="reply", turn_id=turn_id, body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id})
    was_completed = existing.status == "completed" and existing.reply is not None
    rec = active_store.complete(turn_id, reply)
    if rec is None:
        return CallbackResult(status=404, kind="reply", turn_id=turn_id, body={"ok": False, "error": "unknown or expired turn_id", "turn_id": turn_id})
    return CallbackResult(
        status=200, kind="reply", turn_id=turn_id, duplicate=was_completed, late_reply=rec.late_reply,
        body={"ok": True, "kind": "reply", "turn_id": turn_id, "status": rec.status, "duplicate": was_completed, "late_reply": rec.late_reply},
    )


__all__ = [
    "CANONICAL_COMMAND_KINDS", "CallbackResult", "FORBIDDEN_OVERRIDE_FIELDS", "KNOWN_EXT_ERROR_CODES",
    "MAX_WAIT_MS", "assert_no_forbidden_fields", "check_ext_no_reply_dict", "extract_ext_error",
    "extract_known_code_prefix", "extract_reply_payload", "normalize_command_entry", "normalize_reply_dict",
    "parse_async_ack", "parse_sync_reply", "process_callback_payload", "validate_wait_ms",
]
