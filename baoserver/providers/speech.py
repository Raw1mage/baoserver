"""SpeechBackend interface and local offline ASR/TTS + Kratos Opus codec (seeded from server/replica/speech_backend.py)."""
from __future__ import annotations

import base64
import json
import math
import os
import struct
import subprocess
import sys
import threading
import time

from baoserver.codec.kratos_opus import decode_kratos_opus, encode_kratos_opus
from baoserver.core.config import DEFAULT_RULES_PATH

VENV_PY = os.path.expanduser("~/.local/opt/baobao-speech-venv/bin/python")
MODEL_DIR = os.path.expanduser("~/.local/share/baobao-models/vits-icefall-zh-aishell3")
ASR_MODEL_DIR = os.path.expanduser(
    "~/.local/share/baobao-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
)


def _resolve_speech_python(explicit: str = "") -> str:
    if explicit:
        return explicit
    env_py = os.environ.get("BAOSERVER_SPEECH_PYTHON", "").strip()
    if env_py:
        return env_py
    try:
        import sherpa_onnx  # noqa: F401
        return sys.executable
    except ImportError:
        return VENV_PY

_TTS_WORKER_SCRIPT = r"""
import base64, json, os, sys
import numpy as np
import sherpa_onnx

model_dir = sys.argv[1]
tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
    model=sherpa_onnx.OfflineTtsModelConfig(
        vits=sherpa_onnx.OfflineTtsVitsModelConfig(
            model=os.path.join(model_dir, "model.onnx"),
            lexicon=os.path.join(model_dir, "lexicon.txt"),
            tokens=os.path.join(model_dir, "tokens.txt"),
        ),
        provider="cpu",
        num_threads=4,
        debug=False,
    ),
    rule_fsts=",".join([
        os.path.join(model_dir, "phone.fst"),
        os.path.join(model_dir, "date.fst"),
        os.path.join(model_dir, "number.fst"),
        os.path.join(model_dir, "new_heteronym.fst"),
    ]),
    rule_fars=os.path.join(model_dir, "rule.far"),
))
sys.stdout.write(json.dumps({"ready": True, "sr": tts.sample_rate}) + "\n")
sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
        text = str(req.get("text") or "")
        sid = int(req.get("sid", 0))
        speed = float(req.get("speed", 1.0))
        aud = tts.generate(text, sid=sid, speed=speed)
        x = np.array(aud.samples, dtype=np.float32)
        if len(x) == 0:
            raise ValueError("empty samples")
        if aud.sample_rate != 16000:
            n_in = len(x)
            n_out = int(round(n_in * 16000 / aud.sample_rate))
            X = np.fft.rfft(x)
            Y = np.zeros(n_out // 2 + 1, dtype=np.complex128)
            k = min(len(X), len(Y))
            Y[:k] = X[:k] * (n_out / n_in)
            x = np.fft.irfft(Y, n=n_out).astype(np.float32)
        pk = float(np.max(np.abs(x)))
        rms = float(np.sqrt(np.mean(x * x)))
        if pk < 1e-4 or rms < 1e-5:
            raise ValueError("silent output")
        x = x * (0.70 / pk)
        pcm16 = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
        pad = (-len(pcm16)) % 320
        if pad:
            pcm16 = np.concatenate([pcm16, np.zeros(pad, dtype="<i2")])
        pcm_b = pcm16.tobytes()
        pcm_rms = float(np.sqrt(np.mean(pcm16.astype(np.float64) ** 2)))
        out = {"ok": True, "pcm_b64": base64.b64encode(pcm_b).decode("ascii"),
               "samples": len(pcm16), "pcm_rms": round(pcm_rms, 1)}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
"""

_ASR_WORKER_SCRIPT = r"""
import base64, json, os, sys, time
import numpy as np
import sherpa_onnx

model_dir = sys.argv[1]
rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=os.path.join(model_dir, "model.int8.onnx"),
    tokens=os.path.join(model_dir, "tokens.txt"),
    num_threads=4,
    use_itn=True,
    language="zh",
    debug=False,
)
sys.stdout.write(json.dumps({"ready": True}) + "\n")
sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        t0 = time.monotonic()
        req = json.loads(line)
        pcm = base64.b64decode(req["pcm_b64"])
        arr = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        if len(arr) == 0:
            out = {"ok": True, "text": "", "asr_ms": 0.0}
        else:
            s = rec.create_stream()
            s.accept_waveform(16000, arr)
            rec.decode_streams([s])
            dt = (time.monotonic() - t0) * 1000.0
            out = {"ok": True, "text": (s.result.text or "").strip(), "asr_ms": round(dt, 1)}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
"""


