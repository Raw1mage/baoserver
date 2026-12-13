"""Kratos Opus codec module (docs/reverse-engineering/h2tts-kratos-opus.md, protocol-notes §9).

Container layout:
  offset 0..3 : 44 00 00 00  (4-byte stream header)
  frames      : >I plen      (big-endian uint32; <= 320 bytes required by decodeOPUS alloca(320))
                >I rng       (big-endian uint32; 0 when encoded)
                plen bytes   (raw 16 kHz mono Opus packet, 20 ms = 320 PCM samples)
"""
from __future__ import annotations

import ctypes
import ctypes.util
import math
import struct
import threading

KRATOS_HEADER = b"\x44\x00\x00\x00"
SAMPLE_RATE = 16000
CHANNELS = 1
FRAME_SAMPLES = 320  # 20 ms at 16 kHz
MAX_TTS_PACKET_BYTES = 320  # libKratosCodec.so sub_2ce7c alloca(320) stack limit
MAX_UPLINK_PACKET_BYTES = 1500
_OPUS_MAX_FRAME_SAMPLES = 5760

_LIBOPUS = None
_LIBOPUS_LOCK = threading.Lock()
_SILENT_FRAMES_LOCK = threading.Lock()
_SILENT_FRAMES_CACHE: dict[tuple[int, int], bytes] = {}


def get_libopus():
    """Load system libopus shared library and configure ctypes signatures."""
    global _LIBOPUS
    if _LIBOPUS is not None:
        return _LIBOPUS
    with _LIBOPUS_LOCK:
        if _LIBOPUS is None:
            path = ctypes.util.find_library("opus")
            if not path:
                raise RuntimeError("libopus shared library not found")
            lib = ctypes.CDLL(path)
            lib.opus_encoder_create.argtypes = [
                ctypes.c_int32,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.opus_encoder_create.restype = ctypes.c_void_p
            lib.opus_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
            lib.opus_encoder_ctl.restype = ctypes.c_int
            lib.opus_encode.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int16),
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int32,
            ]
            lib.opus_encode.restype = ctypes.c_int32
            lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
            lib.opus_decoder_create.argtypes = [
                ctypes.c_int32,
                ctypes.c_int,
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.opus_decoder_create.restype = ctypes.c_void_p
            lib.opus_decode.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                ctypes.c_int32,
                ctypes.POINTER(ctypes.c_int16),
                ctypes.c_int,
                ctypes.c_int,
            ]
            lib.opus_decode.restype = ctypes.c_int
            lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
            _LIBOPUS = lib
    return _LIBOPUS


def encode_kratos_opus(
    pcm_bytes: bytes,
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
    bitrate: int = 32000,
) -> tuple[bytes, dict]:
    """Encode 16 kHz mono s16le PCM into a Kratos Opus container."""
    if sample_rate != SAMPLE_RATE or channels != CHANNELS:
        raise ValueError("Kratos decodeOPUS requires 16000 Hz mono")
    if len(pcm_bytes) % 2 != 0:
        pcm_bytes = pcm_bytes[:-1]
    frame_bytes = FRAME_SAMPLES * 2
    rem = len(pcm_bytes) % frame_bytes
    if rem:
        pcm_bytes = pcm_bytes + b"\x00" * (frame_bytes - rem)
    lib = get_libopus()
    err = ctypes.c_int(0)
    enc = lib.opus_encoder_create(SAMPLE_RATE, CHANNELS, 2049, ctypes.byref(err))  # OPUS_APPLICATION_AUDIO
    if not enc or err.value != 0:
        raise RuntimeError(f"opus_encoder_create failed: {err.value}")
    try:
        lib.opus_encoder_ctl(enc, 4002, bitrate)  # OPUS_SET_BITRATE
        lib.opus_encoder_ctl(enc, 4006, 0)        # OPUS_SET_VBR = 0 (CBR)
        lib.opus_encoder_ctl(enc, 4010, 10)       # OPUS_SET_COMPLEXITY = 10
        out_pkt = ctypes.create_string_buffer(MAX_TTS_PACKET_BYTES)
        parts = [KRATOS_HEADER]
        frames = 0
        for off in range(0, len(pcm_bytes), frame_bytes):
            chunk = pcm_bytes[off : off + frame_bytes]
            arr = (ctypes.c_int16 * FRAME_SAMPLES).from_buffer_copy(chunk)
            nb = lib.opus_encode(enc, arr, FRAME_SAMPLES, out_pkt, MAX_TTS_PACKET_BYTES)
            if nb <= 0 or nb > MAX_TTS_PACKET_BYTES:
                raise RuntimeError(f"opus_encode returned invalid packet length {nb}")
            parts.append(struct.pack(">II", nb, 0) + out_pkt.raw[:nb])
            frames += 1
        blob = b"".join(parts)
        return blob, {
            "opus_frames": frames,
            "opus_bytes": len(blob),
            "pcm_samples": len(pcm_bytes) // 2,
        }
    finally:
        lib.opus_encoder_destroy(enc)


