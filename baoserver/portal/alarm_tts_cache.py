"""Pre-rendered faststart M4A speech cache for scheduled TTS alarms (A22)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import re
import secrets
import subprocess
import threading
import time
from typing import Any, Callable, Mapping

from baoserver.portal.db import PortalError
from baoserver.portal.runtime_tts import resolve_tts_fingerprint, synthesize_tts_preview

_SAFE_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_EXT_BY_MIME = {"audio/wav": ".wav", "audio/mpeg": ".mp3", "audio/ogg": ".ogg"}


def _default_transcode_to_m4a(audio_bytes: bytes, content_type: str, dst_path: str, ffmpeg_bin: str) -> None:
    """Atomically transcode synthesized WAV/MP3/OGG bytes to faststart AAC M4A under dst_path."""
    parent = os.path.dirname(os.path.abspath(dst_path))
    os.makedirs(parent, mode=0o700, exist_ok=True)
    tag = f"{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
    ext = _EXT_BY_MIME.get(str(content_type or "").split(";")[0].strip().lower(), ".wav")
    in_tmp = os.path.join(parent, f".src_{tag}{ext}")
    out_tmp = os.path.join(parent, f".dst_{tag}.m4a")
    try:
        with open(in_tmp, "wb") as fh:
            fh.write(audio_bytes)
        cmd = [
            ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", in_tmp, "-vn", "-c:a", "aac", "-b:a", "96k", "-ar", "24000", "-ac", "1",
            "-f", "mp4", "-movflags", "+faststart", out_tmp,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if res.returncode != 0 or not os.path.isfile(out_tmp) or os.path.getsize(out_tmp) <= 0:
            detail = (res.stderr or "ffmpeg failed").strip()[:200]
            raise PortalError("TTS_SYNTHESIS_FAILED", f"鬧鐘語音轉檔失敗：{detail}", http_status=502)
        os.replace(out_tmp, dst_path)
    except FileNotFoundError as exc:
        raise PortalError("TTS_SYNTHESIS_FAILED", "找不到 ffmpeg，無法產生鬧鐘語音檔", http_status=502) from exc
    finally:
        for p in (in_tmp, out_tmp):
            if p and os.path.exists(p):
                try: os.unlink(p)
                except OSError: pass


class AlarmTtsCache:
    """Thread-safe faststart M4A cache for scheduled TTS alarms and inline speaker previews."""

    def __init__(
        self, runtime: Any, *, cache_dir: str = "", ffmpeg_bin: str = "ffmpeg",
        transcode_fn: Callable[[bytes, str, str, str], None] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._rt = runtime
        self.cache_dir = os.path.abspath(cache_dir) if cache_dir else ""
        self.ffmpeg_bin = str(ffmpeg_bin or "ffmpeg").strip() or "ffmpeg"
        self._transcode_fn = transcode_fn or _default_transcode_to_m4a
        self._log_fn = log_fn
        self._lock = threading.Lock()
        self._inflight: set[tuple[str, str]] = set()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="alarm-tts") if self.cache_dir else None
        if self.cache_dir:
            os.makedirs(self.cache_dir, mode=0o700, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return bool(self.cache_dir)

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try: self._log_fn(event)
            except Exception: pass

    def compute_hash(self, *, text: str, user_id: str, devid: str) -> str:
        prov, voice, speed, slot = resolve_tts_fingerprint(self._rt, user_id=user_id, devid=devid)
        raw = f"{text}|{prov}|{voice}|{speed:.3f}|{slot}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def cache_path(self, alarm: Mapping[str, Any]) -> str:
        if not self.enabled:
            return ""
        aid = str(alarm.get("alarm_id") or "").strip()
        text = str(alarm.get("ringtone_source") or "").strip()
        if not aid or not text or not _SAFE_ID_RX.fullmatch(aid):
            return ""
        h = self.compute_hash(text=text, user_id=str(alarm.get("user_id") or ""), devid=str(alarm.get("devid") or ""))
        return os.path.join(self.cache_dir, f"{aid}_{h}.m4a")

    def is_cached(self, alarm: Mapping[str, Any]) -> bool:
        if not self.enabled or str(alarm.get("ringtone_type") or "") != "tts":
            return False
        path = self.cache_path(alarm)
        return bool(path and os.path.isfile(path) and os.path.getsize(path) > 0)

    def _prune_files(self, *, prefix: str, keep_path: str = "", older_than: float | None = None) -> None:
        if not self.enabled:
            return
        try:
            for fn in os.listdir(self.cache_dir):
                if not (fn.startswith(prefix) and fn.endswith(".m4a")):
                    continue
                full = os.path.join(self.cache_dir, fn)
                if keep_path and os.path.abspath(full) == os.path.abspath(keep_path):
                    continue
                try:
                    if older_than is None or os.path.getmtime(full) < older_than:
                        os.unlink(full)
                except OSError:
                    pass
        except OSError:
            pass

    def cleanup_alarm(self, alarm_id: str, *, keep_path: str = "") -> None:
        clean_aid = str(alarm_id or "").strip()
        if clean_aid and _SAFE_ID_RX.fullmatch(clean_aid):
            self._prune_files(prefix=f"{clean_aid}_", keep_path=keep_path)

    def _render_to_path(self, *, text: str, user_id: str, devid: str, dst_path: str) -> str:
        if os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0:
            return dst_path
        audio_bytes, ctype, _ = synthesize_tts_preview(
            self._rt, user_id=user_id, host_quota_entitled=False, devid=devid, text=text, max_text_len=200,
        )
        self._transcode_fn(audio_bytes, ctype, dst_path, self.ffmpeg_bin)
        return dst_path

    def prerender_async(self, alarm: Mapping[str, Any]) -> bool:
        if not self.enabled or self._pool is None or str(alarm.get("ringtone_type") or "") != "tts":
            return False
        aid, text, path = str(alarm.get("alarm_id") or "").strip(), str(alarm.get("ringtone_source") or "").strip(), self.cache_path(alarm)
        if not aid or not text or not path or (os.path.isfile(path) and os.path.getsize(path) > 0):
            return False
        key = (aid, os.path.basename(path))
        with self._lock:
            if key in self._inflight:
                return False
            self._inflight.add(key)

        def _work() -> None:
            try:
                self._render_to_path(text=text, user_id=str(alarm.get("user_id") or ""), devid=str(alarm.get("devid") or ""), dst_path=path)
                self.cleanup_alarm(aid, keep_path=path)
            except Exception as exc:
                self._emit({"kind": "portal.box.alarm_tts_prerender_err", "alarm_id": aid, "error": str(exc)})
            finally:
                with self._lock:
                    self._inflight.discard(key)

        try:
            self._pool.submit(_work)
            return True
        except RuntimeError:
            with self._lock:
                self._inflight.discard(key)
            return False

    def get_or_render(self, alarm: Mapping[str, Any]) -> tuple[str | None, str]:
        if str(alarm.get("ringtone_type") or "") != "tts" or not str(alarm.get("ringtone_source") or "").strip():
            return None, "empty_text"
        if not self.enabled:
            return None, "disabled"
        aid, text, path = str(alarm.get("alarm_id") or "").strip(), str(alarm.get("ringtone_source") or "").strip(), self.cache_path(alarm)
        if not path:
            return None, "empty_text"
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path, "cache_hit"
        try:
            self._render_to_path(text=text, user_id=str(alarm.get("user_id") or ""), devid=str(alarm.get("devid") or ""), dst_path=path)
            self.cleanup_alarm(aid, keep_path=path)
            return path, "rendered_on_demand"
        except Exception as exc:
            self._emit({"kind": "portal.box.alarm_tts_render_err", "alarm_id": aid, "error": str(exc)})
            return None, "synth_or_ffmpeg_err"

    def stage_preview(self, *, user_id: str, devid: str, text: str) -> tuple[str, str]:
        if not self.enabled:
            raise PortalError("TTS_SYNTHESIS_FAILED", "目前未啟用鬧鐘語音快取目錄，無法預聽。", http_status=503)
        self._prune_files(prefix="preview_", older_than=time.time() - 300.0)
        tok = secrets.token_urlsafe(12)
        dst = os.path.join(self.cache_dir, f"preview_{tok}.m4a")
        self._render_to_path(text=text, user_id=user_id, devid=devid, dst_path=dst)
        return tok, dst

    def resolve_preview_path(self, tok: str) -> str:
        clean = str(tok or "").strip()
        if not self.enabled or not clean or not _SAFE_ID_RX.fullmatch(clean):
            return ""
        full = os.path.join(self.cache_dir, f"preview_{clean}.m4a")
        return full if (os.path.isfile(full) and os.path.getsize(full) > 0) else ""

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)


__all__ = ["AlarmTtsCache"]
