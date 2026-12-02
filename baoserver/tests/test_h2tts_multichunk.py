"""Unit tests for multi-chunk h2tts state machine (P2.2 & P2.3, design §8)."""
from __future__ import annotations

import json
import math
import struct
import threading
import time
import unittest

from baoserver.codec.kratos_opus import KRATOS_HEADER, decode_kratos_opus, parse_kratos_frames
from baoserver.edge import h2tts
from baoserver.edge.http1 import JsonlLog, Request
from baoserver.providers.tts.base import BaseTtsProvider, TtsProviderError, TtsResult


def _tone_pcm(freq: float = 523.25, dur: float = 0.20) -> bytes:
    n = int(round(16000 * dur))
    samples = [int(round(12000 * math.sin(2.0 * math.pi * freq * i / 16000))) for i in range(n)]
    pad = (-len(samples)) % 320
    if pad:
        samples.extend([0] * pad)
    return struct.pack(f"<{len(samples)}h", *samples)


class _MockTtsBackend(BaseTtsProvider):
    name = "mock_tts"

    def __init__(self, delay_by_substr=None, fail_on_substr=None):
        self.calls: list[str] = []
        self.delay_by_substr = delay_by_substr or {}
        self.fail_on_substr = fail_on_substr or set()
        self.lock = threading.Lock()

    def synthesize_pcm(self, text: str, *, voice=None, speed=None, bypass_cache=False) -> TtsResult:
        del voice, speed, bypass_cache
        with self.lock:
            idx = len(self.calls) + 1
            self.calls.append(text)
        for sub, delay in self.delay_by_substr.items():
            if sub in text:
                time.sleep(delay)
        for sub in self.fail_on_substr:
            if sub in text:
                raise TtsProviderError("http_503", f"simulated failure for {sub}", provider=self.name, http_status=503)
        pcm = _tone_pcm(440.0 + idx * 40.0)
        return TtsResult(ok=True, pcm_s16le_16k=pcm, source_format="pcm16k", latency_ms=1.0, engine=self.name)


def _post_tts(form: dict[str, str]):
    req = Request("tts", "jp-h2tts.ainirobot.com", "POST", "/text2audio", {}, form, b"", "", {})
    return h2tts.text2audio(req), req


def _parse_audio_resp(resp):
    assert resp.status == 200
    assert resp.ctype == "multipart/form-data; boundary=--BD**TTS++LIB"
    parts = resp.body.split(h2tts.SEP)
    assert len(parts) == 4 and parts[0] == b"" and parts[3] == b""
    meta = json.loads(parts[1].decode("utf-8"))
    return meta, parts[2]


