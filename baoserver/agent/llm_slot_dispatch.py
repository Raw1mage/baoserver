"""Vault-slot LLM execution dispatch for cmsgw_relay and gcp_vertex slots (T4/A3)."""
from __future__ import annotations

import json
import time
from typing import Any
import urllib.parse

from baoserver.agent.base import AgentError, TurnReply, TurnRequest
from baoserver.core.media_models import MediaTrack
from baoserver.core.turns import CommandAction, MAX_SPEAK_TEXT_CHARS, SESSION_POLICIES, TurnContractError
from baoserver.core.voice_bridge import VoiceTurnRequest
from baoserver.portal.db import PortalError
from baoserver.providers.vertex_auth import mint_gcp_sa_access_token
from baoserver.providers.vertex_transport import (
    VertexGenerateContentClient,
    VertexTransportError,
    build_vertex_generate_content_url,
    resolve_vertex_location,
)


def dispatch_slot_cmsgw_relay(agent: Any, request: TurnRequest, target: Any) -> TurnReply:
    """Execute Gemini turn via a user's encrypted cmsgw_relay slot (inline Ed25519 PEM or bearer)."""
    base_url = str(getattr(target, "base_url", "") or "").strip()
    if not base_url:
        raise AgentError("QUOTA_BYOK_REQUIRED", "cmsgw_relay slot base_url missing", adapter=agent.name)
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    slot_model = str(getattr(target, "default_model", "") or "").strip()
    eff_model = policy_model or slot_model or agent.model
    configured_loc = str(getattr(target, "gcp_location", "") or agent.location or "global").strip()
    loc = resolve_vertex_location(eff_model, configured_loc, default_location="global")
    proj = str(getattr(target, "gcp_project", "") or "").strip()

    def _fallback_http_post():
        vc = getattr(agent, "_vertex_client", None)
        if vc is not None and getattr(vc, "_http_post", None) is not None:
            return vc._http_post
        return getattr(agent, "_vertex_http_post", None)

    try:
        client = VertexGenerateContentClient(
            mode="cmsgw_relay",
            base_url=base_url,
            client_id=str(getattr(target, "client_id", "") or "baoserver"),
            auth_mode=str(getattr(target, "auth_mode", "") or "ed25519"),
            ed25519_key_file="",
            ed25519_private_key_pem=str(getattr(target, "ed25519_private_key_pem", "") or ""),
            token_file="",
            bearer_token=str(getattr(target, "bearer_token", "") or ""),
            account_mode=str(getattr(target, "account_mode", "") or "pinned"),
            pinned_account_id=str(getattr(target, "pinned_account_id", "") or ""),
            strict_project_pin=False,
            project=proj,
            location=loc,
            model=eff_model,
            timeout_s=agent.timeout_s,
            http_post=_fallback_http_post(),
        )
    except VertexTransportError as exc:
        raise AgentError(exc.code, str(exc), adapter=agent.name) from exc

    def _call(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return client.generate_content(
                payload,
                location=loc,
                model=eff_model,
                timeout_s=agent.timeout_s,
            )
        except VertexTransportError as exc:
            raise AgentError(exc.code, str(exc), adapter=agent.name) from exc

    return agent._run_gemini_generate(request, generate_fn=_call)


def dispatch_slot_gcp_vertex(agent: Any, request: TurnRequest, target: Any) -> TurnReply:
    """Execute Gemini turn directly against Vertex AI using a user's encrypted SA JSON."""
    raw_sa = str(getattr(target, "sa_json", "") or "").strip()
    if not raw_sa:
        raise AgentError("QUOTA_BYOK_REQUIRED", "gcp_vertex slot sa_json missing", adapter=agent.name)
    try:
        sa = json.loads(raw_sa)
    except Exception as exc:
        raise AgentError("sa_invalid", f"invalid SA JSON: {exc}", adapter=agent.name) from exc

    project = str(getattr(target, "gcp_project", "") or sa.get("project_id") or "").strip()
    if not project:
        raise AgentError("invalid_config", "gcp_vertex slot project missing", adapter=agent.name)
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    slot_model = str(getattr(target, "default_model", "") or "").strip()
    eff_model = policy_model or slot_model or agent.model
    configured_loc = str(getattr(target, "gcp_location", "") or agent.location or "us-central1").strip()
    url, loc = build_vertex_generate_content_url(project, eff_model, configured_loc, default_location="us-central1")

    try:
        tok, _exp = mint_gcp_sa_access_token(
            sa,
            http_post=agent._gemini_http_post,
            timeout_s=agent.timeout_s,
        )
    except VertexTransportError as exc:
        raise AgentError(exc.code, str(exc), adapter=agent.name) from exc

    def _call(payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        status, raw = agent._gemini_http_post(url, body, headers, agent.timeout_s)
        if status != 200:
            detail = raw.decode("utf-8", "replace")[:200]
            if tok and tok in detail:
                detail = detail.replace(tok, "<REDACTED>")
            raise AgentError(f"http_{status}", f"Vertex AI HTTP {status}: {detail}", adapter=agent.name)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise AgentError("bad_payload", f"Vertex AI response is not valid JSON: {exc}", adapter=agent.name) from exc
        if not isinstance(decoded, dict):
            raise AgentError("bad_payload", "Vertex AI response must be a JSON object", adapter=agent.name)
        return decoded

    return agent._run_gemini_generate(request, generate_fn=_call)


def dispatch_slot_vertex_oauth(agent: Any, request: TurnRequest, target: Any) -> TurnReply:
    """Execute Gemini turn via a user's encrypted vertex_oauth slot with single 401 refresh retry."""
    project = str(getattr(target, "gcp_project", "") or "").strip()
    if not project:
        raise AgentError("OAUTH_PROJECT_REQUIRED", "vertex_oauth slot has no GCP project selected", adapter=agent.name)
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    slot_model = str(getattr(target, "default_model", "") or "").strip()
    eff_model = policy_model or slot_model or agent.model
    configured_loc = str(getattr(target, "gcp_location", "") or agent.location or "us-central1").strip()
    url, _loc = build_vertex_generate_content_url(project, eff_model, configured_loc, default_location="us-central1")

    def _acquire_token(force: bool) -> str:
        refresh_fn = getattr(target, "oauth_refresh_fn", None)
        if callable(refresh_fn):
            try:
                tok_val = str(refresh_fn(force) or "").strip()
            except PortalError as exc:
                raise AgentError(exc.code, str(exc), adapter=agent.name) from exc
            if not tok_val:
                raise AgentError("OAUTH_TOKEN_REVOKED", "OAuth access token empty", adapter=agent.name)
            return tok_val
        cached_tok = str(getattr(target, "access_token", "") or "").strip()
        exp_at = float(getattr(target, "access_token_expires_at", 0) or 0)
        if not force and cached_tok and time.time() < (exp_at - 60.0):
            return cached_tok
        raise AgentError("OAUTH_TOKEN_REVOKED", "OAuth refresh handler unavailable", adapter=agent.name)

    def _call(payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        tok = _acquire_token(False)
        for attempt in range(2):
            headers = {
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            }
            status, raw = agent._gemini_http_post(url, body, headers, agent.timeout_s)
            if status == 401 and attempt == 0:
                tok = _acquire_token(True)
                continue
            if status != 200:
                detail = raw.decode("utf-8", "replace")[:200]
                if tok and tok in detail:
                    detail = detail.replace(tok, "<REDACTED>")
                raise AgentError(f"http_{status}", f"Vertex AI HTTP {status}: {detail}", adapter=agent.name)
            try:
                decoded = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                raise AgentError("bad_payload", f"Vertex AI response is not valid JSON: {exc}", adapter=agent.name) from exc
            if not isinstance(decoded, dict):
                raise AgentError("bad_payload", "Vertex AI response must be a JSON object", adapter=agent.name)
            return decoded
        raise AgentError("http_401", "Vertex AI HTTP 401 after OAuth refresh retry", adapter=agent.name)

    return agent._run_gemini_generate(request, generate_fn=_call)


def probe_llm_direct_agent(agent: Any) -> tuple[bool, str | None]:
    """Verify RulesAgent plus host credentials when not running in Vault-only strict_multi_tenant mode."""
    ok, err = agent.rules_agent.probe()
    if not ok:
        return ok, err
    strict_mt = bool(getattr(agent, "strict_multi_tenant", False))
    if agent.api == "vertex":
        if strict_mt and agent._vertex_client is None and not (agent.cmsgw_base_url or "").strip():
            return True, None
        try:
            client = agent._get_vertex_client()
        except Exception as exc:
            return False, str(exc)
        return client.probe()
    if strict_mt and not (agent.openai_base_url or "").strip():
        return True, None
    try:
        agent._openai_endpoint_url()
        agent._load_openai_key()
    except Exception as exc:
        return False, str(exc)
    return True, None


def try_voice_bridge_turn(agent: Any, request: TurnRequest) -> TurnReply | None:
    """Dispatch voice turn to an active leased MCP agent and convert response to TurnReply."""
    bridge = getattr(agent, "_voice_bridge", None)
    if bridge is None or not bridge.has_active_lease(request.device.id):
        return None
    devid = request.device.id
    actor = getattr(agent, "_playback_actor", None)
    if actor is not None:
        try:
            actor.interrupt_start(devid, "mcp_voice")
        except Exception:
            pass
    deadline_ms = int(getattr(request.context, "deadline_ms", 8000) or 8000)
    raw_cap = getattr(agent, "voice_bridge_timeout_s", None)
    timeout_s = max(0.05, min(float(raw_cap) if raw_cap is not None else (deadline_ms / 1000.0), 8.0))
    policy = getattr(request, "_runtime_policy", None)
    owner_uid = str(getattr(policy, "owner_user_id", "") or "")
    vreq = VoiceTurnRequest(
        turn_id=request.turn_id,
        devid=devid,
        session_id=request.session.id,
        user_id=owner_uid,
        transcript=request.transcript.text,
        history=list(request.context.history or []),
        locale=request.device.locale,
        deadline_s=timeout_s,
    )
    try:
        resp = bridge.dispatch_turn(vreq, timeout_s=timeout_s)
    except Exception:
        if actor is not None:
            try:
                actor.interrupt_end(devid, "mcp_voice", resume_media=False)
            except Exception:
                pass
        raise
    if resp is None:
        if actor is not None:
            try:
                actor.interrupt_end(devid, "mcp_voice", resume_media=False)
            except Exception:
                pass
        return None
    cmds: list[CommandAction] = []
    act_name = ""
    if isinstance(resp.action, dict) and resp.action.get("name"):
        act_name = str(resp.action.get("name") or "").strip().lower()
        try:
            cmds.append(CommandAction.from_dict(resp.action))
        except TurnContractError:
            pass
    eff_session = resp.session_policy if resp.session_policy in SESSION_POLICIES else "end_session"
    speak = str(resp.speak_text or "")[:MAX_SPEAK_TEXT_CHARS]
    if actor is not None:
        try:
            if resp.play_url:
                tr = MediaTrack(video_id=f"mcp:{resp.turn_id}"[:64], title=speak or "MCP Voice", author="mcp", length_seconds=0)
                actor.set_queue(devid, [tr], playlist_title="MCP Voice", play_state="playing", source="mcp_voice")
            elif act_name == "pause":
                actor.pause(devid, source="mcp_voice")
            elif act_name == "stop":
                actor.stop(devid, source="mcp_voice")
            else:
                want_resume = bool(getattr(resp, "resume_media", False)) or act_name == "resume" or (
                    isinstance(resp.action, dict) and bool(resp.action.get("resume_media"))
                )
                actor.interrupt_end(devid, "mcp_voice", resume_media=want_resume)
        except Exception:
            pass
    return TurnReply(
        speak_text=speak,
        commands=cmds,
        session=eff_session,
        audio_url=resp.play_url,
        domain="mcp_voice_agent",
        intent="voice_takeover",
    )
