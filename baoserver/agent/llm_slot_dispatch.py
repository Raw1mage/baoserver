"""Vault-slot LLM execution dispatch for cmsgw_relay and gcp_vertex slots (T4/A3)."""
from __future__ import annotations

import json
from typing import Any
import urllib.parse

from baoserver.agent.base import AgentError, TurnReply, TurnRequest
from baoserver.providers.vertex_auth import mint_gcp_sa_access_token
from baoserver.providers.vertex_transport import VertexGenerateContentClient, VertexTransportError


def dispatch_slot_cmsgw_relay(agent: Any, request: TurnRequest, target: Any) -> TurnReply:
    """Execute Gemini turn via a user's encrypted cmsgw_relay slot (inline Ed25519 PEM or bearer)."""
    base_url = str(getattr(target, "base_url", "") or "").strip()
    if not base_url:
        raise AgentError("QUOTA_BYOK_REQUIRED", "cmsgw_relay slot base_url missing", adapter=agent.name)
    loc = str(getattr(target, "gcp_location", "") or agent.location or "global").strip()
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    slot_model = str(getattr(target, "default_model", "") or "").strip()
    eff_model = policy_model or slot_model or agent.model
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
    loc = str(getattr(target, "gcp_location", "") or agent.location or "us-central1").strip()
    policy = agent._resolve_turn_policy(request)
    policy_model = str(getattr(policy, "llm_model", "") or "").strip() if policy is not None else ""
    slot_model = str(getattr(target, "default_model", "") or "").strip()
    eff_model = policy_model or slot_model or agent.model

    try:
        tok, _exp = mint_gcp_sa_access_token(
            sa,
            http_post=agent._gemini_http_post,
            timeout_s=agent.timeout_s,
        )
    except VertexTransportError as exc:
        raise AgentError(exc.code, str(exc), adapter=agent.name) from exc

    host = "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
    url = (
        f"https://{host}/v1beta1/projects/{urllib.parse.quote(project, safe='')}"
        f"/locations/{urllib.parse.quote(loc, safe='')}/publishers/google/models/"
        f"{urllib.parse.quote(eff_model, safe='')}:generateContent"
    )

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
