"""Vertex AI Gemini (cmsgw relay) & Gemini AI Studio tool-calling helpers (A42)."""
from __future__ import annotations

import json
from typing import Any, Callable
import urllib.parse

from baoserver.agent.base import AgentError
from baoserver.agent.llm_prompts import (
    ALLOWED_VERTEX_LLM_MODELS,
    FORBIDDEN_VERTEX_LLM_MODELS,
    _clean_spoken_text,
    _tool_call_to_command,
)
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import CommandAction, TurnReply, TurnRequest
from baoserver.providers.vertex_transport import (
    VertexGenerateContentClient,
    VertexTransportError,
    resolve_vertex_location,
)


def get_or_create_vertex_client(agent: Any) -> VertexGenerateContentClient:
    """Return configured Vertex client or instantiate cached cmsgw_relay client."""
    if agent._vertex_client is not None:
        return agent._vertex_client
    try:
        client = VertexGenerateContentClient(
            mode="cmsgw_relay",
            base_url=agent.cmsgw_base_url,
            endpoint_template=agent.cmsgw_endpoint_template,
            client_id=agent.cmsgw_client_id,
            auth_mode=agent.cmsgw_auth_mode,
            ed25519_key_file=agent.cmsgw_ed25519_key_file,
            token_file=agent.cmsgw_token_file,
            project=agent.project,
            location=resolve_vertex_location(agent.model, agent.location, default_location="global"),
            model=agent.model,
            timeout_s=agent.timeout_s,
            max_response_bytes=agent.cmsgw_max_response_bytes,
        )
    except VertexTransportError as e:
        raise AgentError(e.code, str(e), adapter=agent.name) from e
    agent._vertex_client = client
    return client


