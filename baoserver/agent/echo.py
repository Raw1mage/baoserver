"""EchoAgent: W1a deterministic rules first, otherwise free-form speak_text echo (D-5)."""
from __future__ import annotations

from baoserver.agent.base import BaseAgent, RulesAgent
from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.core.mapper import FREEFORM_DOMAIN, FREEFORM_INTENT
from baoserver.core.turns import TurnReply, TurnRequest


class EchoAgent(BaseAgent):
    """Runs W1a device-local rules first; falls through to free-form chat_reply echo."""

    name = "echo"

    def __init__(
        self,
        rules_engine: RuleTableHook | None = None,
        *,
        rules_path: str = DEFAULT_RULES_PATH,
        media_base: str = "",
        echo_prefix: str = "",
    ):
        self.rules_agent = RulesAgent(
            rules_engine=rules_engine,
            rules_path=rules_path,
            media_base=media_base,
        )
        self.echo_prefix = str(echo_prefix or "")

    @property
    def rules_engine(self) -> RuleTableHook:
        return self.rules_agent.rules_engine

    @property
    def t(self):
        return self.rules_agent.t

    def handle_business(self, business_intent: str) -> TurnReply:
        return self.rules_agent.handle_business(business_intent)

    def handle(self, request: TurnRequest) -> TurnReply:
        matched = self.rules_agent.match_rules_only(request.transcript.text)
        if matched is not None:
            return matched
        clean = (request.transcript.text or "").strip()
        if not clean:
            return TurnReply(speak_text="", commands=[], session="end_session")
        spoken = f"{self.echo_prefix}{clean}" if self.echo_prefix else clean
        return TurnReply(
            speak_text=spoken,
            commands=[],
            session="end_session",
            domain=FREEFORM_DOMAIN,
            intent=FREEFORM_INTENT,
        )

    def probe(self) -> tuple[bool, str | None]:
        return self.rules_agent.probe()
