"""TTS provider registry (design §6, D-4/D-7 strict no-fallback)."""
from __future__ import annotations

from typing import Any

from baoserver.core.config import BaoConfig, ConfigError, DEFAULT_RULES_PATH
from baoserver.providers.speech import synthesize_tone_pcm
from baoserver.providers.tts.base import BaseTtsProvider, TtsProviderError, TtsResult
from baoserver.providers.tts.sherpa_vits import SherpaVitsTtsProvider
from baoserver.providers.tts.vertex_gemini import VertexGeminiTtsProvider


class ToneTtsProvider(BaseTtsProvider):
    """Explicitly configured synthetic chime provider (never used as fallback)."""

    name = "tone"

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
    ) -> TtsResult:
        del voice, speed, bypass_cache
        if not (text or "").strip():
            raise TtsProviderError("empty_text", "cannot synthesize empty text", provider=self.name)
        pcm, meta = synthesize_tone_pcm(self.sample_rate)
        return TtsResult(
            ok=True,
            pcm_s16le_16k=pcm,
            source_format="pcm16k",
            latency_ms=0.0,
            engine="tone",
            cached=False,
            meta=meta,
        )


TTS_PROVIDERS: dict[str, type[BaseTtsProvider]] = {
    "vertex_gemini": VertexGeminiTtsProvider,
    "sherpa_vits": SherpaVitsTtsProvider,
    "sherpa_local": SherpaVitsTtsProvider,
    "tone": ToneTtsProvider,
}


def canonical_tts_provider_name(name: str) -> str:
    norm = (name or "").strip().lower()
    if norm == "sherpa_local":
        return "sherpa_vits"
    return norm


def build_tts_provider(cfg: BaoConfig, *, warm_phrases: tuple[str, ...] | None = None) -> BaseTtsProvider:
    """Instantiate the configured TTS provider without any automatic fallback."""
    raw_name = (cfg.tts.provider or "").strip().lower()
    if raw_name not in TTS_PROVIDERS:
        raise ConfigError(
            f"unknown tts.provider {cfg.tts.provider!r}; expected one of {sorted(TTS_PROVIDERS)}"
        )
    if raw_name == "vertex_gemini":
        return VertexGeminiTtsProvider(
            transport=cfg.tts.transport,
            project=cfg.tts.project or cfg.gcp.project,
            location=cfg.tts.location or cfg.gcp.location,
            model=cfg.tts.model,
            voice=cfg.tts.voice,
            timeout_s=cfg.tts.timeout_s,
            gcp_sa_file=cfg.tts.gcp_sa_file or cfg.gcp.sa_file,
            cmsgw_base_url=cfg.cmsgw.base_url,
            cmsgw_client_id=cfg.cmsgw.client_id,
            cmsgw_auth_mode=cfg.cmsgw.auth_mode,
            cmsgw_ed25519_key_file=cfg.cmsgw.ed25519_key_file,
            cmsgw_token_file=cfg.cmsgw.token_file,
            cmsgw_endpoint_template=cfg.cmsgw.endpoint_template,
            cmsgw_max_response_bytes=cfg.cmsgw.max_response_bytes,
            cache_enabled=cfg.tts.cache_enabled,
            cache_max_entries=cfg.tts.cache_max_entries,
            cache_max_chars=cfg.tts.cache_max_chars,
            tts_speed=cfg.tts.speed,
            ffmpeg_bin=cfg.media.ffmpeg_bin,
        )
    if raw_name in ("sherpa_vits", "sherpa_local"):
        kwargs: dict[str, Any] = {
            "tts_speed": cfg.tts.speed,
            "rules_path": cfg.agent.rules_file or DEFAULT_RULES_PATH,
            "model_dir": cfg.tts.model_dir,
            "python_bin": cfg.tts.python_bin,
        }
        if warm_phrases is not None:
            kwargs["warm_phrases"] = warm_phrases
        return SherpaVitsTtsProvider(**kwargs)
    return ToneTtsProvider()


__all__ = [
    "BaseTtsProvider",
    "SherpaVitsTtsProvider",
    "TTS_PROVIDERS",
    "ToneTtsProvider",
    "TtsProviderError",
    "TtsResult",
    "VertexGeminiTtsProvider",
    "build_tts_provider",
    "canonical_tts_provider_name",
]
