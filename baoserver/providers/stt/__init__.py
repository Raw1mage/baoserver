"""Speech-to-Text (STT) provider interfaces and implementations."""
from __future__ import annotations

from baoserver.providers.stt.openai_whisper import (
    BaseSttProvider,
    OpenAiWhisperSttProvider,
    SttProviderError,
    SttResult,
    pcm16_to_wav_bytes,
)

__all__ = [
    "BaseSttProvider",
    "OpenAiWhisperSttProvider",
    "SttProviderError",
    "SttResult",
    "pcm16_to_wav_bytes",
]
