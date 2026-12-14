"""Frozen turn contract dataclasses and bounded async TurnStore (design §5.1, §5.4, D-12)."""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any
import uuid

TURN_STATUSES = frozenset({"pending", "completed", "timed_out", "failed"})
SESSION_POLICIES = frozenset({"end_session", "continue"})
FROZEN_COMMAND_NAMES = frozenset(
    {
        "volume_set",
        "volume_up",
        "volume_down",
        "volume_max",
        "volume_min",
        "mute",
        "unmute",
        "bt_open",
        "bt_close",
        "bt_connect",
        "play",
        "pause",
        "stop",
        "next",
        "previous",
    }
)
ZERO_AI_EXTRA_COMMAND_NAMES = frozenset(
    {
        "bt_switch",
        "bt_play",
        "set_play_mode",
        "what_are_playing",
        "power_off",
        "go_to_sleep",
        "alarm_set",
        "alarm_cancel",
        "alarm_list",
        "timer_set",
        "timer_cancel",
        "timer_get",
        "reminder_set",
    }
)
SUPPORTED_COMMAND_NAMES = FROZEN_COMMAND_NAMES | frozenset({"ask_volume"}) | ZERO_AI_EXTRA_COMMAND_NAMES
MAX_SPEAK_TEXT_CHARS = 1500
MAX_HISTORY_ITEMS = 20


class TurnContractError(ValueError):
    """Raised when an AgentRequest / AgentReply / TurnStore operation violates the frozen contract."""


def utc_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


@dataclass
class DeviceContext:
    id: str = "bao-01"
    model: str = ""
    volume: int | None = None
    locale: str = "zh-TW"

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise TurnContractError("device.id must be a non-empty string")
        self.id = self.id.strip()
        if self.volume is not None:
            if not _is_int(self.volume) or not (0 <= self.volume <= 10):
                raise TurnContractError(f"device.volume out of range 0..10: {self.volume!r}")
        self.locale = (self.locale or "zh-TW").strip()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "locale": self.locale}
        if self.model:
            out["model"] = self.model
        if self.volume is not None:
            out["volume"] = self.volume
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DeviceContext":
        if not isinstance(data, dict):
            raise TurnContractError("device must be an object")
        return cls(
            id=str(data.get("id") or ""),
            model=str(data.get("model") or ""),
            volume=data.get("volume"),
            locale=str(data.get("locale") or "zh-TW"),
        )


@dataclass
class SessionContext:
    id: str = ""
    turn: int = 1
    expires_at: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str):
            raise TurnContractError("session.id must be a string")
        if not _is_int(self.turn) or self.turn < 1:
            raise TurnContractError(f"session.turn must be integer >= 1: {self.turn!r}")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "turn": self.turn}
        if self.expires_at:
            out["expires_at"] = self.expires_at
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionContext":
        if not isinstance(data, dict):
            raise TurnContractError("session must be an object")
        return cls(
            id=str(data.get("id") if data.get("id") is not None else ""),
            turn=data.get("turn", 1),
            expires_at=str(data.get("expires_at") or ""),
        )


@dataclass
class TranscriptPayload:
    text: str
    stt_provider: str = ""
    confidence: float | None = None
    audio_ms: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TurnContractError("transcript.text must be a string")
        if self.confidence is not None and (isinstance(self.confidence, bool) or not isinstance(self.confidence, (int, float))):
            raise TurnContractError("transcript.confidence must be numeric or null")
        if not _is_int(self.audio_ms) or self.audio_ms < 0:
            raise TurnContractError(f"transcript.audio_ms must be >= 0: {self.audio_ms!r}")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"text": self.text}
        if self.stt_provider:
            out["stt_provider"] = self.stt_provider
        if self.confidence is not None:
            out["confidence"] = float(self.confidence)
        if self.audio_ms:
            out["audio_ms"] = self.audio_ms
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TranscriptPayload":
        if not isinstance(data, dict) or "text" not in data:
            raise TurnContractError("transcript.text is required")
        return cls(
            text=data["text"],
            stt_provider=str(data.get("stt_provider") or ""),
            confidence=data.get("confidence"),
            audio_ms=int(data.get("audio_ms") or 0),
        )


