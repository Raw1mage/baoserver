"""Agent adapter registry (design §5.1, §5.4, D-4/D-12)."""
from __future__ import annotations

from baoserver.agent.base import AgentError, BaseAgent, HttpAgent, RulesAgent
from baoserver.agent.echo import EchoAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import BaoConfig, DEFAULT_RULES_PATH

AGENT_ADAPTERS: dict[str, type[BaseAgent]] = {
    "rules": RulesAgent,
    "echo": EchoAgent,
    "http": HttpAgent,
}


def build_agent(
    cfg: BaoConfig,
    rules_engine: RuleTableHook | None = None,
    *,
    media_base: str = "",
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
    raise AgentError(
        "unknown_adapter",
        f"unknown agent.adapter {cfg.agent.adapter!r}; expected one of ['rules', 'echo']",
        adapter=adapter or "unknown",
    )


__all__ = [
    "AGENT_ADAPTERS",
    "AgentError",
    "BaseAgent",
    "EchoAgent",
    "HttpAgent",
    "RulesAgent",
    "build_agent",
]
