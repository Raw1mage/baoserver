"""WAV/Opus TTS preview synthesizer & BYOK Gemini TTS slot executor (A53)."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import io
import re
import threading
from typing import Any
import wave

from baoserver.codec.kratos_opus import KRATOS_HEADER, SAMPLE_RATE, parse_kratos_frames
from baoserver.portal.crypto import redact_secret
from baoserver.portal.db import PortalError, PortalValidationError
from baoserver.portal.oauth_google import refresh_vertex_oauth_token
from baoserver.portal.settings import VOICE_RX, normalize_tts_provider
from baoserver.providers.tts import TtsProviderError, VertexGeminiTtsProvider, build_tts_provider
from baoserver.providers.vertex_transport import resolve_vertex_location

_PREVIEW_CONTROL_CHARS_RX = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DEFAULT_TTS_PREVIEW_TEXT = "你好，我是小豹，這是目前選擇的語音音色試聽。"
_SLOT_PROVIDER_POOL_MAX = 32
_SLOT_PROVIDER_FALLBACK_LOCK = threading.Lock()


def pcm16_to_audio_response(audio_bytes: bytes, *, sample_rate: int = SAMPLE_RATE) -> tuple[bytes, str]:
    """Return playable (audio_bytes, content_type), wrapping raw s16le mono PCM in a RIFF WAV header."""
    if not audio_bytes:
        raise PortalError("TTS_PREVIEW_EMPTY", "empty TTS audio output", http_status=502)
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        return audio_bytes, "audio/wav"
    if audio_bytes[:3] == b"ID3" or (len(audio_bytes) >= 2 and audio_bytes[0] == 0xFF and (audio_bytes[1] & 0xE0) == 0xE0):
        return audio_bytes, "audio/mpeg"
    if audio_bytes[:4] == b"OggS":
        return audio_bytes, "audio/ogg"
    if audio_bytes[:4] == KRATOS_HEADER:
        try:
            if parse_kratos_frames(audio_bytes):
                raise PortalError("TTS_PREVIEW_INVALID_PCM", "Kratos Opus frames cannot be wrapped as WAV PCM", http_status=502)
        except PortalError:
            raise
        except Exception:
            pass
    if len(audio_bytes) % 2 != 0:
        raise PortalError("TTS_PREVIEW_INVALID_PCM", "PCM16 preview audio has odd byte length", http_status=502)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate or SAMPLE_RATE))
        wf.writeframes(audio_bytes)
    return buf.getvalue(), "audio/wav"


def get_byok_gemini_tts_provider(rt: Any) -> VertexGeminiTtsProvider:
    if rt.tts_provider is not None and isinstance(rt.tts_provider, VertexGeminiTtsProvider):
        return rt.tts_provider
    with rt._lock:
        if rt._byok_gemini_tts is None:
            rt._byok_gemini_tts = VertexGeminiTtsProvider(
                transport="vertex_sa",
                model=rt.cfg.tts.model,
                voice=rt.cfg.tts.voice,
                timeout_s=min(10.0, float(rt.cfg.tts.timeout_s or 8.0)),
                cache_enabled=rt.cfg.tts.cache_enabled,
                cache_max_entries=rt.cfg.tts.cache_max_entries,
                cache_max_chars=rt.cfg.tts.cache_max_chars,
                tts_speed=rt.cfg.tts.speed,
                ffmpeg_bin=getattr(getattr(rt.cfg, "media", None), "ffmpeg_bin", "ffmpeg"),
                http_post=rt._tts_http_post,
            )
        return rt._byok_gemini_tts


def get_host_tts_provider(rt: Any) -> Any:
    if rt.tts_provider is not None:
        return rt.tts_provider
    with rt._lock:
        if rt._fallback_host_tts is None:
            prov = build_tts_provider(rt.cfg)
            if isinstance(prov, VertexGeminiTtsProvider) and rt._tts_http_post is not None:
                prov._http_post = rt._tts_http_post
            rt._fallback_host_tts = prov
        return rt._fallback_host_tts


def _build_slot_gemini_tts_provider(rt: Any, target: Any) -> VertexGeminiTtsProvider:
    tts_loc = resolve_vertex_location(rt.cfg.tts.model, target.gcp_location or "us-central1", default_location="us-central1")
    timeout_s = min(10.0, float(rt.cfg.tts.timeout_s or 8.0))
    cache_enabled = bool(getattr(rt.cfg.tts, "cache_enabled", True))
    cache_max_entries = int(getattr(rt.cfg.tts, "cache_max_entries", 128))
    cache_max_chars = int(getattr(rt.cfg.tts, "cache_max_chars", 40))
    tts_speed = getattr(rt.cfg.tts, "speed", None)
    ffmpeg_bin = getattr(getattr(rt.cfg, "media", None), "ffmpeg_bin", "ffmpeg")
    if target.mode == "slot_gcp_vertex":
        return VertexGeminiTtsProvider(
            transport="vertex_sa", project=target.gcp_project or "vertex", location=tts_loc,
            model=rt.cfg.tts.model, voice=rt.cfg.tts.voice, timeout_s=timeout_s,
            gcp_sa_file="", gcp_sa_json=target.sa_json, strict_project_pin=False,
            cache_enabled=cache_enabled, cache_max_entries=cache_max_entries, cache_max_chars=cache_max_chars,
            tts_speed=tts_speed, ffmpeg_bin=ffmpeg_bin, http_post=rt._tts_http_post,
        )
    if target.mode == "slot_vertex_oauth":
        if not str(target.gcp_project or "").strip():
            raise TtsProviderError("OAUTH_PROJECT_REQUIRED", "vertex_oauth slot has no GCP project selected", provider="vertex_oauth")
        uid, sid = str(target.owner_user_id or ""), str(target.slot_id or "")
        refresh_fn = getattr(target, "oauth_refresh_fn", None) or (
            lambda force=False: refresh_vertex_oauth_token(rt, user_id=uid, slot_id=sid, force=force).access_token
        )
        return VertexGeminiTtsProvider(
            transport="vertex_oauth", project=target.gcp_project, location=tts_loc,
            model=rt.cfg.tts.model, voice=rt.cfg.tts.voice, timeout_s=timeout_s,
            oauth_refresh_fn=refresh_fn, cache_enabled=cache_enabled,
            cache_max_entries=cache_max_entries, cache_max_chars=cache_max_chars,
            tts_speed=tts_speed, ffmpeg_bin=ffmpeg_bin, http_post=rt._tts_http_post,
        )
    return VertexGeminiTtsProvider(
        transport="cmsgw_relay", project=target.gcp_project or "", location=tts_loc,
        model=rt.cfg.tts.model, voice=rt.cfg.tts.voice, timeout_s=timeout_s,
        cmsgw_base_url=target.base_url, cmsgw_client_id=target.client_id, cmsgw_auth_mode=target.auth_mode,
        cmsgw_ed25519_key_file="", cmsgw_ed25519_key_pem=target.ed25519_private_key_pem,
        cmsgw_token_file="", cmsgw_bearer_token=target.bearer_token,
        cmsgw_account_mode=target.account_mode, cmsgw_pinned_account_id=target.pinned_account_id,
        strict_project_pin=False,
        cache_enabled=cache_enabled, cache_max_entries=cache_max_entries, cache_max_chars=cache_max_chars,
        tts_speed=tts_speed, ffmpeg_bin=ffmpeg_bin, http_post=rt._tts_http_post,
    )


def _get_slot_gemini_tts_provider(rt: Any, target: Any) -> VertexGeminiTtsProvider:
    """Reuse a bounded per-slot VertexGeminiTtsProvider so repeated TTS phrases retain in-memory cache."""
    cred_raw = f"{target.sa_json}|{target.ed25519_private_key_pem}|{target.bearer_token}|{getattr(target, 'oauth_cred_hash', '')}".encode("utf-8")
    cred_hash = hashlib.sha256(cred_raw).hexdigest()[:16]
    pool_key = (
        str(target.mode or ""),
        str(target.owner_user_id or ""),
        str(target.slot_id or ""),
        str(target.gcp_project or ""),
        str(target.gcp_location or ""),
        str(target.base_url or ""),
        str(target.client_id or ""),
        str(target.auth_mode or ""),
        str(target.account_mode or ""),
        str(target.pinned_account_id or ""),
        cred_hash,
        str(rt.cfg.tts.model or ""),
        str(rt.cfg.tts.voice or ""),
        str(getattr(rt.cfg.tts, "speed", "") or ""),
        str(getattr(getattr(rt.cfg, "media", None), "ffmpeg_bin", "ffmpeg") or "ffmpeg"),
    )
    lock = getattr(rt, "_lock", None) or _SLOT_PROVIDER_FALLBACK_LOCK
    http_post = getattr(rt, "_tts_http_post", None)
    with lock:
        pool: OrderedDict[tuple[str, ...], VertexGeminiTtsProvider] | None = getattr(rt, "_slot_gemini_tts_providers", None)
        if pool is None:
            pool = OrderedDict()
            setattr(rt, "_slot_gemini_tts_providers", pool)
        prov = pool.get(pool_key)
        if prov is not None and prov._custom_http_post is http_post:
            pool.move_to_end(pool_key)
            return prov
        prov = _build_slot_gemini_tts_provider(rt, target)
        pool[pool_key] = prov
        pool.move_to_end(pool_key)
        while len(pool) > _SLOT_PROVIDER_POOL_MAX:
            pool.popitem(last=False)
        return prov


def synthesize_byok_gemini_tts(rt: Any, chunk_text: str, params: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """Synthesize a single h2tts chunk through user vault TTS slot (AI Studio / cmsgw / Vertex SA)."""
    target = params.get("_tts_target")
    if target is not None and getattr(target, "mode", "") in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth"):
        return _get_slot_gemini_tts_provider(rt, target).synthesize_tts(chunk_text, params)
    return get_byok_gemini_tts_provider(rt).synthesize_tts(chunk_text, params)


def resolve_tts_fingerprint(rt: Any, *, user_id: str, devid: str = "") -> tuple[str, str, float, str]:
    """Return effective (provider, voice, speed, slot_id) for cache-key fingerprinting."""
    clean_devid = (devid or "").strip()
    policy = rt.settings.get_settings_for_user(user_id=user_id, devid=clean_devid) if clean_devid else None
    eff_voice = (policy.tts_voice if policy else rt.cfg.tts.voice) or "Kore"
    eff_speed = float(policy.tts_speed if policy and policy.tts_speed is not None else (rt.cfg.tts.speed or 1.0))
    eff_prov = normalize_tts_provider(policy.tts_provider if policy else "sherpa_local", strict=False)
    eff_slot = (policy.tts_slot_id if policy else "none") or "none"
    return eff_prov, eff_voice, eff_speed, eff_slot


def synthesize_tts_preview(
    rt: Any,
    *,
    user_id: str,
    host_quota_entitled: bool,
    devid: str = "",
    voice: str = "",
    speed: Any = None,
    tts_provider: str = "",
    tts_slot_id: str = "",
    text: str = "",
    max_text_len: int = 80,
) -> tuple[bytes, str, dict[str, Any]]:
    """Validate inputs, enforce A5 quota isolation, and synthesize playable preview audio."""
    clean_devid = (devid or "").strip()
    policy = rt.settings.get_settings_for_user(user_id=user_id, devid=clean_devid) if clean_devid else None

    raw_text = _PREVIEW_CONTROL_CHARS_RX.sub("", str(text or "")).strip() or DEFAULT_TTS_PREVIEW_TEXT
    cap = max(1, int(max_text_len or 80))
    if len(raw_text) > cap:
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"preview text must be <= {cap} characters")

    eff_voice = (voice or "").strip() or (policy.tts_voice if policy else rt.cfg.tts.voice) or "Kore"
    if not VOICE_RX.match(eff_voice):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "voice must match [A-Za-z0-9_-]{1,64}")

    if speed is None or speed == "":
        eff_speed = policy.tts_speed if policy and policy.tts_speed is not None else (rt.cfg.tts.speed or 1.0)
    elif isinstance(speed, bool):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be a number")
    else:
        try:
            eff_speed = float(speed)
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be a number") from exc
        if not (0.5 <= eff_speed <= 2.0):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "speed must be within 0.5..2.0")

    req_prov_raw = (tts_provider or "").strip()
    eff_req_prov = normalize_tts_provider(req_prov_raw if req_prov_raw else (policy.tts_provider if policy else "sherpa_local"), strict=True)
    eff_slot_id = (tts_slot_id or "").strip() or (policy.tts_slot_id if policy else "none")
    target = (
        rt.quota.resolve_tts_target(clean_devid, requested_provider=eff_req_prov, tts_slot_id=eff_slot_id)
        if clean_devid
        else rt.quota.resolve_tts_target_for_user(
            user_id=user_id, host_quota_entitled=host_quota_entitled, requested_provider=eff_req_prov, tts_slot_id=eff_slot_id
        )
    )

    try:
        if target.mode == "byok_gemini_ai_studio":
            prov = get_byok_gemini_tts_provider(rt)
            res = prov.synthesize_pcm(raw_text, voice=eff_voice, speed=eff_speed, byok_api_key=target.api_key, byok_base_url=target.base_url)
            pcm_bytes, engine_name = res.pcm_s16le_16k, res.engine
        elif target.mode in ("slot_cmsgw_relay", "slot_gcp_vertex", "slot_vertex_oauth"):
            prov = _build_slot_gemini_tts_provider(rt, target)
            res = prov.synthesize_pcm(raw_text, voice=eff_voice, speed=eff_speed)
            pcm_bytes, engine_name = res.pcm_s16le_16k, res.engine
        else:
            prov = get_host_tts_provider(rt)
            if hasattr(prov, "synthesize_pcm"):
                res = prov.synthesize_pcm(raw_text, voice=eff_voice, speed=eff_speed)
                pcm_bytes, engine_name = res.pcm_s16le_16k, res.engine
            else:
                pcm_bytes = prov.synthesize(raw_text, {"_voice": eff_voice, "_speed": eff_speed, "_probe": True})
                engine_name = getattr(prov, "name", "host")
    except TtsProviderError as exc:
        safe_msg = redact_secret(redact_secret(exc.message, target.api_key), getattr(target, "refresh_token", ""))
        raise PortalError(f"TTS_PREVIEW_{exc.code.upper()}", f"語音試聽合成失敗：{safe_msg}", http_status=502) from exc

    audio_bytes, ctype = pcm16_to_audio_response(pcm_bytes, sample_rate=getattr(prov, "sample_rate", SAMPLE_RATE))
    meta = {"mode": target.mode, "voice": eff_voice, "speed": eff_speed, "provider_id": target.provider_id, "slot_id": eff_slot_id, "engine": engine_name}
    return audio_bytes, ctype, meta


__all__ = [
    "DEFAULT_TTS_PREVIEW_TEXT",
    "get_byok_gemini_tts_provider",
    "get_host_tts_provider",
    "pcm16_to_audio_response",
    "resolve_tts_fingerprint",
    "synthesize_byok_gemini_tts",
    "synthesize_tts_preview",
]
