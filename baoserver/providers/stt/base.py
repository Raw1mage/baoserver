"""Shared STT provider contracts, error/result types, and WAV framing helpers (A31)."""
from __future__ import annotations

from dataclasses import dataclass, field
import io
from typing import Any
import wave

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_SAMPWIDTH = 2
DEFAULT_MODEL = "MediaTek-Research/Breeze-ASR-25"
DEFAULT_LANGUAGE = "zh"


class SttProviderError(RuntimeError):
    """Raised when a configured STT provider fails (strict no-fallback per D-4/D-7)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        provider: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.provider = provider

    def __str__(self) -> str:
        parts = [self.provider] if self.provider else []
        parts.append(self.code)
        if self.http_status is not None:
            parts.append(f"http={self.http_status}")
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}")
        return f"[{':'.join(parts)}] {self.message}"


@dataclass
class SttResult:
    """Normalized STT transcription result."""

    text: str
    language: str = DEFAULT_LANGUAGE
    audio_ms: int = 0
    stt_ms: float = 0.0
    processing_s: float | None = None
    provider: str = "openai_whisper"
    model: str = DEFAULT_MODEL
    segments: list[dict[str, Any]] | None = None
    ok: bool = True
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def transcript_len(self) -> int:
        return len(self.text)


class BaseSttProvider:
    """Common STT provider interface."""

    name: str = "base"
    sample_rate: int = DEFAULT_SAMPLE_RATE

    def transcribe_pcm(
        self,
        pcm_s16le: bytes,
        *,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        raise NotImplementedError

    def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str = "utterance.wav",
        content_type: str = "audio/wav",
        audio_ms: int | None = None,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str | None = None,
        temperature: float | None = None,
    ) -> SttResult:
        raise NotImplementedError

    def probe(self) -> tuple[bool, str | None]:
        raise NotImplementedError

    def close(self) -> None:
        return None


def pcm16_to_wav_bytes(
    pcm_s16le: bytes,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = DEFAULT_CHANNELS,
    sampwidth: int = DEFAULT_SAMPWIDTH,
) -> bytes:
    """Wrap raw s16le PCM bytes into an in-memory RIFF/WAV container using stdlib `wave`."""
    if not isinstance(pcm_s16le, (bytes, bytearray, memoryview)):
        raise SttProviderError(
            "invalid_audio",
            f"pcm_s16le must be bytes-like, got {type(pcm_s16le).__name__}",
            provider="openai_whisper",
        )
    raw = bytes(pcm_s16le)
    if not raw:
        raise SttProviderError("empty_audio", "cannot transcribe empty PCM audio", provider="openai_whisper")
    frame_bytes = channels * sampwidth
    if sample_rate <= 0 or channels <= 0 or sampwidth <= 0:
        raise SttProviderError("invalid_audio", "invalid WAV audio format parameters", provider="openai_whisper")
    if len(raw) % frame_bytes != 0:
        raise SttProviderError(
            "invalid_audio",
            f"PCM byte length {len(raw)} is not a multiple of frame size {frame_bytes}",
            provider="openai_whisper",
        )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(raw)
    return buf.getvalue()


def parse_audio_ms_from_wav(wav_bytes: bytes) -> int:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate, frames = wf.getframerate(), wf.getnframes()
            if rate > 0 and frames >= 0:
                return int(round((frames / float(rate)) * 1000.0))
    except Exception:
        pass
    return 0


__all__ = [
    "BaseSttProvider",
    "DEFAULT_CHANNELS",
    "DEFAULT_LANGUAGE",
    "DEFAULT_MODEL",
    "DEFAULT_SAMPLE_RATE",
    "DEFAULT_SAMPWIDTH",
    "SttProviderError",
    "SttResult",
    "parse_audio_ms_from_wav",
    "pcm16_to_wav_bytes",
]
