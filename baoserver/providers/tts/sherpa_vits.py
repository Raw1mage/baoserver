"""Local sherpa-onnx VITS TTS provider (preserves existing worker behavior, strict no-fallback)."""
from __future__ import annotations

import base64
from collections import OrderedDict
import json
import os
import subprocess
import threading
import time

from baoserver.core.config import DEFAULT_RULES_PATH
from baoserver.providers.speech import (
    MODEL_DIR,
    _TTS_WORKER_SCRIPT,
    _resolve_speech_python,
    resolve_tts_speed,
)
from baoserver.providers.tts.base import BaseTtsProvider, TtsProviderError, TtsResult


class SherpaVitsTtsProvider(BaseTtsProvider):
    """sherpa-onnx vits-icefall-zh-aishell3 subprocess worker provider."""

    name = "sherpa_vits"

    def __init__(
        self,
        *,
        tts_speed: float | None = None,
        rules_path: str = DEFAULT_RULES_PATH,
        model_dir: str = "",
        python_bin: str = "",
        warm_phrases: tuple[str, ...] = ("音量调到五", "音量调到十", "你好"),
        cache_max_entries: int = 64,
    ):
        self.tts_speed = resolve_tts_speed(tts_speed, rules_path)
        self.model_dir = model_dir or os.environ.get("BAOSERVER_TTS_MODEL_DIR", "").strip() or MODEL_DIR
        self.python_bin = _resolve_speech_python(python_bin)
        self.cache_max_entries = max(0, int(cache_max_entries))

        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._ready = False
        self._pcm_cache: OrderedDict[tuple[str, float], tuple[bytes, dict]] = OrderedDict()

        self._has_sherpa = os.path.isfile(self.python_bin) and os.path.isfile(
            os.path.join(self.model_dir, "model.onnx")
        )
        if self._has_sherpa:
            self._spawn_worker()
            if warm_phrases:
                threading.Thread(
                    target=self._warmup,
                    args=(warm_phrases,),
                    name="baoserver-sherpa-warmup",
                    daemon=True,
                ).start()

    def _spawn_worker(self) -> None:
        try:
            self._proc = subprocess.Popen(
                [self.python_bin, "-c", _TTS_WORKER_SCRIPT, self.model_dir],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            self._ready = False
        except Exception as e:
            self._proc = None
            self._ready = False
            raise TtsProviderError(
                "worker_spawn_failed",
                f"failed to spawn sherpa_vits worker: {e}",
                provider=self.name,
            ) from e

    def _ensure_ready(self) -> None:
        if not self._has_sherpa:
            raise TtsProviderError(
                "model_or_python_missing",
                f"sherpa_vits python ({self.python_bin}) or model ({self.model_dir}) missing",
                provider=self.name,
            )
        if self._ready and self._proc is not None and self._proc.poll() is None:
            return
        if self._proc is None or self._proc.poll() is not None:
            self._spawn_worker()
        assert self._proc is not None and self._proc.stdout is not None
        line = self._proc.stdout.readline()
        if not line:
            self._ready = False
            raise TtsProviderError(
                "worker_eof",
                "sherpa_vits worker closed stdout before ready",
                provider=self.name,
            )
        try:
            msg = json.loads(line)
        except Exception as e:
            self._ready = False
            raise TtsProviderError(
                "worker_bad_handshake",
                f"invalid sherpa_vits handshake: {e}",
                provider=self.name,
            ) from e
        if not msg.get("ready"):
            self._ready = False
            raise TtsProviderError(
                "worker_not_ready",
                f"sherpa_vits worker did not report ready: {msg}",
                provider=self.name,
            )
        self._ready = True

    def _warmup(self, phrases: tuple[str, ...]) -> None:
        for phrase in phrases:
            try:
                self.synthesize_pcm(phrase)
            except Exception:
                break

    def synthesize_pcm(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
        bypass_cache: bool = False,
    ) -> TtsResult:
        del voice
        clean_text = (text or "").strip()
        if not clean_text:
            raise TtsProviderError("empty_text", "cannot synthesize empty text", provider=self.name)
        spd = self.tts_speed if speed is None else float(speed)
        ckey = (clean_text, spd)

        with self._lock:
            if not bypass_cache and self.cache_max_entries > 0 and ckey in self._pcm_cache:
                self._pcm_cache.move_to_end(ckey)
                pcm, meta = self._pcm_cache[ckey]
                return TtsResult(
                    ok=True,
                    pcm_s16le_16k=pcm,
                    source_format="pcm16k",
                    latency_ms=0.0,
                    engine="sherpa_vits_aishell3",
                    cached=True,
                    meta=dict(meta),
                )

            self._ensure_ready()
            assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
            t0 = time.monotonic()
            try:
                self._proc.stdin.write(
                    json.dumps({"text": clean_text, "sid": 0, "speed": spd}, ensure_ascii=False) + "\n"
                )
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
            except Exception as e:
                self._ready = False
                raise TtsProviderError(
                    "worker_io_error",
                    f"sherpa_vits worker I/O failed: {e}",
                    provider=self.name,
                ) from e

            if not line:
                self._ready = False
                raise TtsProviderError(
                    "worker_eof",
                    "sherpa_vits worker returned EOF",
                    provider=self.name,
                )
            try:
                res = json.loads(line)
            except Exception as e:
                self._ready = False
                raise TtsProviderError(
                    "worker_bad_response",
                    f"invalid JSON from sherpa_vits worker: {e}",
                    provider=self.name,
                ) from e

            if not res.get("ok"):
                raise TtsProviderError(
                    "worker_synth_error",
                    str(res.get("error") or "sherpa_vits synthesis failed"),
                    provider=self.name,
                )
            pcm = base64.b64decode(res["pcm_b64"])
            dt_ms = (time.monotonic() - t0) * 1000.0
            meta = {
                "tts_speed": spd,
                "pcm_samples": res["samples"],
                "pcm_rms": res["pcm_rms"],
            }
            if not bypass_cache and self.cache_max_entries > 0:
                self._pcm_cache[ckey] = (pcm, meta)
                self._pcm_cache.move_to_end(ckey)
                while len(self._pcm_cache) > self.cache_max_entries:
                    self._pcm_cache.popitem(last=False)

            return TtsResult(
                ok=True,
                pcm_s16le_16k=pcm,
                source_format="pcm16k",
                latency_ms=dt_ms,
                engine="sherpa_vits_aishell3",
                cached=False,
                meta=meta,
            )

    def close(self) -> None:
        with self._lock:
            p = self._proc
            self._proc = None
            self._ready = False
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
