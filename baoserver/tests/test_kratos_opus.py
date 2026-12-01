"""Unit tests for baoserver.codec.kratos_opus (task 0.3)."""
from __future__ import annotations

import math
import os
import struct
import unittest

from baoserver.codec.kratos_opus import (
    KRATOS_HEADER,
    MAX_TTS_PACKET_BYTES,
    SAMPLE_RATE,
    decode_kratos_opus,
    decode_opus_rms,
    decode_to_pcm,
    encode_kratos_opus,
    parse_kratos_frames,
)
from baoserver.providers.speech import synthesize_tone_pcm


class KratosOpusCodecTest(unittest.TestCase):
    def test_encode_decode_roundtrip_and_bounds(self):
        pcm_in, _ = synthesize_tone_pcm(SAMPLE_RATE)
        blob, enc_meta = encode_kratos_opus(pcm_in, SAMPLE_RATE, 1)

        self.assertEqual(blob[:4], KRATOS_HEADER)
        self.assertGreater(enc_meta["opus_frames"], 0)

        frames = parse_kratos_frames(blob)
        self.assertEqual(len(frames), enc_meta["opus_frames"])
        for plen, rng, pkt in frames:
            self.assertGreaterEqual(plen, 1)
            self.assertLessEqual(plen, MAX_TTS_PACKET_BYTES)
            self.assertEqual(rng, 0)
            self.assertEqual(len(pkt), plen)

        pcm_out, dec_meta = decode_to_pcm(blob)
        self.assertIsNotNone(dec_meta)
        self.assertEqual(dec_meta["opus_frames"], enc_meta["opus_frames"])
        self.assertEqual(dec_meta["pcm_samples"], enc_meta["pcm_samples"])
        self.assertEqual(len(pcm_out), enc_meta["pcm_samples"] * 2)

        samples = struct.unpack(f"<{len(pcm_out) // 2}h", pcm_out)
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        self.assertGreater(rms, 1000.0)

        rms_meta = decode_opus_rms(blob)
        self.assertIsNotNone(rms_meta)
        self.assertEqual(rms_meta["opus_frames"], enc_meta["opus_frames"])
        self.assertGreater(rms_meta["audio_rms"], 1000.0)

    def test_rejects_bad_header_and_oversized_packet(self):
        self.assertEqual(decode_kratos_opus(b"\x00\x00\x00\x00" + b"\x00" * 20), (b"", None))
        with self.assertRaises(ValueError):
            parse_kratos_frames(b"\x00\x00\x00\x00" + b"\x00" * 20)

        bad_plen = KRATOS_HEADER + struct.pack(">II", 321, 0) + b"\x01" * 321
        with self.assertRaises(ValueError):
            parse_kratos_frames(bad_plen)

        truncated = KRATOS_HEADER + struct.pack(">II", 80, 0) + b"\x01" * 10
        with self.assertRaises(ValueError):
            parse_kratos_frames(truncated)

    def test_fixture_decodes_cleanly(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        fix = os.path.join(repo_root, "work", "replica", "fixtures", "asr-vol5.kratos.opus")
        with open(fix, "rb") as f:
            blob = f.read()
        self.assertEqual(blob[:4], KRATOS_HEADER)
        pcm, meta = decode_kratos_opus(blob)
        self.assertIsNotNone(meta)
        self.assertGreater(meta["opus_frames"], 10)
        self.assertGreater(len(pcm), 3200)


if __name__ == "__main__":
    unittest.main()