def decode_kratos_opus(
    blob: bytes,
    *,
    require_header: bool = True,
    max_plen: int = MAX_UPLINK_PACKET_BYTES,
) -> tuple[bytes, dict | None]:
    """Decode Kratos-framed 16 kHz mono Opus -> (pcm_s16le, meta|None)."""
    if not blob or len(blob) < 12:
        return b"", None
    if require_header and blob[:4] != KRATOS_HEADER:
        return b"", None
    plen0, _ = struct.unpack_from(">II", blob, 4)
    if not (1 <= plen0 <= max_plen and 12 + plen0 <= len(blob)):
        return b"", None
    try:
        lib = get_libopus()
    except RuntimeError:
        return b"", None
    err = ctypes.c_int(0)
    dec = lib.opus_decoder_create(SAMPLE_RATE, CHANNELS, ctypes.byref(err))
    if not dec or err.value != 0:
        return b"", None
    pcm_buf = (ctypes.c_int16 * _OPUS_MAX_FRAME_SAMPLES)()
    chunks: list[bytes] = []
    frames, samples, off = 0, 0, 4
    try:
        while off + 8 <= len(blob):
            plen, _ = struct.unpack_from(">II", blob, off)
            if not (1 <= plen <= max_plen and off + 8 + plen <= len(blob)):
                break
            n = lib.opus_decode(dec, blob[off + 8 : off + 8 + plen], plen, pcm_buf, _OPUS_MAX_FRAME_SAMPLES, 0)
            if n > 0:
                chunks.append(ctypes.string_at(pcm_buf, n * 2))
                frames += 1
                samples += n
            off += 8 + plen
    finally:
        lib.opus_decoder_destroy(dec)
    if frames == 0 or samples == 0:
        return b"", None
    return b"".join(chunks), {"opus_frames": frames, "pcm_samples": samples}


decode_to_pcm = decode_kratos_opus


def decode_opus_rms(audio: bytes) -> dict | None:
    """Decode uplink 4B-hdr + (>II plen, rng + Opus packet) at 16 kHz mono; return RMS metrics or None.

    Mirrors server/replica/h2asr.py:_decode_opus_rms (skips first 4B header without requiring 44 00 00 00).
    """
    if not audio or len(audio) < 12:
        return None
    plen0, _ = struct.unpack_from(">II", audio, 4)
    if not (1 <= plen0 <= MAX_UPLINK_PACKET_BYTES and 12 + plen0 <= len(audio)):
        return None
    try:
        lib = get_libopus()
    except RuntimeError:
        return None
    err = ctypes.c_int(0)
    dec = lib.opus_decoder_create(SAMPLE_RATE, CHANNELS, ctypes.byref(err))
    if not dec or err.value != 0:
        return None
    pcm_buf = (ctypes.c_int16 * _OPUS_MAX_FRAME_SAMPLES)()
    tot_sq, tot_n, peak, ok_frames, max_frm_rms = 0.0, 0, 0, 0, 0.0
    off = 4
    try:
        while off + 8 <= len(audio):
            plen, _ = struct.unpack_from(">II", audio, off)
            if not (1 <= plen <= MAX_UPLINK_PACKET_BYTES and off + 8 + plen <= len(audio)):
                break
            n = lib.opus_decode(dec, audio[off + 8 : off + 8 + plen], plen, pcm_buf, _OPUS_MAX_FRAME_SAMPLES, 0)
            if n > 0:
                ok_frames += 1
                fsq = 0.0
                for j in range(n):
                    v = pcm_buf[j]
                    fsq += v * v
                    av = abs(v)
                    if av > peak:
                        peak = av
                tot_sq += fsq
                tot_n += n
                frm_rms = math.sqrt(fsq / n)
                if frm_rms > max_frm_rms:
                    max_frm_rms = frm_rms
            off += 8 + plen
    finally:
        lib.opus_decoder_destroy(dec)
    if ok_frames == 0 or tot_n == 0:
        return None
    return {
        "codec": "opus_16k_mono",
        "opus_frames": ok_frames,
        "opus_samples": tot_n,
        "audio_duration_s": round(tot_n / float(SAMPLE_RATE), 3),
        "audio_rms": round(math.sqrt(tot_sq / tot_n), 1),
        "audio_max_frame_rms": round(max_frm_rms, 1),
        "audio_peak": peak,
    }


