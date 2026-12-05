"""Speech-to-Text (STT) provider interfaces and implementations."""
from __future__ import annotations

from baoserver.providers.stt.base import BaseSttProvider, SttProviderError, SttResult, pcm16_to_wav_bytes
from baoserver.providers.stt.openai_whisper import OpenAiWhisperSttProvider

__all__ = [
    "BaseSttProvider",
    "OpenAiWhisperSttProvider",
    "SttProviderError",
    "SttResult",
    "pcm16_to_wav_bytes",
]