class H2TtsMultiChunkTest(unittest.TestCase):
    def setUp(self):
        self._old_backend = h2tts.BACKEND
        self._old_log = h2tts.LOG
        self.log_records = []
        h2tts.LOG = JsonlLog(None, on_record=self.log_records.append)

    def tearDown(self):
        h2tts.configure(self._old_backend)
        h2tts.LOG = self._old_log

    def test_split_tts_chunks_preserves_decimals_and_splits_sentences(self):
        self.assertEqual(h2tts.split_tts_chunks("音量調到五", max_chars=60), ["音量調到五"])
        # Decimal number 23.5 must not split at dot
        text = "現在溫度是23.5度。請注意保暖，記得多喝水！祝你有美好的一天；我們明天見。"
        chunks = h2tts.split_tts_chunks(text, max_chars=24)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(c) <= 24 for c in chunks))
        joined = "".join(chunks)
        self.assertIn("23.5度", joined)

    def test_first_chunk_max_chars_and_single_chunk_threshold(self):
        backend = _MockTtsBackend()
        h2tts.configure(
            backend,
            header_per_chunk=True,
            chunk_max_chars=60,
            first_chunk_max_chars=28,
            single_chunk_max_chars=35,
        )
        # <= 35 chars stays single chunk (idx=-1)
        short_35 = "今天台灣天氣晴朗舒適，適合出門散步走走，記得多喝水。"
        self.assertLessEqual(len(short_35), 35)
        self.assertEqual(h2tts.split_tts_chunks(short_35), [short_35])
        r_short, _ = _post_tts({"sn": "sn-s35", "idx": "1", "tex": short_35, "cod": "2", "aue": "2"})
        m_short, _ = _parse_audio_resp(r_short)
        self.assertEqual(m_short["idx"], -1)

        # Long story splits chunk 1 at <= 28 on sentence/clause boundary, subsequent chunks <= 60
        long_story = (
            "從前有一隻小松鼠，牠住在大樹洞裡。"
            "每天清晨牠都會出門尋找松果，並且把最飽滿的果實仔細收進倉庫裡準備過冬。"
            "有一天森林裡下起一場溫柔的春雨，所有動物都開心地出來迎接新的季節。"
        )
        chunks = h2tts.split_tts_chunks(long_story)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertLessEqual(len(chunks[0]), 28)
        self.assertTrue(all(len(c) <= 60 for c in chunks[1:]))
        self.assertEqual("".join(chunks), long_story)

    def test_single_chunk_returns_minus_one_and_no_session_leak(self):
        backend = _MockTtsBackend()
        h2tts.configure(backend, header_per_chunk=True, chunk_max_chars=60)
        resp, req = _post_tts({"sn": "sn-n1", "idx": "1", "tex": "音量調到五", "cod": "2", "aue": "2"})
        meta, audio = _parse_audio_resp(resp)
        self.assertEqual(meta["err_no"], 0)
        self.assertEqual(meta["sn"], "sn-n1")
        self.assertEqual(meta["idx"], -1)
        self.assertEqual(meta["percent"], 100)
        self.assertEqual(audio[:4], KRATOS_HEADER)
        parse_kratos_frames(audio)
        self.assertEqual(h2tts.session_count(), 0)
        self.assertEqual(req.note["total_chunks"], 1)

    def test_two_chunk_ordered_delivery_and_cleanup(self):
        backend = _MockTtsBackend()
        h2tts.configure(backend, header_per_chunk=True, chunk_max_chars=20)
        tex = "今天天氣很不錯，我們一起去公園散步吧。順便買一杯熱美式咖啡。"
        chunks = h2tts.split_tts_chunks(tex, max_chars=20)
        self.assertEqual(len(chunks), 2)

        r1, _ = _post_tts({"sn": "sn-n2", "idx": "1", "tex": tex, "cod": "2", "aue": "2"})
        m1, a1 = _parse_audio_resp(r1)
        self.assertEqual(m1["idx"], 1)
        self.assertEqual(m1["sn"], "sn-n2")
        parse_kratos_frames(a1)
        self.assertEqual(h2tts.session_count(), 1)

        # Continuation request carries only sn and idx (per com/orion/a/b/a.java:38-62)
        r2, _ = _post_tts({"sn": "sn-n2", "idx": "2"})
        m2, a2 = _parse_audio_resp(r2)
        self.assertEqual(m2["idx"], -2)
        self.assertEqual(m2["percent"], 100)
        parse_kratos_frames(a2)
        pcm2, _ = decode_kratos_opus(a2)
        self.assertGreater(len(pcm2), 1000)
        self.assertEqual(h2tts.session_count(), 0)

    def test_five_chunk_ordered_delivery_and_header_per_chunk_toggle(self):
        backend = _MockTtsBackend()
        h2tts.configure(backend, header_per_chunk=True, chunk_max_chars=20)
        tex = (
            "第一句測試語音合成內容。"
            "第二句確認分段順序播放。"
            "第三句檢查緩衝區穩定性。"
            "第四句測試連續請求延遲。"
            "第五句完成整段長文播報。"
        )
        chunks = h2tts.split_tts_chunks(tex, max_chars=20)
        self.assertEqual(len(chunks), 5)

        got_idxs = []
        for req_idx in range(1, 6):
            form = {"sn": "sn-n5", "idx": str(req_idx)}
            if req_idx == 1:
                form.update({"tex": tex, "cod": "2", "aue": "2"})
            resp, _ = _post_tts(form)
            meta, audio = _parse_audio_resp(resp)
            got_idxs.append(meta["idx"])
            self.assertEqual(audio[:4], KRATOS_HEADER)
            parse_kratos_frames(audio)
        self.assertEqual(got_idxs, [1, 2, 3, 4, -5])
        self.assertEqual(h2tts.session_count(), 0)

        # Also check header_per_chunk=False omits KRATOS_HEADER on idx > 1
        h2tts.configure(backend, header_per_chunk=False, chunk_max_chars=20)
        r1, _ = _post_tts({"sn": "sn-nohdr", "idx": "1", "tex": tex, "cod": "2", "aue": "2"})
        _, a1 = _parse_audio_resp(r1)
        self.assertEqual(a1[:4], KRATOS_HEADER)
        r2, _ = _post_tts({"sn": "sn-nohdr", "idx": "2"})
        _, a2 = _parse_audio_resp(r2)
        self.assertNotEqual(a2[:4], KRATOS_HEADER)
        self.assertEqual((KRATOS_HEADER + a2)[:4], KRATOS_HEADER)
        parse_kratos_frames(KRATOS_HEADER + a2)

    def test_gbk_6144_cap_and_empty_tex(self):
        backend = _MockTtsBackend()
        h2tts.configure(backend, chunk_max_chars=60)

        # Empty / whitespace / punctuation-only tex -> application/json err_no=2004
        for bad_tex in ("", "   ", "。。。！？"):
            r, _ = _post_tts({"sn": "sn-empty", "idx": "1", "tex": bad_tex, "cod": "2", "aue": "2"})
            self.assertEqual(r.ctype, "application/json")
            err = json.loads(r.body.decode("utf-8"))
            self.assertEqual(err["err_no"], h2tts.ERR_EMPTY_TEXT)

        # Exactly 6144 GBK bytes passes (3072 Chinese characters * 2 bytes = 6144)
        ok_tex = "啊" * 3072
        self.assertEqual(h2tts.gbk_byte_len(ok_tex), 6144)
        r_ok, _ = _post_tts({"sn": "sn-cap-ok", "idx": "1", "tex": ok_tex, "cod": "2", "aue": "2"})
        self.assertNotEqual(r_ok.ctype, "application/json")

        # Cleanup session created for ok_tex
        h2tts.clear_sessions()

        # 6146 GBK bytes -> application/json err_no=2005
        over_tex = "啊" * 3073
        self.assertEqual(h2tts.gbk_byte_len(over_tex), 6146)
        r_over, _ = _post_tts({"sn": "sn-cap-over", "idx": "1", "tex": over_tex, "cod": "2", "aue": "2"})
        self.assertEqual(r_over.ctype, "application/json")
        err_over = json.loads(r_over.body.decode("utf-8"))
        self.assertEqual(err_over["err_no"], h2tts.ERR_TEXT_TOO_LONG)
        self.assertEqual(h2tts.session_count(), 0)

    def test_tts_chunk_late_and_provider_error_logging(self):
        # Chunk 2 delayed beyond chunk_late_s -> tts_chunk_late JSON error + log
        slow_backend = _MockTtsBackend(delay_by_substr={"第二句": 0.25})
        h2tts.configure(slow_backend, chunk_max_chars=15, chunk_late_s=0.06)
        tex = "第一句正常產生音訊測試。第二句故意超時測試驗證。"
        r1, _ = _post_tts({"sn": "sn-late", "idx": "1", "tex": tex, "cod": "2", "aue": "2"})
        m1, _ = _parse_audio_resp(r1)
        self.assertEqual(m1["idx"], 1)

        r2, req2 = _post_tts({"sn": "sn-late", "idx": "2"})
        self.assertEqual(r2.ctype, "application/json")
        err2 = json.loads(r2.body.decode("utf-8"))
        self.assertEqual(err2["err_no"], h2tts.ERR_CHUNK_LATE)
        self.assertIn("tts_chunk_late", err2["err_msg"])
        self.assertTrue(req2.note.get("tts_chunk_late"))
        self.assertTrue(any(rec.get("kind") == "tts_chunk_late" for rec in self.log_records))

        # Provider failure logs provider_error and returns JSON err_no != 0 (no fallback)
        fail_backend = _MockTtsBackend(fail_on_substr={"你好"})
        h2tts.configure(fail_backend)
        rf, _ = _post_tts({"sn": "sn-fail", "idx": "1", "tex": "你好", "cod": "2", "aue": "2"})
        self.assertEqual(rf.ctype, "application/json")
        errf = json.loads(rf.body.decode("utf-8"))
        self.assertNotEqual(errf["err_no"], 0)
        self.assertTrue(any(rec.get("kind") == "provider_error" and rec.get("role") == "tts" for rec in self.log_records))

    def test_ttl_eviction_prevents_memory_leak(self):
        backend = _MockTtsBackend()
        h2tts.configure(backend, chunk_max_chars=15, session_ttl_s=10.0)
        tex = "第一句先保留在快取中。第二句等待過期淘汰測試。"
        _post_tts({"sn": "sn-ttl", "idx": "1", "tex": tex, "cod": "2", "aue": "2"})
        self.assertEqual(h2tts.session_count(), 1)
        evicted = h2tts.evict_expired_sessions(now=time.monotonic() + 20.0)
        self.assertEqual(evicted, 1)
        self.assertEqual(h2tts.session_count(), 0)


if __name__ == "__main__":
    unittest.main()
