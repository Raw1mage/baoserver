"""NFS-safe shared media library store (`v1/<vid[:2]>/<video_id>/`).

Zero upward imports, zero SQLite, zero flock/xattr, zero PII in metadata.
Atomic write commits use `.tmp.<host>.<pid>.<uuid>` + `os.fsync()` +
`os.chmod(..., 0o644)` + `os.replace()` with `meta.json` committed LAST.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import IO, Any

_LOGGER = logging.getLogger("baoserver.providers.media.shared_store")


def _emit_log(log_fn: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if log_fn is not None:
        try:
            log_fn(event)
            return
        except Exception:
            pass
    _LOGGER.info("%s", json.dumps(event, ensure_ascii=False))

VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
TMP_PREFIX = ".tmp."
ALLOWED_CODECS = frozenset({"aac", "m4a_copy"})
META_ALLOWED_KEYS = frozenset({
    "schema_version", "video_id", "title", "channel_title", "duration_sec",
    "content_type", "audio_bytes", "codec", "faststart", "has_cover", "source_itag", "created_at",
})


class SharedStoreError(RuntimeError):
    """Structured non-secret error raised by SharedMediaStore."""

    def __init__(self, code: str, message: str, *, http_status: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


def validate_video_id(video_id: str) -> str:
    """Validate canonical YouTube/media item ID without normalization ambiguity."""
    raw = str(video_id or "")
    if not VIDEO_ID_RX.fullmatch(raw):
        raise SharedStoreError("SHARED_MEDIA_INVALID_ID", f"invalid shared media video_id: {raw!r}", http_status=400)
    return raw


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_host() -> str:
    try:
        raw = socket.gethostname() or "host"
    except Exception:
        raw = "host"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")[:24] or "host"


def _ensure_dir_0755(path: str) -> None:
    os.makedirs(path, mode=0o755, exist_ok=True)
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass


def validate_meta_v1(raw: Any, expected_video_id: str) -> dict[str, Any] | None:
    """Verify loaded JSON object matches MetaJsonV1 contract strictly."""
    if not isinstance(raw, dict) or not set(raw.keys()).issubset(META_ALLOWED_KEYS):
        return None
    if (
        raw.get("schema_version") != 1
        or raw.get("video_id") != expected_video_id
        or raw.get("content_type") != "audio/mp4"
        or raw.get("faststart") is not True
        or raw.get("codec") not in ALLOWED_CODECS
    ):
        return None
    audio_bytes = raw.get("audio_bytes")
    if isinstance(audio_bytes, bool) or not isinstance(audio_bytes, int) or audio_bytes < 1:
        return None
    if not isinstance(raw.get("created_at"), str) or not raw.get("created_at"):
        return None
    return dict(raw)


def build_meta_v1(
    *,
    video_id: str,
    audio_bytes: int,
    codec: str = "aac",
    faststart: bool = True,
    title: str | None = None,
    channel_title: str | None = None,
    duration_sec: int | float | None = None,
    has_cover: bool = False,
    source_itag: int | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Construct a schema-valid PII-free MetaJsonV1 payload."""
    vid = validate_video_id(video_id)
    if codec not in ALLOWED_CODECS:
        raise ValueError(f"unsupported codec: {codec!r}")
    if audio_bytes < 1:
        raise ValueError(f"audio_bytes must be >= 1, got {audio_bytes}")
    payload: dict[str, Any] = {
        "schema_version": 1,
        "video_id": vid,
        "content_type": "audio/mp4",
        "audio_bytes": int(audio_bytes),
        "codec": codec,
        "faststart": bool(faststart),
        "has_cover": bool(has_cover),
        "created_at": str(created_at or _utc_iso_now()),
    }
    if title is not None and str(title).strip():
        payload["title"] = str(title).strip()[:200]
    if channel_title is not None and str(channel_title).strip():
        payload["channel_title"] = str(channel_title).strip()[:120]
    if duration_sec is not None:
        try:
            dur = int(round(float(duration_sec)))
            if dur >= 0:
                payload["duration_sec"] = dur
        except (TypeError, ValueError):
            pass
    if source_itag is not None:
        try:
            payload["source_itag"] = int(source_itag)
        except (TypeError, ValueError):
            pass
    return payload