def synthesize_tone_pcm(sample_rate: int = 16000):
    """Fallback audible two-tone chime (16 kHz mono s16le, 440 ms = 22 frames)."""
    notes = [(523.25, 0.18), (0.0, 0.04), (659.25, 0.22)]
    samples = []
    for freq, dur in notes:
        n = int(round(sample_rate * dur))
        fade = max(1, int(0.015 * sample_rate))
        for i in range(n):
            if freq == 0.0:
                v = 0
            else:
                env = min(1.0, i / fade, (n - 1 - i) / fade)
                v = int(round(16000.0 * env * math.sin(2.0 * math.pi * freq * i / sample_rate)))
            samples.append(v)
    pad = (-len(samples)) % 320
    if pad:
        samples.extend([0] * pad)
    pcm = struct.pack("<%dh" % len(samples), *samples)
    rms = round(math.sqrt(sum(v * v for v in samples) / len(samples)), 1)
    return pcm, {"samples": len(samples), "pcm_rms": rms}


class SpeechBackend:
    sample_rate = 16000

    def synthesize(self, text, params):
        """-> raw PCM bytes (16 kHz mono s16le)."""
        raise NotImplementedError

    def synthesize_tts(self, text, params):
        """-> (wire_bytes, meta_dict) formatted according to params['aue']."""
        pcm = self.synthesize(text, params)
        aue = str((params or {}).get("aue") or "2")
        if aue == "2":
            blob, ometa = encode_kratos_opus(pcm, self.sample_rate, 1)
            return blob, {"tts_engine": "raw_pcm_opus", **ometa}
        return pcm, {"tts_engine": "raw_pcm", "pcm_bytes": len(pcm)}

    def recognize(self, audio_packets, header):
        """-> recognised text or None."""
        raise NotImplementedError


class SilenceBackend(SpeechBackend):
    def __init__(self, seconds=0.3, asr_text="音量調到五"):
        self.seconds, self.asr_text = seconds, asr_text

    def synthesize(self, text, params):
        return b"\x00\x00" * int(self.sample_rate * self.seconds)

    def recognize(self, audio_packets, header):
        return self.asr_text


def resolve_tts_speed(tts_speed=None, rules_path=DEFAULT_RULES_PATH):
    """Resolve TTS speed from explicit arg -> REPLICA_TTS_SPEED env -> rules.json['tts_speed'] -> 1.0."""
    if tts_speed is not None:
        return float(tts_speed)
    env_v = os.environ.get("REPLICA_TTS_SPEED", "").strip()
    if env_v:
        return float(env_v)
    try:
        with open(rules_path, encoding="utf-8") as f:
            val = json.load(f).get("tts_speed")
            if val is not None:
                return float(val)
    except Exception:
        pass
    return 1.0