def handle_vertex_turn(agent: Any, request: TurnRequest) -> TurnReply:
    """Execute a Vertex Gemini turn via `VertexGenerateContentClient`."""
    client = get_or_create_vertex_client(agent)
    policy = agent._resolve_turn_policy(request)
    eff_model = agent.model
    if policy is not None:
        cand_model = str(getattr(policy, "llm_model", "") or "").strip()
        if cand_model and cand_model in ALLOWED_VERTEX_LLM_MODELS and cand_model not in FORBIDDEN_VERTEX_LLM_MODELS:
            eff_model = cand_model
    eff_loc = resolve_vertex_location(eff_model, agent.location, default_location="global")

    def _call_vertex(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return client.generate_content(payload, location=eff_loc, model=eff_model, timeout_s=agent.timeout_s)
        except VertexTransportError as e:
            raise AgentError(e.code, str(e), adapter=agent.name) from e

    return run_gemini_generate(agent, request, generate_fn=_call_vertex)


def handle_gemini_ai_studio_turn(
    agent: Any,
    request: TurnRequest,
    *,
    api_key: str,
    base_url: str = "",
    default_model: str = "",
) -> TurnReply:
    """Execute a turn against Gemini AI Studio (`x-goog-api-key` BYOK endpoint)."""
    if not api_key:
        raise AgentError("QUOTA_BYOK_REQUIRED", "Gemini AI Studio BYOK api_key missing", adapter=agent.name)
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    model_explicit = bool(getattr(policy, "llm_model_explicit", bool(policy_model))) if policy is not None else False
    eff_model = (
        (policy_model if (policy_model and model_explicit) else (default_model.strip() or policy_model))
        or agent.model
    )
    base = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AgentError("invalid_config", f"invalid gemini base_url: {base!r}", adapter=agent.name)
    url = f"{base}/v1beta/models/{urllib.parse.quote(eff_model, safe='')}:generateContent"

    def _call_ai_studio(payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        status, raw = agent._gemini_http_post(url, body, headers, agent.timeout_s)
        if status != 200:
            detail = raw.decode("utf-8", "replace")[:200]
            if api_key and api_key in detail:
                detail = detail.replace(api_key, "<REDACTED>")
            raise AgentError(f"http_{status}", f"Gemini AI Studio HTTP {status}: {detail}", adapter=agent.name)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise AgentError("bad_payload", f"Gemini AI Studio response is not valid JSON: {e}", adapter=agent.name) from e
        if not isinstance(decoded, dict):
            raise AgentError("bad_payload", "Gemini AI Studio response must be a JSON object", adapter=agent.name)
        return decoded

    return run_gemini_generate(agent, request, generate_fn=_call_ai_studio)


def run_gemini_generate(
    agent: Any,
    request: TurnRequest,
    *,
    generate_fn: Callable[[dict[str, Any]], dict[str, Any]],
) -> TurnReply:
    """Shared Gemini generate + single tool-calling followup loop."""
    policy = agent._resolve_turn_policy(request)
    default_county = str(getattr(policy, "default_county", "") or "").strip() if policy is not None else ""
    contents: list[dict[str, Any]] = []
    for item in request.context.history:
        role = "model" if item["role"] == "agent" else "user"
        contents.append({"role": role, "parts": [{"text": item["text"]}]})
    contents.append({"role": "user", "parts": [{"text": request.transcript.text}]})

    base_payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": agent._build_system_prompt(request)}]},
        "contents": contents,
        "tools": [{"functionDeclarations": agent._vertex_function_declarations(request)}],
    }
    gen_cfg = agent._vertex_generation_config()
    if gen_cfg is not None:
        base_payload["generationConfig"] = gen_cfg

    resp1 = generate_fn(base_payload)
    model_content, texts1, calls1 = agent._extract_vertex_parts(resp1)
    commands: list[CommandAction] = []
    confirmations: list[str] = []
    session_policy = "continue"
    needs_followup = False

    if not calls1:
        spoken = _clean_spoken_text(" ".join(texts1))
        if not spoken:
            raise AgentError("empty_response", "Vertex returned empty text response", adapter=agent.name)
        return TurnReply(
            speak_text=spoken, commands=[], session=session_policy, domain=FREEFORM_DOMAIN, intent=FREEFORM_INTENT
        )

    tool_response_parts: list[dict[str, Any]] = []
    for fc in calls1:
        cname, cargs = fc["name"], fc["args"]
        if cname == "play_audio_program":
            return agent._execute_play_audio_program(cargs, device_id=request.device.id, request=request)
        if cname in ("media_control", "playback") and callable(getattr(agent, "_execute_media_control", None)):
            if (mc_reply := agent._execute_media_control(cargs, device_id=request.device.id, request=request)) is not None:
                return mc_reply
        if cname == "get_weather":
            needs_followup = True
            wdata = agent._execute_get_weather(cargs, default_county=default_county)
            tool_response_parts.append({"functionResponse": {"name": cname, "response": wdata}})
        elif cname == "end_conversation":
            session_policy = "end_session"
            tool_response_parts.append({"functionResponse": {"name": cname, "response": {"ok": True, "session": "end_session"}}})
        else:
            cmd, spoken_ack = _tool_call_to_command(cname, cargs)
            commands.append(cmd)
            confirmations.append(spoken_ack)
            tool_response_parts.append({"functionResponse": {"name": cname, "response": {"ok": True, "command": cmd.to_dict()}}})

    if not needs_followup:
        spoken = _clean_spoken_text(" ".join(texts1)) or (confirmations[0] if confirmations else "好的，再見。")
        return TurnReply(
            speak_text=spoken,
            commands=commands,
            session="end_session" if (commands or session_policy == "end_session") else session_policy,
            domain="" if commands else FREEFORM_DOMAIN,
            intent="" if commands else FREEFORM_INTENT,
        )

    if agent.max_tool_rounds < 1:
        raise AgentError("tool_round_limit", "get_weather tool call exceeds max_tool_rounds=0", adapter=agent.name)

    followup_payload: dict[str, Any] = {
        "systemInstruction": base_payload["systemInstruction"],
        "contents": [
            *contents,
            model_content if model_content.get("role") else {"role": "model", "parts": model_content.get("parts") or []},
            {"role": "user", "parts": tool_response_parts},
        ],
        "tools": base_payload["tools"],
    }
    if gen_cfg is not None:
        followup_payload["generationConfig"] = gen_cfg
    resp2 = generate_fn(followup_payload)

    _, texts2, calls2 = agent._extract_vertex_parts(resp2)
    for fc in calls2:
        if fc["name"] == "end_conversation":
            session_policy = "end_session"
        elif fc["name"] == "get_weather":
            raise AgentError("tool_round_limit", "exceeded max 1 tool round", adapter=agent.name)
        else:
            cmd, spoken_ack = _tool_call_to_command(fc["name"], fc["args"])
            commands.append(cmd)
            confirmations.append(spoken_ack)

    spoken2 = _clean_spoken_text(" ".join(texts2))
    if not spoken2:
        if confirmations:
            spoken2 = confirmations[0]
        else:
            raise AgentError("empty_response", "Vertex follow-up response contained no text", adapter=agent.name)

    return TurnReply(
        speak_text=spoken2,
        commands=commands,
        session="end_session" if (commands or session_policy == "end_session") else session_policy,
        domain="" if commands else FREEFORM_DOMAIN,
        intent="" if commands else FREEFORM_INTENT,
    )


__all__ = [
    "get_or_create_vertex_client",
    "handle_gemini_ai_studio_turn",
    "handle_vertex_turn",
    "run_gemini_generate",
]