@dataclass
class TurnContext:
    history: list[dict[str, str]] = field(default_factory=list)
    now: str = field(default_factory=utc_now_iso)
    capabilities: list[str] = field(default_factory=list)
    deadline_ms: int = 4500

    def __post_init__(self) -> None:
        if len(self.history) > MAX_HISTORY_ITEMS:
            self.history = list(self.history[-MAX_HISTORY_ITEMS:])
        cleaned: list[dict[str, str]] = []
        for item in self.history:
            if not isinstance(item, dict):
                raise TurnContractError("context.history item must be an object")
            role = item.get("role")
            text = item.get("text")
            if role not in ("user", "agent") or not isinstance(text, str):
                raise TurnContractError("context.history item requires role in ('user', 'agent') and string text")
            cleaned.append({"role": role, "text": text})
        self.history = cleaned
        self.capabilities = [str(c) for c in (self.capabilities or [])]
        if not _is_int(self.deadline_ms) or self.deadline_ms < 0:
            raise TurnContractError(f"context.deadline_ms must be >= 0: {self.deadline_ms!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "history": list(self.history),
            "now": self.now,
            "capabilities": list(self.capabilities),
            "deadline_ms": self.deadline_ms,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TurnContext":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise TurnContractError("context must be an object")
        return cls(
            history=list(data.get("history") or []),
            now=str(data.get("now") or utc_now_iso()),
            capabilities=list(data.get("capabilities") or []),
            deadline_ms=int(data["deadline_ms"]) if "deadline_ms" in data else 4500,
        )


@dataclass
class TurnRequest:
    turn_id: str
    device: DeviceContext
    session: SessionContext
    transcript: TranscriptPayload
    context: TurnContext = field(default_factory=TurnContext)

    def __post_init__(self) -> None:
        if not isinstance(self.turn_id, str) or not self.turn_id.strip():
            raise TurnContractError("turn_id is required and must be a non-empty string")
        self.turn_id = self.turn_id.strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "device": self.device.to_dict(),
            "session": self.session.to_dict(),
            "transcript": self.transcript.to_dict(),
            "context": self.context.to_dict(),
        }

    @classmethod
    def new(
        cls,
        *,
        text: str,
        session_id: str = "",
        device_id: str = "bao-01",
        locale: str = "zh-TW",
        stt_provider: str = "",
        audio_ms: int = 0,
        deadline_ms: int = 4500,
        turn_num: int = 1,
        history: list[dict[str, str]] | None = None,
        capabilities: list[str] | None = None,
        turn_id: str | None = None,
    ) -> "TurnRequest":
        return cls(
            turn_id=(turn_id or str(uuid.uuid4())),
            device=DeviceContext(id=device_id, locale=locale),
            session=SessionContext(id=session_id, turn=turn_num),
            transcript=TranscriptPayload(text=text, stt_provider=stt_provider, audio_ms=audio_ms),
            context=TurnContext(
                history=list(history or []),
                capabilities=list(capabilities or []),
                deadline_ms=deadline_ms,
            ),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TurnRequest":
        if not isinstance(data, dict):
            raise TurnContractError("AgentRequest must be an object")
        for req_key in ("turn_id", "device", "session", "transcript", "context"):
            if req_key not in data:
                raise TurnContractError(f"missing required field: {req_key}")
        return cls(
            turn_id=str(data["turn_id"]),
            device=DeviceContext.from_dict(data["device"]),
            session=SessionContext.from_dict(data["session"]),
            transcript=TranscriptPayload.from_dict(data["transcript"]),
            context=TurnContext.from_dict(data["context"]),
        )


@dataclass
class CommandAction:
    name: str
    value: int | None = None
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or self.name not in SUPPORTED_COMMAND_NAMES:
            raise TurnContractError(f"unsupported command name: {self.name!r}")
        if self.value is not None:
            max_val = 10 if (self.name in FROZEN_COMMAND_NAMES or self.name == "ask_volume") else 86400
            if not _is_int(self.value) or not (0 <= self.value <= max_val):
                raise TurnContractError(f"command value out of range 0..{max_val}: {self.value!r}")
        if self.params is None:
            self.params = {}
        elif not isinstance(self.params, dict):
            raise TurnContractError("command params must be a dict")

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "value": self.value}
        if self.params:
            out["params"] = dict(self.params)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CommandAction":
        if not isinstance(data, dict) or not data.get("name"):
            raise TurnContractError("command requires non-empty name")
        return cls(
            name=str(data["name"]),
            value=data.get("value"),
            params=dict(data.get("params") or {}),
        )


