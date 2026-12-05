"""Background audio ingest + ffmpeg +faststart remuxer for SharedMediaStore."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from baoserver.providers.media.media_gc import MediaGarbageCollector
from baoserver.providers.media.shared_store import (
    SharedMediaStore,
    SharedStoreError,
    validate_video_id,
)

_LOGGER = logging.getLogger("baoserver.providers.media.media_ingest")


def _scratch_work_root(store: SharedMediaStore) -> str:
    if store.shared_dir and store.is_mounted():
        p = os.path.join(store.shared_dir, ".work")
        try:
            os.makedirs(p, mode=0o755, exist_ok=True)
            return p
        except OSError:
            pass
    cache_home = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    p = os.path.join(cache_home, "scratch", "baobao-media-ingest")
    os.makedirs(p, mode=0o700, exist_ok=True)
    return p


def _fetch_cover_bytes(thumb_url: str, timeout_s: float = 10.0) -> bytes | None:
    clean = str(thumb_url or "").strip()
    if not (clean.startswith("https://") or clean.startswith("http://")):
        return None
    try:
        req = urllib.request.Request(clean, headers={"User-Agent": "baoserver-media-ingest/1.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if int(getattr(resp, "status", 200)) >= 400:
                return None
            data = resp.read(2 * 1024 * 1024 + 1)
            if not data or len(data) > 2 * 1024 * 1024:
                return None
            return data
    except Exception:
        return None


def _default_download_audio(video_id: str, work_dir: str, bridge: Any | None = None) -> dict[str, Any]:
    """Download best audio asset + optional thumbnail using yt_dlp (lazy) or ytlite_bridge."""
    vid = validate_video_id(video_id)
    yt_url = f"https://www.youtube.com/watch?v={vid}"
    title: str | None = None
    channel_title: str | None = None
    duration_sec: int | None = None
    source_itag: int | None = 140
    cover_bytes: bytes | None = None

    try:
        import yt_dlp  # type: ignore[import-not-found]
    except ImportError:
        yt_dlp = None  # type: ignore[assignment]

    if yt_dlp is not None:
        out_tmpl = os.path.join(work_dir, "raw.%(ext)s")
        opts = {
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "outtmpl": out_tmpl,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(yt_url, download=True)
            if isinstance(info, dict):
                title = str(info.get("title") or "").strip() or None
                channel_title = str(info.get("channel") or info.get("uploader") or "").strip() or None
                if info.get("duration") is not None:
                    duration_sec = int(round(float(info["duration"])))
                fid = str(info.get("format_id") or "").split("+")[0]
                if fid.isdigit():
                    source_itag = int(fid)
                if info.get("thumbnail"):
                    cover_bytes = _fetch_cover_bytes(str(info["thumbnail"]))
            for fname in os.listdir(work_dir):
                if fname.startswith("raw."):
                    cand = os.path.join(work_dir, fname)
                    if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                        return {
                            "audio_path": cand,
                            "cover_bytes": cover_bytes,
                            "title": title,
                            "channel_title": channel_title,
                            "duration_sec": duration_sec,
                            "source_itag": source_itag,
                        }
        except Exception as exc:
            raise SharedStoreError("INGEST_FFMPEG_FAILED", f"yt_dlp download failed: {exc}", http_status=502) from exc

    if bridge is not None:
        try:
            resolved = bridge.resolve_audio_stream(user_id="system_ingest", video_id=vid)
            stream_url = str(resolved.get("url") or "").strip()
            if stream_url:
                headers = dict(resolved.get("http_headers") or {})
                req = urllib.request.Request(stream_url, headers=headers)
                raw_path = os.path.join(work_dir, "raw.m4a")
                with urllib.request.urlopen(req, timeout=30.0) as resp, open(raw_path, "wb") as out:
                    shutil.copyfileobj(resp, out, length=256 * 1024)
                if os.path.getsize(raw_path) > 0:
                    return {
                        "audio_path": raw_path,
                        "cover_bytes": cover_bytes,
                        "title": title or resolved.get("title"),
                        "channel_title": channel_title,
                        "duration_sec": duration_sec,
                        "source_itag": resolved.get("itag") or 140,
                    }
        except Exception as exc:
            raise SharedStoreError("INGEST_FFMPEG_FAILED", f"bridge download failed: {exc}", http_status=502) from exc

    raise SharedStoreError("INGEST_FFMPEG_FAILED", "no audio downloader available", http_status=502)


def _default_ffmpeg_remux(src_path: str, dst_path: str, ffmpeg_bin: str) -> dict[str, Any]:
    """Produce a faststart M4A (`+faststart`) via zero-loss stream copy or AAC transcode fallback."""
    copy_cmd = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-i", src_path, "-vn", "-c:a", "copy", "-movflags", "+faststart", dst_path,
    ]
    res = subprocess.run(copy_cmd, capture_output=True, text=True, timeout=180, check=False)
    if res.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0:
        return {"codec": "m4a_copy"}

    aac_cmd = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-i", src_path, "-vn", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", dst_path,
    ]
    res2 = subprocess.run(aac_cmd, capture_output=True, text=True, timeout=300, check=False)
    if res2.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0:
        return {"codec": "aac"}

    detail = (res2.stderr or res.stderr or "ffmpeg failed").strip()[:240]
    raise SharedStoreError("INGEST_FFMPEG_FAILED", detail, http_status=502)


class MediaIngestWorker:
    """Bounded deduplicated worker pool for caching tracks into SharedMediaStore."""

    def __init__(
        self,
        store: SharedMediaStore,
        *,
        bridge: Any | None = None,
        gc: MediaGarbageCollector | None = None,
        ffmpeg_bin: str = "ffmpeg",
        concurrency: int = 2,
        max_queue_size: int = 128,
        download_fn: Callable[[str, str], dict[str, Any]] | None = None,
        transcode_fn: Callable[[str, str, str], dict[str, Any]] | None = None,
        on_complete: Callable[[dict[str, Any]], None] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.bridge = bridge
        self.gc = gc
        self.ffmpeg_bin = str(ffmpeg_bin or "ffmpeg").strip() or "ffmpeg"
        self.concurrency = max(1, min(8, int(concurrency)))
        self.max_queue_size = max(1, int(max_queue_size))
        self.download_fn = download_fn
        self.transcode_fn = transcode_fn
        self.on_complete = on_complete
        self._log_fn = log_fn
        self._lock = threading.Lock()
        self._inflight: dict[str, Future[dict[str, Any]]] = {}
        self._stopped = False
        self._pool = ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="media-ingest")

    def _emit(self, event: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(event)
                return
            except Exception:
                pass
        _LOGGER.info("%s", json.dumps(event, ensure_ascii=False))

    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)

    def get_future(self, video_id: str) -> Future[dict[str, Any]] | None:
        with self._lock:
            return self._inflight.get(video_id)

    def enqueue(
        self,
        video_id: str,
        *,
        title: str | None = None,
        channel_title: str | None = None,
        duration_sec: int | float | None = None,
        trigger: str = "pin",
    ) -> dict[str, Any]:
        """Validate, deduplicate, and enqueue background download+remux+commit."""
        vid = validate_video_id(video_id)
        if not self.store.is_mounted():
            return {"ok": True, "video_id": vid, "status": "unavailable"}
        if self.store.is_ready(vid):
            return {"ok": True, "video_id": vid, "status": "ready"}
        with self._lock:
            if self._stopped:
                return {"ok": True, "video_id": vid, "status": "unavailable"}
            if vid in self._inflight:
                return {"ok": True, "video_id": vid, "status": "already_inflight"}
            if len(self._inflight) >= self.max_queue_size:
                self._emit({
                    "kind": "media.ingest.failed",
                    "video_id": vid,
                    "error_code": "INGEST_QUEUE_FULL",
                    "detail": f"inflight queue full ({self.max_queue_size})",
                })
                return {
                    "ok": False,
                    "video_id": vid,
                    "status": "unavailable",
                    "error_code": "INGEST_QUEUE_FULL",
                }
            fut = self._pool.submit(self._run_job, vid, title, channel_title, duration_sec, trigger)
            self._inflight[vid] = fut
            self._emit({"kind": "media.ingest.queued", "video_id": vid, "trigger": trigger})
            return {"ok": True, "video_id": vid, "status": "queued"}

    def _run_job(
        self,
        video_id: str,
        hint_title: str | None,
        hint_channel: str | None,
        hint_duration: int | float | None,
        trigger: str,
    ) -> dict[str, Any]:
        started = time.monotonic()
        work_root = _scratch_work_root(self.store)
        try:
            if self.store.is_ready(video_id):
                return {"ok": True, "video_id": video_id, "status": "ready"}
            with tempfile.TemporaryDirectory(prefix=f"job-{video_id}-", dir=work_root) as work_dir:
                if self.download_fn is not None:
                    dl = self.download_fn(video_id, work_dir)
                else:
                    dl = _default_download_audio(video_id, work_dir, bridge=self.bridge)
                src_audio = str(dl.get("audio_path") or "")
                if not src_audio or not os.path.isfile(src_audio) or os.path.getsize(src_audio) <= 0:
                    raise SharedStoreError("INGEST_FFMPEG_FAILED", "downloaded audio file is missing or empty", http_status=502)

                remuxed_path = os.path.join(work_dir, "faststart.m4a")
                if self.transcode_fn is not None:
                    tx = self.transcode_fn(src_audio, remuxed_path, self.ffmpeg_bin)
                else:
                    tx = _default_ffmpeg_remux(src_audio, remuxed_path, self.ffmpeg_bin)
                codec = str((tx or {}).get("codec") or "aac")

                meta = self.store.commit_track(
                    video_id,
                    audio_src_path=remuxed_path,
                    cover_src_path=dl.get("cover_path"),
                    cover_bytes_data=dl.get("cover_bytes"),
                    title=hint_title or dl.get("title"),
                    channel_title=hint_channel or dl.get("channel_title"),
                    duration_sec=hint_duration if hint_duration is not None else dl.get("duration_sec"),
                    codec=codec,
                    source_itag=dl.get("source_itag"),
                )
            if self.gc is not None:
                try:
                    self.gc.sweep_once()
                except Exception:
                    pass
            dur_ms = int(round((time.monotonic() - started) * 1000.0))
            self._emit({
                "kind": "media.ingest.completed",
                "video_id": video_id,
                "codec": meta.get("codec"),
                "audio_bytes": meta.get("audio_bytes"),
                "has_cover": meta.get("has_cover"),
                "duration_ms": dur_ms,
                "trigger": trigger,
            })
            if self.on_complete is not None:
                try:
                    self.on_complete(meta)
                except Exception:
                    pass
            return {"ok": True, "video_id": video_id, "status": "ready", "meta": meta}
        except Exception as exc:
            err_code = getattr(exc, "code", None) or "INGEST_FFMPEG_FAILED"
            self._emit({
                "kind": "media.ingest.failed",
                "video_id": video_id,
                "error_code": err_code,
                "detail": str(exc)[:240],
            })
            return {"ok": False, "video_id": video_id, "status": "unavailable", "error_code": err_code}
        finally:
            with self._lock:
                self._inflight.pop(video_id, None)

    def shutdown(self, wait: bool = True) -> None:
        with self._lock:
            self._stopped = True
        self._pool.shutdown(wait=wait)


__all__ = ["MediaIngestWorker"]
