"""Windowed-sinc PCM resampler and Vertex inline audio payload extractor (A32)."""
from __future__ import annotations

import array
import base64
import math
import re
from typing import Any

from baoserver.codec.kratos_opus import FRAME_SAMPLES, SAMPLE_RATE
from baoserver.providers.tts.base import TtsProviderError

_RATE_RX = re.compile(r"rate=(\d+)", re.IGNORECASE)
_CH_RX = re.compile(r"channels=(\d+)", re.IGNORECASE)
_RESAMPLE_HALF_WIDTH = 16

try:
    import numpy as _np  # type: ignore
except ImportError:
    _np = None


def _build_sinc_kernel(frac: float, half_width: int, cutoff: float) -> tuple[float, ...]:
    taps: list[float] = []
    n_taps = 2 * half_width + 1
    for k in range(-half_width, half_width + 1):
        x = k - frac
        sinc_v = 2.0 * cutoff if abs(x) < 1e-12 else math.sin(2.0 * math.pi * cutoff * x) / (math.pi * x)
        w_pos = (k + half_width) / float(n_taps - 1)
        win = 0.42 - 0.5 * math.cos(2.0 * math.pi * w_pos) + 0.08 * math.cos(4.0 * math.pi * w_pos)
        taps.append(sinc_v * win)
    total = sum(taps) or 1.0
    return tuple(t / total for t in taps)


_KERNEL_24_TO_16_P0 = _build_sinc_kernel(0.0, _RESAMPLE_HALF_WIDTH, 0.30)
_KERNEL_24_TO_16_P1 = _build_sinc_kernel(0.5, _RESAMPLE_HALF_WIDTH, 0.30)


def _pad_frame_bytes(pcm: bytes, pad_to_frame: int) -> bytes:
    if pad_to_frame and (rem := (-(len(pcm) // 2)) % pad_to_frame):
        return pcm + (b"\x00\x00" * rem)
    return pcm


def resample_pcm_s16le(
    pcm_bytes: bytes, src_rate: int, dst_rate: int = SAMPLE_RATE, *, pad_to_frame: int = FRAME_SAMPLES,
) -> bytes:
    """Resample mono s16le PCM from `src_rate` to `dst_rate` using windowed-sinc FIR."""
    if not pcm_bytes or len(pcm_bytes) % 2 != 0:
        raise TtsProviderError("bad_payload", f"invalid s16le PCM length: {len(pcm_bytes)}", provider="vertex_gemini")
    if src_rate <= 0 or dst_rate <= 0:
        raise TtsProviderError("bad_payload", f"invalid sample rates: {src_rate} -> {dst_rate}", provider="vertex_gemini")
    if src_rate == dst_rate:
        return _pad_frame_bytes(pcm_bytes, pad_to_frame)

    n_in = len(pcm_bytes) // 2
    n_out = max(1, int(round(n_in * dst_rate / float(src_rate))))
    hw = _RESAMPLE_HALF_WIDTH

    if _np is not None and src_rate == 24000 and dst_rate == 16000:
        src = _np.frombuffer(pcm_bytes, dtype="<i2").astype(_np.float64)
        padded = _np.pad(src, (hw, hw + 2), mode="constant")
        k0, k1 = _np.array(_KERNEL_24_TO_16_P0, dtype=_np.float64), _np.array(_KERNEL_24_TO_16_P1, dtype=_np.float64)
        n_even, n_odd = (n_out + 1) // 2, n_out // 2
        out_f = _np.empty(n_out, dtype=_np.float64)
        taps_idx = _np.arange(2 * hw + 1)[None, :]
        if n_even:
            out_f[0::2] = padded[(_np.arange(n_even) * 3)[:, None] + taps_idx] @ k0
        if n_odd:
            out_f[1::2] = padded[(_np.arange(n_odd) * 3 + 1)[:, None] + taps_idx] @ k1
        out_i = _np.clip(_np.rint(out_f), -32768, 32767).astype("<i2")
        if pad_to_frame and (rem := (-len(out_i)) % pad_to_frame):
            out_i = _np.concatenate([out_i, _np.zeros(rem, dtype="<i2")])
        return out_i.tobytes()

    src_arr = array.array("h")
    src_arr.frombytes(pcm_bytes)
    out_arr = array.array("h")
    ratio = src_rate / float(dst_rate)
    cutoff = 0.45 * min(src_rate, dst_rate) / float(src_rate)
    for j in range(n_out):
        if src_rate == 24000 and dst_rate == 16000:
            center = ((j >> 1) * 3) if (j & 1) == 0 else ((j >> 1) * 3 + 1)
            kern = _KERNEL_24_TO_16_P0 if (j & 1) == 0 else _KERNEL_24_TO_16_P1
        else:
            pos = j * ratio
            center = int(math.floor(pos))
            kern = _build_sinc_kernel(pos - center, hw, cutoff)
        acc = sum(src_arr[center + k_idx - hw] * w for k_idx, w in enumerate(kern) if 0 <= (center + k_idx - hw) < n_in)
        out_arr.append(max(-32768, min(32767, int(round(acc)))))
    if pad_to_frame and (rem := (-len(out_arr)) % pad_to_frame):
        out_arr.extend([0] * rem)
    return out_arr.tobytes()


def parse_vertex_tts_response(payload: dict[str, Any]) -> tuple[bytes, int, str]:
    """Extract (raw_pcm_bytes, sample_rate, mime_type) from a Vertex generateContent payload."""
    if not isinstance(payload, dict):
        raise TtsProviderError("bad_payload", "Vertex response is not a JSON object", provider="vertex_gemini")
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        block = (payload.get("promptFeedback") or {}).get("blockReason")
        msg = f"Vertex response has no candidates (blockReason={block!r})" if block else "Vertex response has no candidates"
        raise TtsProviderError("bad_payload", msg, provider="vertex_gemini")

    for cand in candidates:
        for part in ((cand or {}).get("content") or {}).get("parts") or []:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict) or not (b64_data := inline.get("data")):
                continue
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
            low_mime = mime.lower()
            if "audio/l16" not in low_mime and "audio/pcm" not in low_mime:
                raise TtsProviderError("bad_payload", f"unsupported Vertex TTS mimeType: {mime!r}", provider="vertex_gemini")
            if (ch_m := _CH_RX.search(mime)) and int(ch_m.group(1)) != 1:
                raise TtsProviderError("bad_payload", f"expected mono audio, got channels={ch_m.group(1)}", provider="vertex_gemini")
            rate = int(rate_m.group(1)) if (rate_m := _RATE_RX.search(mime)) else 24000
            try:
                raw_pcm = base64.b64decode(b64_data, validate=True)
            except Exception as e:
                raise TtsProviderError("bad_payload", f"invalid base64 audio payload: {e}", provider="vertex_gemini") from e
            if not raw_pcm or len(raw_pcm) % 2 != 0:
                raise TtsProviderError("bad_payload", f"invalid PCM byte length: {len(raw_pcm)}", provider="vertex_gemini")
            return raw_pcm, rate, mime

    raise TtsProviderError("bad_payload", "Vertex response contained no inline audio part", provider="vertex_gemini")


__all__ = ["_build_sinc_kernel", "parse_vertex_tts_response", "resample_pcm_s16le"]
