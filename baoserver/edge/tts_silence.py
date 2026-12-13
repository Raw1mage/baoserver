"""Ephemeral open-mic trailing silence markers and audio padding helpers for h2tts."""
from __future__ import annotations

from collections import deque
import threading
import time
from typing import Any

from baoserver.codec.kratos_opus import KRATOS_HEADER, SAMPLE_RATE, append_kratos_trailing_silence

OPEN_MIC_TRAILING_SILENCE_S = 0.7
OPEN_MIC_SILENCE_TTL_S = 30.0

_PENDING_LOCK = threading.Lock()
_PENDING_OPEN_MIC_SILENCE: deque[tuple[str, str, float, float]] = deque(maxlen=64)


def clear_open_mic_silence() -> None:
    """Clear all pending open-mic trailing silence markers."""
    with _PENDING_LOCK:
        _PENDING_OPEN_MIC_SILENCE.clear()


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


def apply_trailing_silence(
    audio: bytes,
    meta: dict[str, Any],
    *,
    aue: str,
    silence_s: float,
    sample_rate: int = SAMPLE_RATE,
) -> tuple[bytes, dict[str, Any]]:
    """Append trailing silence to Kratos Opus (aue=='2') or s16le PCM audio and update metadata."""
    dur = max(0.0, float(silence_s))
    if dur <= 0 or not audio:
        return audio, meta
    out_meta = dict(meta)
    eff_aue = str(aue or "2")
    if eff_aue == "2":
        if not audio.startswith(KRATOS_HEADER):
            return audio, meta
        padded, pad_meta = append_kratos_trailing_silence(audio, dur)
        if pad_meta["added_frames"] > 0:
            if "opus_frames" in out_meta and isinstance(out_meta["opus_frames"], int):
                out_meta["opus_frames"] += pad_meta["added_frames"]
            if "pcm_samples" in out_meta and isinstance(out_meta["pcm_samples"], int):
                out_meta["pcm_samples"] += pad_meta["added_samples"]
            out_meta["opus_bytes"] = len(padded)
            out_meta["trailing_silence_ms"] = pad_meta["silence_ms"]
        return padded, out_meta

    rate = max(8000, int(sample_rate or SAMPLE_RATE))
    n_samples = int(round(rate * dur))
    if n_samples <= 0:
        return audio, meta
    padded = audio + (b"\x00\x00" * n_samples)
    if "pcm_samples" in out_meta and isinstance(out_meta["pcm_samples"], int):
        out_meta["pcm_samples"] += n_samples
    out_meta["pcm_bytes"] = len(padded)
    out_meta["trailing_silence_ms"] = int(round(n_samples * 1000.0 / rate))
    return padded, out_meta