def parse_kratos_frames(blob: bytes, *, max_plen: int = MAX_TTS_PACKET_BYTES) -> list[tuple[int, int, bytes]]:
    """Parse and validate a strict Kratos Opus container (44 00 00 00 + >II plen/rng + pkt)."""
    if not blob or len(blob) < 5:
        raise ValueError(f"kratos opus too short: {len(blob)}")
    if blob[:4] != KRATOS_HEADER:
        raise ValueError(f"bad kratos opus header: {blob[:4].hex()} != 44000000")
    out: list[tuple[int, int, bytes]] = []
    off = 4
    while off < len(blob):
        if off + 8 > len(blob):
            raise ValueError(f"truncated frame header at offset {off}")
        plen, rng = struct.unpack_from(">II", blob, off)
        if not (1 <= plen <= max_plen):
            raise ValueError(f"frame {len(out)} plen={plen} outside 1..{max_plen}")
        if off + 8 + plen > len(blob):
            raise ValueError(f"frame {len(out)} truncated ({off + 8 + plen} > {len(blob)})")
        out.append((plen, rng, blob[off + 8 : off + 8 + plen]))
        off += 8 + plen
    if not out:
        raise ValueError("kratos opus container has zero frames")
    return out


def _get_silent_kratos_frames(silence_s: float, bitrate: int = 32000) -> tuple[bytes, int, int, int]:
    """Build or fetch cached silent 20ms Kratos Opus frames (without header)."""
    dur = max(0.0, float(silence_s))
    n_samples = int(round(SAMPLE_RATE * dur))
    n_frames = (n_samples + FRAME_SAMPLES - 1) // FRAME_SAMPLES if n_samples > 0 else 0
    if n_frames <= 0:
        return b"", 0, 0, 0
    key = (n_frames, int(bitrate))
    with _SILENT_FRAMES_LOCK:
        silent_frames = _SILENT_FRAMES_CACHE.get(key)
    if silent_frames is None:
        pcm_zeros = b"\x00\x00" * (n_frames * FRAME_SAMPLES)
        encoded, _ = encode_kratos_opus(pcm_zeros, SAMPLE_RATE, CHANNELS, bitrate=int(bitrate))
        silent_frames = encoded[len(KRATOS_HEADER):]
        with _SILENT_FRAMES_LOCK:
            _SILENT_FRAMES_CACHE[key] = silent_frames
    added_samples = n_frames * FRAME_SAMPLES
    return silent_frames, n_frames, added_samples, int(round(added_samples * 1000.0 / SAMPLE_RATE))


def prepend_kratos_leading_silence(
    blob: bytes,
    silence_s: float = 1.2,
    bitrate: int = 32000,
) -> tuple[bytes, dict[str, int]]:
    """Prepend silent 20ms Kratos Opus frames matching silence_s to an existing Kratos stream."""
    if not blob or not blob.startswith(KRATOS_HEADER):
        return blob, {"added_frames": 0, "added_samples": 0, "silence_ms": 0}
    silent_frames, n_frames, added_samples, silence_ms = _get_silent_kratos_frames(silence_s, bitrate)
    if n_frames <= 0:
        return blob, {"added_frames": 0, "added_samples": 0, "silence_ms": 0}
    return KRATOS_HEADER + silent_frames + blob[len(KRATOS_HEADER):], {
        "added_frames": n_frames,
        "added_samples": added_samples,
        "silence_ms": silence_ms,
    }


def append_kratos_trailing_silence(
    blob: bytes,
    silence_s: float = 0.7,
    bitrate: int = 32000,
) -> tuple[bytes, dict[str, int]]:
    """Append silent 20ms Kratos Opus frames matching silence_s to an existing Kratos stream."""
    if not blob or not blob.startswith(KRATOS_HEADER):
        return blob, {"added_frames": 0, "added_samples": 0, "silence_ms": 0}
    silent_frames, n_frames, added_samples, silence_ms = _get_silent_kratos_frames(silence_s, bitrate)
    if n_frames <= 0:
        return blob, {"added_frames": 0, "added_samples": 0, "silence_ms": 0}
    return blob + silent_frames, {
        "added_frames": n_frames,
        "added_samples": added_samples,
        "silence_ms": silence_ms,
    }
