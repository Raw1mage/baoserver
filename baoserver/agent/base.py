"""BaseAgent interface, RulesAgent, and typed AgentError (design §5.1, §5.4, D-4/D-12)."""
from __future__ import annotations

import json
import re
import threading
import urllib.request
from typing import Any

from baoserver.agent.hook import RuleTableHook
from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.core.mapper import legacy_dict_to_turn_reply
from baoserver.core.rules import parse_device_command
from baoserver.core.turns import TurnReply, TurnRequest, TurnStore


class AgentError(RuntimeError):
    """Raised on unknown agent adapter or adapter execution failure (no silent fallback)."""

    def __init__(self, code: str, message: str, *, adapter: str = ""):
        super().__init__(message)
        self.code = code
        self.adapter = adapter
        self.message = message

    def __str__(self) -> str:
        prefix = f"[{self.adapter}:{self.code}]" if self.adapter else f"[{self.code}]"
        return f"{prefix} {self.message}"


class BaseAgent:
    """Common async/sync agent interface operating on the frozen TurnRequest/TurnReply contract."""

    name: str = "base"

    def handle(self, request: TurnRequest) -> TurnReply:
        raise NotImplementedError

    def handle_business(self, business_intent: str) -> TurnReply | None:
        return None

    def submit(self, request: TurnRequest, store: TurnStore) -> str:
        """Create a pending turn in `store` and resolve it asynchronously via a worker thread."""
        store.create_pending(request, adapter=self.name)

        def _run() -> None:
            try:
                reply = self.handle(request)
                if not isinstance(reply, TurnReply):
                    raise AgentError(
                        "invalid_reply",
                        f"expected TurnReply, got {type(reply).__name__}",
                        adapter=self.name,
                    )
                store.complete(request.turn_id, reply)
            except Exception as exc:
                store.fail(request.turn_id, f"{type(exc).__name__}: {exc}")

        t = threading.Thread(
            target=_run,
            name=f"baoserver-agent-{self.name}",
            daemon=True,
        )
        t.start()
        return request.turn_id

    def probe(self) -> tuple[bool, str | None]:
        return True, None


class RulesAgent(BaseAgent):
    """Deterministic W1a device-local command + RuleTable adapter (zero LLM)."""

    name = "rules"

    def __init__(
        self,
        rules_engine: RuleTableHook | None = None,
        *,
        rules_path: str = DEFAULT_RULES_PATH,
        media_base: str = "",
    ):
        self.rules_engine = rules_engine or RuleTableHook(path=rules_path, media_base=media_base)

    @property
    def t(self) -> dict[str, Any]:
        return self.rules_engine.t

    def match_rules_only(self, text: str) -> TurnReply | None:
        """Return TurnReply if `rules.json` utterances or W1a device rules match; else None."""
        clean = text or ""
        for rule in self.rules_engine.t.get("utterances", []):
            if re.search(rule["match"], clean):
                fixed = self.rules_engine._fix(rule["reply"])
                return legacy_dict_to_turn_reply(fixed)
        cmd = parse_device_command(clean)
        if cmd is not None:
            fixed = self.rules_engine._fix(cmd)
            return legacy_dict_to_turn_reply(fixed)
        return None

    def handle_business(self, business_intent: str) -> TurnReply:
        raw = self.rules_engine.t.get("business", {}).get(business_intent, {"kind": "none"})
        return legacy_dict_to_turn_reply(self.rules_engine._fix(raw))

    def handle(self, request: TurnRequest) -> TurnReply:
        matched = self.match_rules_only(request.transcript.text)
        if matched is not None:
            return matched
        asr_default = self.rules_engine.t.get("asr_default", {"kind": "none"})
        return legacy_dict_to_turn_reply(self.rules_engine._fix(asr_default))

    def probe(self) -> tuple[bool, str | None]:
        if not isinstance(self.rules_engine.t, dict):
            return False, "rules table invalid"
        return True, None


class HttpAgent(BaseAgent):
    """External HTTP agent adapter (--agent-url); fails loudly without silent fallback."""

    name = "http"

    def __init__(self, url: str, *, timeout_s: float = 3.0):
        if not (url or "").strip():
            raise AgentError("invalid_config", "http agent requires non-empty hook_url", adapter=self.name)
        self.url = url.strip()
        self.timeout_s = float(timeout_s)

    def handle(self, request: TurnRequest) -> TurnReply:
        try:
            body = json.dumps(request.to_dict(), ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                self.url,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise AgentError("http_error", f"{type(exc).__name__}: {exc}", adapter=self.name) from exc
        if isinstance(payload, dict) and "reply" in payload and isinstance(payload["reply"], dict):
            payload = payload["reply"]
        if isinstance(payload, dict) and "speak_text" in payload and "commands" in payload and "session" in payload:
            return TurnReply.from_dict(payload)
        if isinstance(payload, dict) and "kind" in payload:
            return legacy_dict_to_turn_reply(payload)
        raise AgentError("invalid_response", "http agent returned unsupported payload shape", adapter=self.name)
