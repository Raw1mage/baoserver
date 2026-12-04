"""Agent adapter registry (design §5.1, §5.4, D-4/D-12)."""
from __future__ import annotations

import os

from baoserver.agent.base import AgentError, BaseAgent, HttpAgent, RulesAgent
from baoserver.agent.echo import EchoAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.agent.llm_direct import LlmDirectAgent
from baoserver.agent.tools.weather import CwaWeatherTool
from baoserver.core.config import BaoConfig, DEFAULT_RULES_PATH
from baoserver.core.media_queue import MediaQueueManager
from baoserver.providers.media.ytlite import YtliteClient, YtliteError
from baoserver.providers.vertex_transport import (
    PINNED_GCP_PROJECT,
    VertexGenerateContentClient,
    VertexTransportError,
    resolve_vertex_location,
)

AGENT_ADAPTERS: dict[str, type[BaseAgent]] = {
    "rules": RulesAgent,
    "echo": EchoAgent,
    "http": HttpAgent,
    "llm_direct": LlmDirectAgent,
}


def build_agent(
    cfg: BaoConfig,
    rules_engine: RuleTableHook | None = None,
    *,
    media_base: str = "",
    ytlite_client: YtliteClient | None = None,
    media_queue: MediaQueueManager | None = None,
) -> BaseAgent:
    """Instantiate the configured agent adapter without any automatic fallback."""
    adapter = (cfg.agent.adapter or "").strip().lower()
    rules_path = cfg.agent.rules_file or DEFAULT_RULES_PATH
    engine = rules_engine or RuleTableHook(path=rules_path, media_base=media_base)

    if adapter == "rules":
        return RulesAgent(rules_engine=engine, rules_path=rules_path, media_base=media_base)
    if adapter == "echo":
        return EchoAgent(
            rules_engine=engine,
            rules_path=rules_path,
            media_base=media_base,
            echo_prefix=cfg.agent.echo_prefix,
        )
    if adapter == "http":
        return HttpAgent(cfg.agent.hook_url)
    if adapter == "llm_direct":
        api = (cfg.llm_direct.api or "vertex").strip().lower()
        llm_model = cfg.llm_direct.model or "gemini-3-flash-preview"
        llm_location = resolve_vertex_location(llm_model, cfg.llm_direct.location or "global", default_location="global")
        vertex_client = None
        if api == "vertex" and (cfg.cmsgw.base_url or "").strip():
            try:
                vertex_client = VertexGenerateContentClient(
                    mode="cmsgw_relay",
                    base_url=cfg.cmsgw.base_url,
                    endpoint_template=cfg.cmsgw.endpoint_template,
                    client_id=cfg.cmsgw.client_id or "baoserver",
                    auth_mode=cfg.cmsgw.auth_mode,
                    ed25519_key_file=cfg.cmsgw.ed25519_key_file,
                    token_file=cfg.cmsgw.token_file,
                    project=PINNED_GCP_PROJECT,
                    location=llm_location,
                    model=llm_model,
                    timeout_s=cfg.llm_direct.timeout_s or cfg.cmsgw.timeout_s,
                    max_response_bytes=cfg.cmsgw.max_response_bytes,
                )
            except VertexTransportError as exc:
                raise AgentError(exc.code, str(exc), adapter="llm_direct") from exc
        weather_key_file = (cfg.weather.api_key_file or "").strip()
        weather_tool = None
        effective_weather_key_file = ""
        if weather_key_file and os.path.isfile(weather_key_file):
            weather_tool = CwaWeatherTool(
                key_file=weather_key_file,
                timeout_s=cfg.weather.timeout_s,
                cache_ttl_s=cfg.weather.cache_ttl_s,
            )
            effective_weather_key_file = weather_key_file
        eff_ytlite_client = ytlite_client
        eff_media_queue = media_queue
        ytlite_public_base_url = cfg.ytlite.public_base_url
        if eff_ytlite_client is None and cfg.ytlite.enabled:
            try:
                eff_ytlite_client = YtliteClient(
                    base_url=cfg.ytlite.base_url,
                    token_file=cfg.ytlite.token_file,
                    timeout_s=cfg.ytlite.timeout_s,
                    search_limit=cfg.ytlite.search_limit,
                    enabled=cfg.ytlite.enabled,
                    skip_live=cfg.ytlite.skip_live,
                    min_duration_s=cfg.ytlite.min_duration_s,
                    max_duration_s=cfg.ytlite.max_duration_s,
                )
            except YtliteError as exc:
                raise AgentError(exc.code, str(exc), adapter="llm_direct") from exc
        if eff_media_queue is None and cfg.ytlite.enabled:
            eff_media_queue = MediaQueueManager(
                ttl_s=float(cfg.ytlite.queue_ttl_s),
                max_devices=cfg.ytlite.max_queue_devices,
                max_tokens=cfg.ytlite.max_queue_tokens,
            )
        return LlmDirectAgent(
            api=api,
            cmsgw_base_url=cfg.cmsgw.base_url,
            cmsgw_client_id=cfg.cmsgw.client_id,
            cmsgw_auth_mode=cfg.cmsgw.auth_mode,
            cmsgw_ed25519_key_file=cfg.cmsgw.ed25519_key_file,
            cmsgw_token_file=cfg.cmsgw.token_file,
            cmsgw_endpoint_template=cfg.cmsgw.endpoint_template,
            cmsgw_max_response_bytes=cfg.cmsgw.max_response_bytes,
            vertex_client=vertex_client,
            location=llm_location,
            model=llm_model,
            system_prompt=cfg.llm_direct.system_prompt,
            max_tool_rounds=cfg.llm_direct.max_tool_rounds,
            timeout_s=cfg.llm_direct.timeout_s,
            fast_path_rules=cfg.llm_direct.fast_path_rules,
            thinking_level=cfg.llm_direct.thinking_level,
            thinking_budget=cfg.llm_direct.thinking_budget,
            rules_engine=engine,
            rules_path=rules_path,
            media_base=media_base,
            weather_tool=weather_tool,
            weather_key_file=effective_weather_key_file,
            openai_base_url=cfg.llm_direct.openai_base_url,
            openai_api_key_file=cfg.llm_direct.openai_api_key_file,
            openai_model=cfg.llm_direct.openai_model,
            ytlite_client=eff_ytlite_client,
            media_queue=eff_media_queue,
            ytlite_public_base_url=cfg.ytlite.public_base_url,
            strict_multi_tenant=bool(cfg.strict_multi_tenant or cfg.portal.strict_multi_tenant),
        )
    raise AgentError(
        "unknown_adapter",
        f"unknown agent.adapter {cfg.agent.adapter!r}; expected one of {sorted(AGENT_ADAPTERS)}",
        adapter=adapter or "unknown",
    )


__all__ = [
    "AGENT_ADAPTERS",
    "AgentError",
    "BaseAgent",
    "EchoAgent",
    "HttpAgent",
    "LlmDirectAgent",
    "RulesAgent",
    "build_agent",
]
