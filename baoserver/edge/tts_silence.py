"""Ephemeral open-mic trailing silence, cold-start leading silence, and PCM/Kratos padding helpers."""
from __future__ import annotations

from collections import deque
import os
import threading
import time
from typing import Any

from baoserver.codec.kratos_opus import (
    KRATOS_HEADER,
    SAMPLE_RATE,
    append_kratos_trailing_silence,
    prepend_kratos_leading_silence,
)

OPEN_MIC_TRAILING_SILENCE_S = 0.7
OPEN_MIC_SILENCE_TTL_S = 30.0
DEFAULT_COLD_START_LEADING_SILENCE_MS = 1200
DEFAULT_COLD_START_IDLE_S = 3.0

_PENDING_LOCK = threading.Lock()
_PENDING_OPEN_MIC_SILENCE: deque[tuple[str, str, float, float]] = deque(maxlen=64)
_LAST_PLAYBACK_LOCK = threading.Lock()
_LAST_PLAYBACK_TS: dict[str, float] = {}


def env_cold_start_leading_silence_ms() -> int:
    raw = os.environ.get("BAOSERVER_TTS_COLD_START_PAD_MS", "").strip()
    if raw:
        try:
            return max(0, min(10000, int(raw)))
        except ValueError:
            pass
    return DEFAULT_COLD_START_LEADING_SILENCE_MS


def env_cold_start_idle_s() -> float:
    raw = os.environ.get("BAOSERVER_TTS_COLD_START_IDLE_S", "").strip()
    if raw:
        try:
            return max(0.0, min(3600.0, float(raw)))
        except ValueError:
            pass
    return DEFAULT_COLD_START_IDLE_S


def clear_open_mic_silence() -> None:
    """Clear all pending open-mic trailing silence markers."""
    with _PENDING_LOCK:
        _PENDING_OPEN_MIC_SILENCE.clear()


def clear_device_playback_history() -> None:
    """Clear per-device last playback timestamps used for cold-start detection."""
    with _LAST_PLAYBACK_LOCK:
        _LAST_PLAYBACK_TS.clear()


def check_cold_start_silence(
    devid: str,
    *,
    idle_s: float,
    leading_silence_s: float,
    now: float | None = None,
) -> float:
    """Return leading silence seconds if device has been idle >= idle_s (or unseen), else 0.0."""
    dur = max(0.0, float(leading_silence_s))
    if dur <= 0.0:
        return 0.0
    clean_dev = (devid or "").strip() or "_default"
    cur = time.monotonic() if now is None else float(now)
    thresh = max(0.0, float(idle_s))
    with _LAST_PLAYBACK_LOCK:
        last_ts = _LAST_PLAYBACK_TS.get(clean_dev)
    if last_ts is None or (cur - last_ts) >= thresh:
        return dur
    return 0.0


def touch_device_playback(devid: str, *, now: float | None = None) -> None:
    """Record a completed TTS playback chunk timestamp for cold-start tracking."""
    clean_dev = (devid or "").strip() or "_default"
    cur = time.monotonic() if now is None else float(now)
    with _LAST_PLAYBACK_LOCK:
        _LAST_PLAYBACK_TS[clean_dev] = cur
        if len(_LAST_PLAYBACK_TS) > 512:
            oldest = min(_LAST_PLAYBACK_TS, key=_LAST_PLAYBACK_TS.get)  # type: ignore[arg-type]
            _LAST_PLAYBACK_TS.pop(oldest, None)


def record_open_mic_silence(
    text: str,
    *,
    devid: str = "",
    ttl_s: float = OPEN_MIC_SILENCE_TTL_S,
    silence_s: float = OPEN_MIC_TRAILING_SILENCE_S,
) -> None:
    """Record a short-lived marker so the matching /text2audio reply gets trailing silence."""
    clean = (text or "").strip()
    dur = max(0.0, float(silence_s))
    if not clean or dur <= 0:
        return
    exp = time.monotonic() + max(1.0, float(ttl_s))
    clean_dev = (devid or "").strip()
    with _PENDING_LOCK:
        _PENDING_OPEN_MIC_SILENCE.append((clean, clean_dev, dur, exp))


