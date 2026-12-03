"""Base interfaces and error types for baoserver TTS providers (design §6)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from baoserver.codec.kratos_opus import SAMPLE_RATE, encode_kratos_opus


class TtsProviderError(RuntimeError):
    """Raised when a configured TTS provider fails (strict no-fallback per D-4/D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        provider: str = "",
        http_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.provider = provider
        self.http_status = http_status
        self.message = message

    def __str__(self) -> str:
        prefix = f"[{self.provider}:{self.code}]" if self.provider else f"[{self.code}]"
        return f"{prefix} {self.message}"


@dataclass
class TtsResult:
    ok: bool
    pcm_s16le_16k: bytes
    source_format: str = "pcm16k"
    latency_ms: float = 0.0
    engine: str = ""
    error: str | None = None
    error_code: str | None = None
    cached: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


class BaseTtsProvider:
    """Common TTS provider contract matching h2tts.BACKEND and HealthTracker."""

    name: str = "base"
    sample_rate: int = SAMPLE_RATE

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
    ) -> TtsResult:
        raise NotImplementedError

    def _call_synthesize_pcm(self, text: str, params: dict[str, Any]) -> TtsResult:
        kwargs: dict[str, Any] = {
            "voice": params.get("_voice") or params.get("voice"),
            "speed": params.get("_speed"),
            "bypass_cache": bool(params.get("_probe") or params.get("_bypass_cache")),
        }
        if params.get("_byok_api_key"):
            kwargs["byok_api_key"] = str(params.get("_byok_api_key") or "")
            kwargs["byok_base_url"] = str(params.get("_byok_base_url") or "")
        return self.synthesize_pcm(text, **kwargs)

    def synthesize(self, text: str, params: dict[str, Any] | None = None) -> bytes:
        res = self._call_synthesize_pcm(text, params or {})
        return res.pcm_s16le_16k

    def synthesize_tts(
        self,
        text: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        p = params or {}
        res = self._call_synthesize_pcm(text, p)
        aue = str(p.get("aue") or "2")
        meta: dict[str, Any] = {
            "tts_provider": self.name,
            "tts_engine": res.engine or self.name,
            "tts_source_format": res.source_format,
            "tts_ms": round(res.latency_ms, 1),
            "tts_cached": res.cached,
            **res.meta,
        }
        if aue == "2":
            blob, ometa = encode_kratos_opus(res.pcm_s16le_16k, self.sample_rate, 1)
            return blob, {**meta, **ometa, "aue": aue}
        return res.pcm_s16le_16k, {**meta, "pcm_bytes": len(res.pcm_s16le_16k), "aue": aue}

    def close(self) -> None:
        return None