class SharedMediaStore:
    """Stateless filesystem accessor over `<shared_dir>/v1/<vid[:2]>/<video_id>/`."""

    def __init__(self, shared_dir: str = "", *, log_fn: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.shared_dir = os.path.abspath(os.path.expanduser(shared_dir.strip())) if str(shared_dir or "").strip() else ""
        self._log_fn = log_fn

    def is_configured(self) -> bool:
        return bool(self.shared_dir)

    def is_mounted(self) -> bool:
        if not self.shared_dir:
            return False
        try:
            return os.path.isdir(self.shared_dir) and os.access(self.shared_dir, os.R_OK | os.X_OK)
        except OSError as exc:
            self._log_io("mount_check", "", exc)
            return False

    def probe_mount(self, *, reason: str = "startup") -> bool:
        mounted = self.is_mounted()
        _emit_log(self._log_fn, {"kind": "media.shared_store.probe", "mounted": mounted, "shared_dir": self.shared_dir, "reason": reason})
        return mounted

    def v1_root(self) -> str:
        if not self.shared_dir:
            raise SharedStoreError("SHARED_MEDIA_UNMOUNTED", "shared_dir is not configured", http_status=503)
        return os.path.join(self.shared_dir, "v1")

    def track_dir(self, video_id: str) -> str:
        vid = validate_video_id(video_id)
        return os.path.join(self.v1_root(), vid[:2], vid)

    def audio_path(self, video_id: str) -> str:
        return os.path.join(self.track_dir(video_id), "audio.m4a")

    def cover_path(self, video_id: str) -> str:
        return os.path.join(self.track_dir(video_id), "cover.jpg")

    def meta_path(self, video_id: str) -> str:
        return os.path.join(self.track_dir(video_id), "meta.json")

    def _log_io(self, op: str, video_id: str, exc: OSError) -> None:
        _emit_log(self._log_fn, {"kind": "shared_media.store.io_error", "op": op, "video_id": video_id, "error": f"{type(exc).__name__}: {exc}"})

    def ensure_v1_tree(self, video_id: str) -> str:
        vid = validate_video_id(video_id)
        if not self.is_mounted():
            raise SharedStoreError("SHARED_MEDIA_UNMOUNTED", "shared_dir is not mounted", http_status=503)
        v1 = self.v1_root()
        shard = os.path.join(v1, vid[:2])
        tdir = os.path.join(shard, vid)
        for d in (v1, shard, tdir):
            _ensure_dir_0755(d)
        return tdir

    def atomic_write_stream(self, dest_path: str, writer_fn: Callable[[IO[bytes]], None], *, mode: int = 0o644) -> int:
        parent = os.path.dirname(dest_path)
        tmp_path = os.path.join(parent, f"{TMP_PREFIX}{_safe_host()}.{os.getpid()}.{uuid.uuid4().hex[:12]}")
        try:
            with open(tmp_path, "wb") as f:
                writer_fn(f)
                f.flush()
                os.fsync(f.fileno())
            size = int(os.path.getsize(tmp_path))
            os.chmod(tmp_path, mode)
            os.replace(tmp_path, dest_path)
            return size
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def atomic_write_bytes(self, dest_path: str, data: bytes, *, mode: int = 0o644) -> int:
        return self.atomic_write_stream(dest_path, lambda f: f.write(data), mode=mode)

    def atomic_copy_file(self, src_path: str, dest_path: str, *, mode: int = 0o644) -> int:
        def _copy(dst_f: IO[bytes]) -> None:
            with open(src_path, "rb") as src_f:
                shutil.copyfileobj(src_f, dst_f, length=256 * 1024)

        return self.atomic_write_stream(dest_path, _copy, mode=mode)

    def commit_track(
        self,
        video_id: str,
        *,
        audio_src_path: str | None = None,
        audio_bytes_data: bytes | None = None,
        cover_src_path: str | None = None,
        cover_bytes_data: bytes | None = None,
        title: str | None = None,
        channel_title: str | None = None,
        duration_sec: int | float | None = None,
        codec: str = "aac",
        source_itag: int | None = None,
    ) -> dict[str, Any]:
        """Atomically commit audio.m4a, optional cover.jpg, and meta.json (LAST)."""
        vid = validate_video_id(video_id)
        try:
            tdir = self.ensure_v1_tree(vid)
            audio_dst = os.path.join(tdir, "audio.m4a")
            if audio_src_path:
                written_audio = self.atomic_copy_file(audio_src_path, audio_dst, mode=0o644)
            elif audio_bytes_data is not None:
                written_audio = self.atomic_write_bytes(audio_dst, audio_bytes_data, mode=0o644)
            else:
                raise SharedStoreError("INGEST_FFMPEG_FAILED", "no audio artifact to commit", http_status=502)

            has_cover = False
            cover_dst = os.path.join(tdir, "cover.jpg")
            try:
                if cover_src_path and os.path.isfile(cover_src_path) and os.path.getsize(cover_src_path) > 0:
                    self.atomic_copy_file(cover_src_path, cover_dst, mode=0o644)
                    has_cover = True
                elif cover_bytes_data:
                    self.atomic_write_bytes(cover_dst, cover_bytes_data, mode=0o644)
                    has_cover = True
            except OSError as exc:
                _emit_log(self._log_fn, {"kind": "shared_media.cover.skipped", "video_id": vid, "error": f"{type(exc).__name__}: {exc}"})

            meta = build_meta_v1(
                video_id=vid, audio_bytes=written_audio, codec=codec, faststart=True,
                title=title, channel_title=channel_title, duration_sec=duration_sec,
                has_cover=has_cover, source_itag=source_itag,
            )
            self.atomic_write_bytes(
                os.path.join(tdir, "meta.json"),
                (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                mode=0o644,
            )
            return meta
        except SharedStoreError:
            raise
        except OSError as exc:
            self._log_io("commit_track", vid, exc)
            raise SharedStoreError("SHARED_MEDIA_UNMOUNTED", f"shared media write failed: {exc}", http_status=503) from exc

    def get_ready_paths(self, video_id: str) -> dict[str, Any] | None:
        """Return ready file paths + parsed MetaJsonV1 if audio.m4a and meta.json are both valid."""
        if not self.is_configured():
            return None
        vid = validate_video_id(video_id)
        try:
            tdir = self.track_dir(vid)
            ap, mp, cp = os.path.join(tdir, "audio.m4a"), os.path.join(tdir, "meta.json"), os.path.join(tdir, "cover.jpg")
            if not (os.path.isfile(ap) and os.path.isfile(mp)) or os.path.getsize(ap) <= 0:
                return None
            with open(mp, "r", encoding="utf-8") as f:
                meta = validate_meta_v1(json.load(f), vid)
            if meta is None or int(meta.get("audio_bytes") or 0) <= 0:
                return None
            return {
                "video_id": vid, "track_dir": tdir, "audio_path": ap, "meta_path": mp, "meta": meta,
                "cover_path": cp if os.path.isfile(cp) and os.path.getsize(cp) > 0 else None,
            }
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            if isinstance(exc, OSError):
                self._log_io("read_ready", vid, exc)
            return None

    def is_ready(self, video_id: str) -> bool:
        return self.get_ready_paths(video_id) is not None

    def get_meta(self, video_id: str) -> dict[str, Any] | None:
        info = self.get_ready_paths(video_id)
        return info["meta"] if info else None

    def touch_lru(self, video_id: str) -> None:
        """Best-effort update of meta.json mtime/atime on cache hit (safe under noatime/ro)."""
        try:
            mp = self.meta_path(video_id)
            if os.path.isfile(mp):
                os.utime(mp, None)
        except OSError:
            pass

    def iter_ready_entries(self) -> list[dict[str, Any]]:
        """Enumerate all ready v1 items with byte sizes and mtime for GC & status."""
        if not self.is_mounted():
            return []
        v1 = self.v1_root()
        if not os.path.isdir(v1):
            return []
        entries: list[dict[str, Any]] = []
        try:
            with os.scandir(v1) as shard_it:
                for shard_de in shard_it:
                    if not shard_de.is_dir(follow_symlinks=False):
                        continue
                    with os.scandir(shard_de.path) as vid_it:
                        for vid_de in vid_it:
                            vid = vid_de.name
                            if not vid_de.is_dir(follow_symlinks=False) or not VIDEO_ID_RX.fullmatch(vid):
                                continue
                            info = self.get_ready_paths(vid)
                            if not info:
                                continue
                            total_bytes, latest_mtime = 0, 0.0
                            for fname in ("audio.m4a", "cover.jpg", "meta.json"):
                                try:
                                    st = os.stat(os.path.join(vid_de.path, fname))
                                    total_bytes += int(st.st_size)
                                    if fname == "meta.json" or latest_mtime <= 0.0:
                                        latest_mtime = float(st.st_mtime)
                                except OSError:
                                    pass
                            entries.append({"video_id": vid, "track_dir": vid_de.path, "total_bytes": total_bytes, "mtime": latest_mtime, "meta": info["meta"]})
        except OSError as exc:
            self._log_io("iter_ready_entries", "", exc)
            raise SharedStoreError("GC_SWEEP_IO_ERROR", f"scan error: {exc}", http_status=500) from exc
        return entries

    def remove_track(self, video_id: str) -> int:
        """Remove a cached item safely (`meta.json` deleted FIRST) and return bytes freed."""
        vid = validate_video_id(video_id)
        tdir = self.track_dir(vid)
        freed = 0
        for fname in ("meta.json", "audio.m4a", "cover.jpg"):
            fp = os.path.join(tdir, fname)
            try:
                if os.path.exists(fp):
                    freed += int(os.path.getsize(fp))
                    os.unlink(fp)
            except OSError as exc:
                self._log_io("remove_track", vid, exc)
        try:
            with os.scandir(tdir) as it:
                for de in it:
                    if de.name.startswith(TMP_PREFIX):
                        try:
                            freed += int(de.stat().st_size)
                            os.unlink(de.path)
                        except OSError:
                            pass
            os.rmdir(tdir)
            shard = os.path.dirname(tdir)
            if os.path.isdir(shard) and not os.listdir(shard):
                os.rmdir(shard)
        except OSError:
            pass
        return freed


__all__ = [
    "ALLOWED_CODECS", "META_ALLOWED_KEYS", "SharedMediaStore", "SharedStoreError",
    "TMP_PREFIX", "VIDEO_ID_RX", "build_meta_v1", "validate_meta_v1", "validate_video_id",
]
