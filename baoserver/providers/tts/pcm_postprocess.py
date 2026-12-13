"""PCM post-processing helpers for Vertex Gemini TTS: silence trimming & tempo scaling."""
from __future__ import annotations

import array
import math
import shutil
import subprocess
from typing import Any

from baoserver.codec.kratos_opus import FRAME_SAMPLES, SAMPLE_RATE
from baoserver.providers.tts.base import TtsProviderError

MIN_TTS_SPEED = 0.5
MAX_TTS_SPEED = 2.0


def resolve_tts_speed(speed: float | None, default_speed: float | None = None) -> float:
    """Validate and clamp TTS speed into [0.5, 2.0]; returns 1.0 when unset."""
    raw = default_speed if speed is None else speed
    if raw is None or raw == "":
        return 1.0
    if isinstance(raw, bool):
        raise TtsProviderError("invalid_speed", "tts_speed must be a finite number", provider="vertex_gemini")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise TtsProviderError("invalid_speed", f"invalid tts_speed: {raw!r}", provider="vertex_gemini") from exc
    if not math.isfinite(val) or val <= 0.0:
        raise TtsProviderError("invalid_speed", f"invalid tts_speed: {raw!r}", provider="vertex_gemini")
    return max(MIN_TTS_SPEED, min(MAX_TTS_SPEED, val))