def pop_open_mic_silence(text: str, *, devid: str = "") -> float:
    """Consume a pending open-mic silence marker for (text, devid); returns seconds (0.0 on miss)."""
    clean = (text or "").strip()
    if not clean:
        return 0.0
    clean_dev = (devid or "").strip()
    now = time.monotonic()
    with _PENDING_LOCK:
        active = [item for item in _PENDING_OPEN_MIC_SILENCE if item[3] > now]
        match_idx: int | None = None
        if clean_dev:
            for idx, (item_text, item_dev, _, _) in enumerate(active):
                if item_text == clean and item_dev == clean_dev:
                    match_idx = idx
                    break
        if match_idx is None:
            for idx, (item_text, item_dev, _, _) in enumerate(active):
                if item_text == clean and (not item_dev or not clean_dev):
                    match_idx = idx
                    break
        matched_s = 0.0
        if match_idx is not None:
            matched_s = float(active[match_idx][2])
            active.pop(match_idx)
        _PENDING_OPEN_MIC_SILENCE.clear()
        _PENDING_OPEN_MIC_SILENCE.extend(active)
        return matched_s


def _pad_audio_silence(
    audio: bytes,
    meta: dict[str, Any],
    *,
    aue: str,
    silence_s: float,
    sample_rate: int,
    position: str,
) -> tuple[bytes, dict[str, Any]]:
    dur = max(0.0, float(silence_s))
    if dur <= 0 or not audio:
        return audio, meta
    out_meta = dict(meta)
    meta_key = "leading_silence_ms" if position == "leading" else "trailing_silence_ms"
    eff_aue = str(aue or "2")
    if eff_aue == "2":
        if not audio.startswith(KRATOS_HEADER):
            return audio, meta
        kratos_fn = prepend_kratos_leading_silence if position == "leading" else append_kratos_trailing_silence
        padded, pad_meta = kratos_fn(audio, dur)
        if pad_meta["added_frames"] > 0:
            if isinstance(out_meta.get("opus_frames"), int):
                out_meta["opus_frames"] += pad_meta["added_frames"]
            if isinstance(out_meta.get("pcm_samples"), int):
                out_meta["pcm_samples"] += pad_meta["added_samples"]
            out_meta["opus_bytes"] = len(padded)
            out_meta[meta_key] = pad_meta["silence_ms"]
        return padded, out_meta

    rate = max(8000, int(sample_rate or SAMPLE_RATE))
    n_samples = int(round(rate * dur))
    if n_samples <= 0:
        return audio, meta
    sil_bytes = b"\x00\x00" * n_samples
    padded = (sil_bytes + audio) if position == "leading" else (audio + sil_bytes)
    if isinstance(out_meta.get("pcm_samples"), int):
        out_meta["pcm_samples"] += n_samples
    out_meta["pcm_bytes"] = len(padded)
    out_meta[meta_key] = int(round(n_samples * 1000.0 / rate))
    return padded, out_meta


def prepend_leading_silence(
    audio: bytes,
    meta: dict[str, Any],
    *,
    aue: str,
    silence_s: float,
    sample_rate: int = SAMPLE_RATE,
) -> tuple[bytes, dict[str, Any]]:
    """Prepend leading silence to Kratos Opus (aue=='2') or s16le PCM audio and update metadata."""
    return _pad_audio_silence(audio, meta, aue=aue, silence_s=silence_s, sample_rate=sample_rate, position="leading")


def apply_trailing_silence(
    audio: bytes,
    meta: dict[str, Any],
    *,
    aue: str,
    silence_s: float,
    sample_rate: int = SAMPLE_RATE,
) -> tuple[bytes, dict[str, Any]]:
    """Append trailing silence to Kratos Opus (aue=='2') or s16le PCM audio and update metadata."""
    return _pad_audio_silence(audio, meta, aue=aue, silence_s=silence_s, sample_rate=sample_rate, position="trailing")