class LocalSpeechBackend(SpeechBackend):
    """Offline sherpa-onnx Mandarin TTS + SenseVoice ASR (via baobao-speech-venv) + Kratos Opus."""

    def __init__(
        self,
        asr_text="音量調到五",
        warm_phrases=("音量调到五", "音量调到十", "你好"),
        canned_fallback=None,
        tts_speed=None,
        rules_path=DEFAULT_RULES_PATH,
        tts_model_dir="",
        asr_model_dir="",
        tts_python="",
        asr_python="",
        enable_tts=True,
    ):
        self.asr_text = asr_text
        self.tts_speed = resolve_tts_speed(tts_speed, rules_path)
        self.tts_model_dir = (
            tts_model_dir or os.environ.get("BAOSERVER_TTS_MODEL_DIR", "").strip() or MODEL_DIR
        )
        self.asr_model_dir = (
            asr_model_dir or os.environ.get("BAOSERVER_ASR_MODEL_DIR", "").strip() or ASR_MODEL_DIR
        )
        self.tts_python = _resolve_speech_python(tts_python)
        self.asr_python = _resolve_speech_python(asr_python)
        if canned_fallback is None:
            canned_fallback = os.environ.get("REPLICA_ASR_CANNED_FALLBACK", "").lower() in (
                "1",
                "true",
                "yes",
            )
        self.canned_fallback = bool(canned_fallback)
        self._lock = threading.Lock()
        self._proc = None
        self._ready = False
        self._worker_failed = False
        self._pcm_cache = {}
        self._tts_cache = {}
        self._has_sherpa = bool(enable_tts) and os.path.isfile(self.tts_python) and os.path.isfile(
            os.path.join(self.tts_model_dir, "model.onnx")
        )
        self._asr_lock = threading.Lock()
        self._asr_proc = None
        self._asr_ready = False
        self._asr_failed = False
        self._has_asr = os.path.isfile(self.asr_python) and os.path.isfile(
            os.path.join(self.asr_model_dir, "model.int8.onnx")
        )
        if self._has_sherpa:
            self._spawn_worker()
            if warm_phrases:
                threading.Thread(target=self._warmup, args=(warm_phrases,), daemon=True).start()
        if self._has_asr:
            self._spawn_asr_worker()
            threading.Thread(target=self._warmup_asr, daemon=True).start()

    def _spawn_worker(self):
        try:
            self._proc = subprocess.Popen(
                [self.tts_python, "-c", _TTS_WORKER_SCRIPT, self.tts_model_dir],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except Exception:
            self._proc = None
            self._worker_failed = True

    def _ensure_ready(self):
        if not self._has_sherpa or self._worker_failed:
            return False
        if self._ready and self._proc and self._proc.poll() is None:
            return True
        if not self._proc or self._proc.poll() is not None:
            self._spawn_worker()
        if not self._proc:
            self._worker_failed = True
            return False
        line = self._proc.stdout.readline()
        if not line:
            self._worker_failed = True
            return False
        try:
            msg = json.loads(line)
            if msg.get("ready"):
                self._ready = True
                return True
        except Exception:
            pass
        self._worker_failed = True
        return False

    def _warmup(self, phrases):
        for p in phrases:
            try:
                self.synthesize_tts(p, {"aue": "2"})
            except Exception:
                break

    def _synth_pcm_locked(self, text, speed=None):
        spd = self.tts_speed if speed is None else float(speed)
        ckey = (text, spd)
        if ckey in self._pcm_cache:
            return self._pcm_cache[ckey]
        if text and self._ensure_ready():
            try:
                t0 = time.monotonic()
                self._proc.stdin.write(
                    json.dumps({"text": text, "sid": 0, "speed": spd}, ensure_ascii=False) + "\n"
                )
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if line:
                    res = json.loads(line)
                    if res.get("ok"):
                        pcm = base64.b64decode(res["pcm_b64"])
                        meta = {
                            "tts_engine": "sherpa_vits_aishell3",
                            "tts_speed": spd,
                            "tts_ms": round((time.monotonic() - t0) * 1000.0, 1),
                            "pcm_samples": res["samples"],
                            "pcm_rms": res["pcm_rms"],
                        }
                        if len(self._pcm_cache) < 64:
                            self._pcm_cache[ckey] = (pcm, meta)
                        return pcm, meta
            except Exception:
                self._ready = False
        pcm, tmeta = synthesize_tone_pcm(self.sample_rate)
        meta = {
            "tts_engine": "tone_fallback",
            "tts_speed": spd,
            "pcm_samples": tmeta["samples"],
            "pcm_rms": tmeta["pcm_rms"],
        }
        return pcm, meta

    def synthesize(self, text, params):
        spd = (params or {}).get("_speed")
        with self._lock:
            pcm, _ = self._synth_pcm_locked(text or "", speed=spd)
            return pcm

    def synthesize_tts(self, text, params):
        aue = str((params or {}).get("aue") or "2")
        spd = (params or {}).get("_speed")
        eff_spd = self.tts_speed if spd is None else float(spd)
        key = (text or "", aue, eff_spd)
        with self._lock:
            if key in self._tts_cache:
                return self._tts_cache[key]
            pcm, meta = self._synth_pcm_locked(text or "", speed=eff_spd)
            if aue == "2":
                blob, ometa = encode_kratos_opus(pcm, self.sample_rate, 1)
                res = (blob, {**meta, **ometa, "aue": aue})
            else:
                res = (pcm, {**meta, "pcm_bytes": len(pcm), "aue": aue})
            if len(self._tts_cache) < 64:
                self._tts_cache[key] = res
            return res

    def _spawn_asr_worker(self):
        try:
            self._asr_proc = subprocess.Popen(
                [self.asr_python, "-c", _ASR_WORKER_SCRIPT, self.asr_model_dir],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except Exception:
            self._asr_proc = None
            self._asr_failed = True

    def _ensure_asr_ready(self):
        if not self._has_asr or self._asr_failed:
            return False
        if self._asr_ready and self._asr_proc and self._asr_proc.poll() is None:
            return True
        if not self._asr_proc or self._asr_proc.poll() is not None:
            self._spawn_asr_worker()
        if not self._asr_proc:
            self._asr_failed = True
            return False
        line = self._asr_proc.stdout.readline()
        if not line:
            self._asr_failed = True
            return False
        try:
            msg = json.loads(line)
            if msg.get("ready"):
                self._asr_ready = True
                return True
        except Exception:
            pass
        self._asr_failed = True
        return False

    def _warmup_asr(self):
        with self._asr_lock:
            self._ensure_asr_ready()

    def probe_asr(self):
        """Health probe: verify ASR model & worker can decode a 1 s PCM clip."""
        if not self._has_asr:
            return False, "sensevoice model or speech venv missing"
        clip = b"\x00\x00" * self.sample_rate
        with self._asr_lock:
            if not self._ensure_asr_ready():
                return False, "asr worker not ready"
            try:
                payload = json.dumps({"pcm_b64": base64.b64encode(clip).decode("ascii")})
                self._asr_proc.stdin.write(payload + "\n")
                self._asr_proc.stdin.flush()
                line = self._asr_proc.stdout.readline()
                if not line:
                    self._asr_ready = False
                    return False, "asr worker EOF"
                res = json.loads(line)
                return bool(res.get("ok")), res.get("error")
            except Exception as e:
                self._asr_ready = False
                return False, f"{type(e).__name__}: {e}"

    def recognize_with_meta(self, audio_packets, header=None):
        """Decode Kratos Opus 16 kHz mono -> PCM -> SenseVoice ASR text."""
        blob = b"".join(audio_packets or ())
        pcm, dec_meta = decode_kratos_opus(blob, require_header=True)
        if pcm and self._has_asr:
            with self._asr_lock:
                if self._ensure_asr_ready():
                    try:
                        payload = json.dumps({"pcm_b64": base64.b64encode(pcm).decode("ascii")})
                        self._asr_proc.stdin.write(payload + "\n")
                        self._asr_proc.stdin.flush()
                        line = self._asr_proc.stdout.readline()
                        if line:
                            res = json.loads(line)
                            if res.get("ok"):
                                txt = (res.get("text") or "").strip()
                                if txt:
                                    return txt, {
                                        "recognized": True,
                                        "canned_asr": False,
                                        "asr_engine": "sense_voice_int8",
                                        "asr_ms": res.get("asr_ms"),
                                        **(dec_meta or {}),
                                    }
                    except Exception:
                        self._asr_ready = False
        if self.canned_fallback:
            return self.asr_text, {
                "recognized": False,
                "canned_asr": True,
                "asr_engine": "canned_fallback",
                **(dec_meta or {}),
            }
        return None, {
            "recognized": False,
            "canned_asr": False,
            "asr_engine": "sense_voice_int8" if (pcm and self._has_asr) else "none",
            **(dec_meta or {}),
        }

    def recognize(self, audio_packets, header=None):
        text, _ = self.recognize_with_meta(audio_packets, header)
        return text

    def close(self):
        for attr in ("_proc", "_asr_proc"):
            p = getattr(self, attr, None)
            if p is not None:
                try:
                    p.terminate()
                    p.wait(timeout=2)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
                setattr(self, attr, None)
