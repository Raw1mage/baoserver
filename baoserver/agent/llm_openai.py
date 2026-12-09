"""OpenAI-compatible chat & tool-calling helpers for LlmDirectAgent (A42)."""
from __future__ import annotations

import json
import os
from typing import Any
import urllib.parse

from baoserver.agent.base import AgentError
from baoserver.agent.llm_prompts import (
    _clean_spoken_text,
    _tool_call_to_command,
    decode_openai_tool_calls,
)
from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import CommandAction, TurnReply, TurnRequest


def load_openai_key(agent: Any) -> str:
    """Stat-cached loader for the OpenAI API key file with strict permission check."""
    if not agent.openai_api_key_file:
        raise AgentError("invalid_config", "openai_api_key_file must not be empty", adapter=agent.name)
    with agent._openai_key_lock:
        try:
            check_secret_file(agent.openai_api_key_file, required=True)
        except SecretPermissionError as e:
            agent._cached_openai_key = None
            agent._cached_openai_stat = None
            raise AgentError("key_permission", str(e), adapter=agent.name) from e
        except ConfigError as e:
            agent._cached_openai_key = None
            agent._cached_openai_stat = None
            raise AgentError("key_missing", str(e), adapter=agent.name) from e

        try:
            st = os.stat(agent.openai_api_key_file)
            sig = (int(st.st_mtime_ns), int(st.st_size))
            if agent._cached_openai_key is not None and agent._cached_openai_stat == sig:
                return agent._cached_openai_key
            with open(agent.openai_api_key_file, encoding="utf-8") as f:
                key = f.read().strip()
        except OSError as e:
            raise AgentError("key_read_error", f"failed to read OpenAI key file: {e}", adapter=agent.name) from e
        if not key or any(ch in key for ch in ("\r", "\n")):
            raise AgentError("key_invalid", "OpenAI key file is empty or multi-line", adapter=agent.name)
        agent._cached_openai_key = key
        agent._cached_openai_stat = sig
        return key


def resolve_openai_endpoint_url(base_url: str, *, adapter: str = "llm_direct") -> str:
    """Normalize base URL into a `/chat/completions` URL."""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise AgentError("invalid_config", "openai_base_url must not be empty", adapter=adapter)
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AgentError("invalid_config", f"invalid openai_base_url: {base!r}", adapter=adapter)
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def call_openai_chat(agent: Any, url: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST a chat/completions request and validate JSON response choices."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
    }
    status, raw = agent._openai_http_post(url, body, headers, agent.timeout_s)
    if status != 200:
        detail = raw.decode("utf-8", "replace")[:200]
        if key and key in detail:
            detail = detail.replace(key, "<REDACTED>")
        raise AgentError(f"http_{status}", f"OpenAI chat completions HTTP {status}: {detail}", adapter=agent.name)
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise AgentError("bad_payload", f"OpenAI response is not valid JSON: {e}", adapter=agent.name) from e
    if not isinstance(decoded, dict) or not isinstance(decoded.get("choices"), list) or not decoded["choices"]:
        raise AgentError("bad_payload", "OpenAI response missing choices", adapter=agent.name)
    return decoded


def handle_openai_turn(
    agent: Any,
    request: TurnRequest,
    *,
    api_key_override: str | None = None,
    base_url_override: str | None = None,
    default_model: str = "",
) -> TurnReply:
    """Execute an OpenAI-compatible turn with tool-calling followup support."""
    url = agent._openai_endpoint_url(base_url_override)
    key = api_key_override if api_key_override is not None else agent._load_openai_key()
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    model_explicit = bool(getattr(policy, "llm_model_explicit", bool(policy_model))) if policy is not None else False
    eff_model = (
        (policy_model if (policy_model and model_explicit) else (default_model.strip() or policy_model))
        or agent.openai_model
    )
    default_county = str(getattr(policy, "default_county", "") or "").strip() if policy is not None else ""
    messages: list[dict[str, Any]] = [{"role": "system", "content": agent._build_system_prompt(request)}]
    for item in request.context.history:
        role = "assistant" if item["role"] == "agent" else "user"
        messages.append({"role": role, "content": item["text"]})
    messages.append({"role": "user", "content": request.transcript.text})

    resp1 = agent._call_openai(
        url,
        key,
        {"model": eff_model, "messages": messages, "tools": agent._openai_tool_definitions(request)},
    )
    msg1 = (resp1["choices"][0] or {}).get("message") or {}
    tool_calls = msg1.get("tool_calls") or []
    content1 = _clean_spoken_text(str(msg1.get("content") or ""))

    if not tool_calls:
        if not content1:
            raise AgentError("empty_response", "OpenAI returned empty message content", adapter=agent.name)
        return TurnReply(
            speak_text=content1, commands=[], session="continue", domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT
        )

    commands: list[CommandAction] = []
    confirmations: list[str] = []
    session_policy = "continue"
    needs_followup = False
    tool_msgs: list[dict[str, Any]] = []

    for tc_id, cname, cargs in decode_openai_tool_calls(tool_calls, adapter=agent.name):
        if cname == "play_audio_program":
            return agent._execute_play_audio_program(cargs, device_id=request.device.id, request=request)
        if cname in ("media_control", "playback") and callable(getattr(agent, "_execute_media_control", None)):
            if (mc_reply := agent._execute_media_control(cargs, device_id=request.device.id, request=request)) is not None:
                return mc_reply
        if cname == "get_weather":
            needs_followup = True
            wdata = agent._execute_get_weather(cargs, default_county=default_county)
            tool_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(wdata, ensure_ascii=False)})
        elif cname == "end_conversation":
            session_policy = "end_session"
            tool_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": '{"ok": true}'})
        else:
            cmd, spoken_ack = _tool_call_to_command(cname, cargs)
            commands.append(cmd)
            confirmations.append(spoken_ack)
            tool_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(cmd.to_dict(), ensure_ascii=False)})

    if not needs_followup:
        spoken = content1 or (confirmations[0] if confirmations else "好的，再見。")
        return TurnReply(
            speak_text=spoken,
            commands=commands,
            session="end_session" if (commands or session_policy == "end_session") else session_policy,
            domain="" if commands else FREEFORM_DOMAIN,
            intent="" if commands else FREEFORM_INTENT,
        )

    if agent.max_tool_rounds < 1:
        raise AgentError("tool_round_limit", "get_weather tool call exceeds max_tool_rounds=0", adapter=agent.name)

    resp2 = agent._call_openai(
        url,
        key,
        {"model": eff_model, "messages": [*messages, msg1, *tool_msgs], "tools": agent._openai_tool_definitions(request)},
    )
    msg2 = (resp2["choices"][0] or {}).get("message") or {}
    if msg2.get("tool_calls"):
        raise AgentError("tool_round_limit", "exceeded max 1 tool round", adapter=agent.name)
    spoken2 = _clean_spoken_text(str(msg2.get("content") or ""))
    if not spoken2:
        if confirmations:
            spoken2 = confirmations[0]
        else:
            raise AgentError("empty_response", "OpenAI follow-up response contained no text", adapter=agent.name)

    return TurnReply(
        speak_text=spoken2,
        commands=commands,
        session="end_session" if (commands or session_policy == "end_session") else session_policy,
        domain="" if commands else FREEFORM_DOMAIN,
        intent="" if commands else FREEFORM_INTENT,
    )


__all__ = [
    "call_openai_chat",
    "handle_openai_turn",
    "load_openai_key",
    "resolve_openai_endpoint_url",
]
