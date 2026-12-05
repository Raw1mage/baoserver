"""Edge dependency-inversion ports and pure helpers (zero upward layer imports)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib, json, re, time, urllib.parse
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from baoserver.core.turns import TurnReply, TurnRequest, TurnStore

DEVICE_ID_RX = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_PAIR_EDGE_RX = re.compile(r"^[\s,，.。!！?？、~～]+|[\s,，.。!！?？、~～]+$")
_VOICE_PAIR_RX = re.compile(
    r"^(?:請|请|幫我|帮我|麻煩|麻烦|我要){0,2}(?:進行|进行|開始|开始|執行|执行)?(?:裝置|装置|設備|设备|音箱)?(?:配對|配对|綁定|绑定)(?:裝置|装置|設備|设备|音箱|碼|码)?$|"
    r"^(?:請|请|幫我|帮我|麻煩|麻烦|我要){0,2}(?:取得|獲取|获取|查看|說出|说出)(?:裝置|装置|設備|设备|音箱)?(?:配對碼|配对码)$"
)


class EdgeAgentError(RuntimeError):
    def __init__(self, code: str, message: str, *, adapter: str = "") -> None:
        super().__init__(message)
        self.code, self.message, self.adapter = code, message, adapter

    def __str__(self) -> str:
        return f"[{self.adapter}:{self.code}] {self.message}" if self.adapter else f"[{self.code}] {self.message}"


class EdgeQuotaError(RuntimeError):
    def __init__(self, code: str = "PORTAL_QUOTA_EXCEEDED", message: str = "quota exceeded", *, http_status: int = 402) -> None:
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, int(http_status)


@runtime_checkable
class AgentPort(Protocol):
    name: str
    def submit(self, request: TurnRequest, store: TurnStore) -> str: ...
    def handle_business(self, business_intent: str) -> TurnReply | None: ...


@runtime_checkable
class PortalTurnPort(Protocol):
    ytlite_coordinator: Any; registry: Any; pairing: Any; telemetry: Any; box_controls: Any
    def before_turn(self, *, device_id: str, sid: str = "") -> Any: ...
    def resolve_llm_execution(self, device_id: str, *, policy: Any = None) -> Any: ...
    def resolve_tts_execution(self, *, form: dict[str, Any] | None = None) -> tuple[Any, Any]: ...
    def record_business_heartbeat(self, *, device_id: str) -> None: ...
    def record_turn_result(self, **kwargs: Any) -> None: ...


@runtime_checkable
class MqttStorePort(Protocol):
    def verify_connect_auth(self, *, client_id: str, username: str, password: str) -> tuple[Any, ...]: ...
    def mark_session_state(self, devid: str, *, online: bool, connected: bool) -> None: ...
    def mark_subscribed(self, devid: str, topics: list[str]) -> None: ...
    def provision_device(self, devid: str) -> dict[str, Any]: ...


@dataclass
class EdgeServices:
    agent: AgentPort | None = None; portal: PortalTurnPort | None = None; mqtt_store: MqttStorePort | None = None
    extract_device_id_fn: Callable[..., str] | None = None; is_pairing_utterance_fn: Callable[[str | None], bool] | None = None
    hydrate_queue_fn: Callable[..., Any] | None = None; sync_playback_status_fn: Callable[[str, dict[str, Any]], Any] | None = None
    agent_error_factory: Callable[..., BaseException] | None = None
    agent_error_types: tuple[type[BaseException], ...] = (); quota_error_types: tuple[type[BaseException], ...] = ()
    rate_limit_error_types: tuple[type[BaseException], ...] = ()


SERVICES = EdgeServices()


def configure_services(**kwargs: Any) -> EdgeServices:
    for k, v in kwargs.items():
        if hasattr(SERVICES, k):
            setattr(SERVICES, k, v)
    return SERVICES

def make_agent_error(code: str, message: str, *, adapter: str = "") -> BaseException:
    return SERVICES.agent_error_factory(code, message, adapter=adapter) if SERVICES.agent_error_factory else EdgeAgentError(code, message, adapter=adapter)

def make_utterance(sid: str, source: str, text: str | None = None, business_intent: str | None = None, audio_ref: Any = None) -> dict[str, Any]:
    return {"sid": sid, "source": source, "text": text, "audio_ref": audio_ref, "business_intent": business_intent, "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

def clean_device_id(raw: Any) -> str | None:
    s = str(raw).strip() if isinstance(raw, (str, int)) else ""
    return s if (s and DEVICE_ID_RX.match(s)) else None

def _extract_devid_from_semantics(raw: Any) -> str | None:
    if isinstance(raw, dict):
        return clean_device_id(raw.get("deviceid") or raw.get("devid"))
    if not isinstance(raw, str) or not (text := raw.strip()):
        return None
    for cand in ([text, urllib.parse.unquote_plus(text)] if "%" in text else [text]):
        if (brace := cand.find("{")) != -1:
            try:
                if isinstance(obj := json.JSONDecoder().raw_decode(cand[brace:])[0], dict) and (did := clean_device_id(obj.get("deviceid") or obj.get("devid"))):
                    return did
            except Exception:
                pass
        try:
            qs = urllib.parse.parse_qs(cand, keep_blank_values=False)
            for k in ("deviceid", "devid"):
                if qs.get(k) and (did := clean_device_id(qs[k][0])):
                    return did
        except Exception:
            pass
    return None

def extract_device_id(hdr: Mapping[str, Any] | None = None, form: Mapping[str, Any] | None = None, *, default_id: str = "bao-01") -> str:
    if SERVICES.extract_device_id_fn is not None:
        return SERVICES.extract_device_id_fn(hdr=hdr, form=form, default_id=default_id)
    for src, sem_keys in ((hdr, ("user_semantics",)), (form, ("user_semantics", "params"))):
        if src:
            for k in sem_keys:
                if did := _extract_devid_from_semantics(src.get(k)):
                    return did
            for k in ("deviceid", "devid"):
                if did := clean_device_id(src.get(k)):
                    return did
    return clean_device_id(default_id) or "bao-01"

def is_pairing_utterance(text: str | None) -> bool:
    if SERVICES.is_pairing_utterance_fn is not None:
        return bool(SERVICES.is_pairing_utterance_fn(text))
    clean = _PAIR_EDGE_RX.sub("", str(text).strip()) if text else ""
    return bool(clean and len(clean) <= 24 and _VOICE_PAIR_RX.match(clean))

def parse_utc_iso(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str) or not (s := raw.strip()):
        return None
    try:
        dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def alarm_uuid_to_int_id(alarm_id: str) -> int:
    return (int(hashlib.sha256((alarm_id or "").encode("utf-8")).hexdigest()[:12], 16) % 2147483000) + 1

def is_agent_error(exc: BaseException) -> bool:
    return isinstance(exc, (EdgeAgentError, *SERVICES.agent_error_types)) or (hasattr(exc, "code") and hasattr(exc, "adapter") and hasattr(exc, "message"))

def is_quota_error(exc: BaseException) -> bool:
    return isinstance(exc, (EdgeQuotaError, *SERVICES.quota_error_types)) or (hasattr(exc, "code") and hasattr(exc, "message") and (getattr(exc, "http_status", None) == 402 or "Quota" in type(exc).__name__))

def is_rate_limit_error(exc: BaseException) -> bool:
    return isinstance(exc, SERVICES.rate_limit_error_types) or (getattr(exc, "http_status", None) == 429 and "RateLimit" in type(exc).__name__)