@dataclass
class TurnReply:
    speak_text: str = ""
    commands: list[CommandAction] = field(default_factory=list)
    session: str = "end_session"
    audio_url: str | None = None
    domain: str = ""
    intent: str = ""
    has_next: bool = False
    history_summary: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.speak_text, str):
            raise TurnContractError("reply.speak_text must be a string")
        if len(self.speak_text) > MAX_SPEAK_TEXT_CHARS:
            raise TurnContractError(
                f"reply.speak_text exceeds {MAX_SPEAK_TEXT_CHARS} chars ({len(self.speak_text)})"
            )
        if self.session not in SESSION_POLICIES:
            raise TurnContractError(f"invalid reply.session: {self.session!r}")
        norm_cmds: list[CommandAction] = []
        for cmd in self.commands:
            if isinstance(cmd, CommandAction):
                norm_cmds.append(cmd)
            elif isinstance(cmd, dict):
                norm_cmds.append(CommandAction.from_dict(cmd))
            else:
                raise TurnContractError(f"invalid command entry: {cmd!r}")
        self.commands = norm_cmds
        if self.audio_url is not None:
            if not isinstance(self.audio_url, str) or not self.audio_url.strip():
                self.audio_url = None
            else:
                self.audio_url = self.audio_url.strip()
        self.has_next = bool(self.has_next)
        self.history_summary = str(self.history_summary or "").strip()

    @property
    def is_empty(self) -> bool:
        return not self.speak_text and not self.commands and not self.audio_url

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "speak_text": self.speak_text,
            "commands": [c.to_dict() for c in self.commands],
            "session": self.session,
        }
        if self.audio_url is not None:
            out["audio_url"] = self.audio_url
        if self.has_next:
            out["has_next"] = True
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TurnReply":
        if not isinstance(data, dict):
            raise TurnContractError("AgentReply must be an object")
        for req_key in ("speak_text", "commands", "session"):
            if req_key not in data:
                raise TurnContractError(f"missing required AgentReply field: {req_key}")
        if not isinstance(data["commands"], list):
            raise TurnContractError("reply.commands must be a list")
        return cls(
            speak_text=data["speak_text"],
            commands=[CommandAction.from_dict(c) for c in data["commands"]],
            session=str(data["session"]),
            audio_url=data.get("audio_url"),
            domain=str(data.get("domain") or ""),
            intent=str(data.get("intent") or ""),
            has_next=bool(data.get("has_next", False)),
        )


@dataclass
class TurnRecord:
    turn_id: str
    request: TurnRequest
    adapter: str
    status: str = "pending"
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    created_mono: float = field(default_factory=time.monotonic)
    updated_mono: float = field(default_factory=time.monotonic)
    reply: TurnReply | None = None
    error: str | None = None
    late_reply: bool = False
    completed_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "device_id": self.request.device.id,
            "session_id": self.request.session.id,
            "adapter": self.adapter,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "late_reply": self.late_reply,
            "reply": self.reply.to_dict() if self.reply is not None else None,
            "error": self.error,
        }


