"""Narrow voice takeover bridge port and turn envelope dataclasses (core layer, 0 upward imports) (A3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class VoiceTurnRequest:
    """Outbound speaker voice turn dispatched to an active leased MCP agent."""

    turn_id: str
    devid: str
    session_id: str
    user_id: str
    transcript: str
    history: list[dict[str, Any]] = field(default_factory=list)
    locale: str = "zh-TW"
    deadline_s: float = 8.0


@dataclass(frozen=True)
class VoiceTurnResponse:
    """Bounded voice turn reply supplied by an external MCP agent."""

    turn_id: str
    speak_text: str = ""
    play_url: str | None = None
    action: dict[str, Any] | None = None
    session_policy: str = "end_session"


@runtime_checkable
class VoiceBridgePort(Protocol):
    """Port interface injected into Agent layer so voice dispatch has zero portal imports."""

    def has_active_lease(self, devid: str) -> bool: ...

    def get_active_lease(self, devid: str) -> dict[str, Any] | None: ...

    def dispatch_turn(self, request: VoiceTurnRequest, *, timeout_s: float = 8.0) -> VoiceTurnResponse | None: ...

    def release_for_session(self, *, session_id: str, agent_id: str | None = None) -> int: ...


__all__ = ["VoiceBridgePort", "VoiceTurnRequest", "VoiceTurnResponse"]