def _pad_pcm_to_frame(pcm: bytes, pad_to_frame: int = FRAME_SAMPLES) -> bytes:
    if pad_to_frame > 0 and (rem := (-(len(pcm) // 2)) % pad_to_frame):
        return pcm + (b"\x00\x00" * rem)
    return pcm


def trim_excessive_silence_pcm(
    pcm_16k: bytes,
    *,
    sample_rate: int = SAMPLE_RATE,
    silence_rms_thresh: float = 80.0,
    silence_peak_thresh: int = 200,
    lead_keep_ms: int = 40,
    trail_keep_ms: int = 40,
    max_internal_gap_ms: int = 800,
    collapse_gap_ms: int = 350,
    pad_to_frame: int = FRAME_SAMPLES,
) -> tuple[bytes, dict[str, int]]:
    """Trim dead leading/trailing silence and collapse >800ms internal gaps without clipping speech."""
    if not pcm_16k or len(pcm_16k) % 2 != 0:
        return pcm_16k, {"trimmed_ms": 0}
    n_samples = len(pcm_16k) // 2
    win = max(1, int(sample_rate // 100))  # 10 ms analysis window
    n_wins = n_samples // win
    if n_wins <= 0:
        return pcm_16k, {"trimmed_ms": 0}

    samples = array.array("h")
    samples.frombytes(pcm_16k)
    active: list[bool] = []
    for w_idx in range(n_wins):
        start = w_idx * win
        seg = samples[start : start + win]
        peak = 0
        sq_sum = 0.0
        for s in seg:
            av = abs(s)
            if av > peak:
                peak = av
            sq_sum += s * s
        rms = math.sqrt(sq_sum / win)
        active.append(rms > silence_rms_thresh or peak > silence_peak_thresh)

    active_idxs = [i for i, flag in enumerate(active) if flag]
    if not active_idxs:
        return pcm_16k, {"trimmed_ms": 0}

    lead_keep = max(0, lead_keep_ms // 10)
    trail_keep = max(0, trail_keep_ms // 10)
    max_gap = max(1, max_internal_gap_ms // 10)
    collapse_gap = max(1, min(max_gap, collapse_gap_ms // 10))

    start_w = max(0, active_idxs[0] - lead_keep)
    end_w = min(n_wins, active_idxs[-1] + 1 + trail_keep)

    kept_ranges: list[tuple[int, int]] = []
    idx = start_w
    while idx < end_w:
        if active[idx]:
            run_start = idx
            while idx < end_w and active[idx]:
                idx += 1
            kept_ranges.append((run_start * win, idx * win))
            continue
        gap_start = idx
        while idx < end_w and not active[idx]:
            idx += 1
        gap_len = idx - gap_start
        if gap_len <= max_gap:
            kept_ranges.append((gap_start * win, idx * win))
        else:
            head_w = collapse_gap // 2
            tail_w = collapse_gap - head_w
            kept_ranges.append((gap_start * win, (gap_start + head_w) * win))
            kept_ranges.append(((idx - tail_w) * win, idx * win))

    out = bytearray()
    raw_view = memoryview(pcm_16k)
    for s_off, e_off in kept_ranges:
        out.extend(raw_view[s_off * 2 : e_off * 2])
    if end_w == n_wins and (n_samples % win):
        out.extend(raw_view[(n_wins * win) * 2 :])

    aligned = _pad_pcm_to_frame(bytes(out), pad_to_frame)
    trimmed_samples = max(0, n_samples - (len(aligned) // 2))
    return aligned, {"trimmed_ms": int(round(trimmed_samples * 1000.0 / sample_rate))}


def _wsola_time_scale(pcm_16k: bytes, speed: float, sample_rate: int) -> bytes:
    """Pure-Python pitch-preserving overlap-add time scaler (fallback when ffmpeg is absent)."""
    src = array.array("h")
    src.frombytes(pcm_16k)
    n_in = len(src)
    win = max(160, int(round(sample_rate * 0.04)))  # 40 ms Hann window
    if win % 2:
        win += 1
    syn_hop = win // 2
    ana_hop = max(1, int(round(syn_hop * speed)))
    if n_in <= win:
        return pcm_16k

    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / win)) for i in range(win)]
    n_out = max(win, int(round(n_in / speed)))
    out_acc = [0.0] * (n_out + win)
    win_sum = [0.0] * (n_out + win)

    in_pos = 0
    out_pos = 0
    while in_pos + win <= n_in and out_pos < n_out:
        for j in range(win):
            w = hann[j]
            out_acc[out_pos + j] += src[in_pos + j] * w
            win_sum[out_pos + j] += w
        in_pos += ana_hop
        out_pos += syn_hop

    out = array.array("h")
    for k in range(n_out):
        norm = win_sum[k]
        val = out_acc[k] / norm if norm > 1e-6 else 0.0
        out.append(max(-32768, min(32767, int(round(val)))))
    return out.tobytes()


def adjust_pcm_tempo(
    pcm_16k: bytes,
    speed: float,
    *,
    sample_rate: int = SAMPLE_RATE,
    ffmpeg_bin: str = "ffmpeg",
    pad_to_frame: int = FRAME_SAMPLES,
) -> tuple[bytes, str]:
    """Apply pitch-preserving tempo adjustment when speed != 1.0; returns (pcm_bytes, engine)."""
    if abs(speed - 1.0) <= 1e-3:
        return _pad_pcm_to_frame(pcm_16k, pad_to_frame), "none"

    exe = shutil.which(ffmpeg_bin) if (ffmpeg_bin or "").strip() else None
    if exe:
        cmd = [
            exe, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
            "-filter:a", f"atempo={speed:.4f}",
            "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "pipe:1",
        ]
        try:
            proc = subprocess.run(cmd, input=pcm_16k, capture_output=True, timeout=5.0, check=False)
        except Exception as exc:
            raise TtsProviderError("tempo_failed", f"ffmpeg atempo execution failed: {exc}", provider="vertex_gemini") from exc
        if proc.returncode != 0 or not proc.stdout or len(proc.stdout) % 2 != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()[:200] if proc.stderr else f"rc={proc.returncode}"
            raise TtsProviderError("tempo_failed", f"ffmpeg atempo failed: {detail}", provider="vertex_gemini")
        return _pad_pcm_to_frame(proc.stdout, pad_to_frame), "ffmpeg_atempo"

    scaled = _wsola_time_scale(pcm_16k, speed, sample_rate)
    return _pad_pcm_to_frame(scaled, pad_to_frame), "wsola_py"


__all__ = [
    "MAX_TTS_SPEED",
    "MIN_TTS_SPEED",
    "adjust_pcm_tempo",
    "resolve_tts_speed",
    "trim_excessive_silence_pcm",
]