class TurnStore:
    """Thread-safe bounded in-memory store for async turn lifecycle tracking (design §5.4, D-12)."""

    def __init__(self, *, ttl_s: float = 600.0, max_entries: int = 1024):
        if ttl_s <= 0:
            raise ValueError("ttl_s must be > 0")
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self.ttl_s = float(ttl_s)
        self.max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._turns: dict[str, TurnRecord] = {}

    def _evict_locked(self, now_mono: float) -> int:
        cutoff = now_mono - self.ttl_s
        expired = [tid for tid, rec in self._turns.items() if rec.updated_mono <= cutoff]
        for tid in expired:
            del self._turns[tid]
        evicted = len(expired)
        while len(self._turns) >= self.max_entries:
            victim = next(
                (tid for tid, rec in self._turns.items() if rec.status != "pending"),
                next(iter(self._turns)),
            )
            del self._turns[victim]
            evicted += 1
        return evicted

    def evict_expired(self, now_mono: float | None = None) -> int:
        t = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            cutoff = t - self.ttl_s
            expired = [tid for tid, rec in self._turns.items() if rec.updated_mono <= cutoff]
            for tid in expired:
                del self._turns[tid]
            return len(expired)

    def create_pending(self, request: TurnRequest, *, adapter: str = "") -> TurnRecord:
        now_m = time.monotonic()
        now_iso = utc_now_iso()
        with self._lock:
            self._evict_locked(now_m)
            if request.turn_id in self._turns:
                raise TurnContractError(f"duplicate turn_id: {request.turn_id}")
            rec = TurnRecord(
                turn_id=request.turn_id,
                request=request,
                adapter=adapter,
                status="pending",
                created_at=now_iso,
                updated_at=now_iso,
                created_mono=now_m,
                updated_mono=now_m,
            )
            self._turns[request.turn_id] = rec
            return rec

    def complete(self, turn_id: str, reply: TurnReply) -> TurnRecord | None:
        now_m = time.monotonic()
        now_iso = utc_now_iso()
        with self._lock:
            self.evict_expired(now_m)
            rec = self._turns.get(turn_id)
            if rec is None:
                return None
            # Idempotent callback if already completed with a reply.
            if rec.status == "completed" and rec.reply is not None:
                return rec
            if rec.status == "timed_out":
                rec.late_reply = True
            rec.reply = reply
            rec.status = "completed"
            rec.error = None
            rec.updated_at = now_iso
            rec.updated_mono = now_m
            rec.completed_event.set()
            return rec

    def mark_timed_out(self, turn_id: str) -> TurnRecord | None:
        now_m = time.monotonic()
        now_iso = utc_now_iso()
        with self._lock:
            self.evict_expired(now_m)
            rec = self._turns.get(turn_id)
            if rec is None:
                return None
            if rec.status == "pending":
                rec.status = "timed_out"
                rec.updated_at = now_iso
                rec.updated_mono = now_m
            return rec

    def fail(self, turn_id: str, error: str) -> TurnRecord | None:
        now_m = time.monotonic()
        now_iso = utc_now_iso()
        with self._lock:
            self.evict_expired(now_m)
            rec = self._turns.get(turn_id)
            if rec is None:
                return None
            if rec.status in ("pending", "timed_out"):
                rec.status = "failed"
                rec.error = str(error)[:240]
                rec.updated_at = now_iso
                rec.updated_mono = now_m
                rec.completed_event.set()
            return rec

    def get(self, turn_id: str) -> TurnRecord | None:
        now_m = time.monotonic()
        with self._lock:
            self.evict_expired(now_m)
            return self._turns.get(turn_id)

    def await_reply(self, turn_id: str, timeout_s: float) -> TurnRecord | None:
        rec = self.get(turn_id)
        if rec is None:
            return None
        rec.completed_event.wait(timeout=max(0.0, float(timeout_s)))
        return self.get(turn_id)

    def stats(self) -> dict[str, int]:
        with self._lock:
            self.evict_expired()
            counts = {s: 0 for s in TURN_STATUSES}
            for rec in self._turns.values():
                counts[rec.status] = counts.get(rec.status, 0) + 1
            counts["total"] = len(self._turns)
            return counts

