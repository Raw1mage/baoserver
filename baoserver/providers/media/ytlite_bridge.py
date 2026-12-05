"""Lazy-imported, tenant-isolated adapter wrapping vendor/ytlite ytlite_core (A2)."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import inspect
import os
import sys
import threading
import time
from typing import Any, Callable
import urllib.parse

from baoserver.core.media_models import MediaTrack
from baoserver.providers.media.ytlite import YtliteError, media_track_from_ytlite
from baoserver.providers.media.ytlite_dedup import dedup_playlists, dedup_tracks


def _overfetch_limit(limit: int, ceiling: int, *, max_extra: int = 12, min_extra: int = 6) -> int:
    return limit if limit >= ceiling else min(ceiling, limit + min(max_extra, max(min_extra, limit // 2)))

_VENDOR_YTLITE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "vendor", "ytlite")
)


def _ensure_vendor_sys_path() -> None:
    if os.path.isdir(_VENDOR_YTLITE_DIR) and _VENDOR_YTLITE_DIR not in sys.path:
        sys.path.insert(0, _VENDOR_YTLITE_DIR)


def _fld(obj: Any, key: str, default: Any = None) -> Any:
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _load_ytlite_core() -> Any:
    _ensure_vendor_sys_path()
    try:
        import ytlite_core  # type: ignore[import-not-found]

        return ytlite_core
    except ImportError as exc:
        raise YtliteError(
            "YTLITE_CORE_UNAVAILABLE",
            f"ytlite_core runtime dependencies missing ({exc}); run inside /opt/baoserver/venv or test venv",
            http_status=503,
        ) from exc


def _translate_core_error(exc: Exception) -> YtliteError:
    if isinstance(exc, YtliteError):
        return exc
    name = type(exc).__name__
    msg = str(exc) or name
    if name == "InvalidIdentifierError":
        return YtliteError("invalid_input", msg, http_status=422)
    if name == "LiveStreamUnsupportedError":
        return YtliteError("live_only", msg, http_status=422)
    if name == "MediaNotFoundError":
        return YtliteError("not_found", msg, http_status=404)
    if name in ("UpstreamTimeoutError", "TimeoutError"):
        return YtliteError("timeout", msg, http_status=504)
    return YtliteError("upstream_error", msg, http_status=502)


class YtliteCoreBridge:
    """Thread-safe, deadlock-free sync adapter for headless async ytlite_core with user_id cache isolation."""

    def __init__(
        self,
        *,
        invidious_url: str | None = None,
        enable_ytdlp_fallback: bool = True,
        timeout_s: float = 10.0,
        transport: Any = None,
        ytdlp_extractor: Callable[[str, dict[str, Any]], Any] | None = None,
        client_factory: Callable[[], Any] | None = None,
        cache_ttl_s: float = 300.0,
        max_cache_entries: int = 256,
        max_workers: int = 4,
        wall_clock: Callable[[], float] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.invidious_url = (invidious_url or "").strip().rstrip("/") or None
        self.enable_ytdlp_fallback = bool(enable_ytdlp_fallback)
        self.timeout_s = max(1.0, min(30.0, float(timeout_s)))
        self.transport = transport
        self.ytdlp_extractor = ytdlp_extractor
        self._client_factory = client_factory
        self._cache_ttl_s = max(1.0, float(cache_ttl_s))
        self._max_cache_entries = max(16, int(max_cache_entries))
        self._now = wall_clock or time.monotonic
        self._log_fn = log_fn
        self._executor = ThreadPoolExecutor(max_workers=max(1, int(max_workers)), thread_name_prefix="ytlite-bridge")
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()

    def close(self) -> None:
        self._executor.shutdown(wait=False)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def _cache_get(self, key: tuple[Any, ...]) -> tuple[bool, Any]:
        now = self._now()
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None:
                return False, None
            exp, val = entry
            if now >= exp:
                self._cache.pop(key, None)
                return False, None
            self._cache.move_to_end(key)
            return True, val

    def _cache_set(self, key: tuple[Any, ...], val: Any) -> None:
        exp = self._now() + self._cache_ttl_s
        with self._cache_lock:
            self._cache[key] = (exp, val)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max_cache_entries:
                self._cache.popitem(last=False)

    @staticmethod
    def _require_user_id(user_id: str) -> str:
        uid = str(user_id or "").strip()
        if not uid:
            raise YtliteError("invalid_input", "user_id is required for tenant cache isolation", http_status=400)
        return uid

    def _run_client_op(self, op_fn: Callable[[Any], Any], *, timeout_override_s: float | None = None) -> Any:
        eff_timeout = max(1.0, float(timeout_override_s if timeout_override_s is not None else self.timeout_s))

        def _worker() -> Any:
            async def _runner() -> Any:
                if self._client_factory is not None:
                    client = self._client_factory()
                    if hasattr(client, "__aenter__") and hasattr(client, "__aexit__"):
                        async with client as entered:
                            return await op_fn(entered)
                    try:
                        return await op_fn(client)
                    finally:
                        close_fn = getattr(client, "aclose", None)
                        if callable(close_fn):
                            res = close_fn()
                            if inspect.isawaitable(res):
                                await res
                core = _load_ytlite_core()
                cfg = core.YtliteCoreConfig(
                    invidious_url=self.invidious_url,
                    transport=self.transport,
                    enable_ytdlp_fallback=self.enable_ytdlp_fallback,
                    timeout_s=eff_timeout,
                    ytdlp_extractor=self.ytdlp_extractor,
                )
                async with core.YtliteCoreClient(cfg) as client:
                    return await op_fn(client)

            return asyncio.run(_runner())

        fut = self._executor.submit(_worker)
        try:
            return fut.result(timeout=eff_timeout + 5.0)
        except FuturesTimeoutError as exc:
            raise YtliteError("timeout", f"ytlite_core bridge timed out after {eff_timeout}s", http_status=504) from exc
        except YtliteError:
            raise
        except Exception as exc:
            raise _translate_core_error(exc) from exc

    def parse_youtube_url(self, url: str) -> dict[str, Any]:
        """Parse YouTube URL using ytlite_core.parse_youtube_url lazily."""
        core = _load_ytlite_core()
        parsed = core.parse_youtube_url(str(url or ""))
        return parsed.to_dict() if hasattr(parsed, "to_dict") else dict(parsed)

    def extract_youtube_video_id(self, raw: str) -> str | None:
        core = _load_ytlite_core()
        return core.extract_youtube_video_id(str(raw or ""))

    def search_videos(self, *, user_id: str, query: str, page: int = 1, limit: int = 20) -> dict[str, Any]:
        uid = self._require_user_id(user_id)
        q = str(query or "").strip()
        if not q:
            raise YtliteError("invalid_input", "query must not be empty", http_status=400)
        p = max(1, int(page))
        lim = max(1, min(50, int(limit)))
        ck = (uid, "search", q.lower(), p, lim)
        hit, cached = self._cache_get(ck)
        if hit:
            return {**cached, "tracks": list(cached.get("tracks") or [])}
        fetch_lim = _overfetch_limit(lim, 50)
        res = self._run_client_op(lambda c: c.search_videos(q, page=p, limit=fetch_lim))
        raw_tracks = getattr(res, "tracks", None) if not isinstance(res, dict) else res.get("tracks", [])
        deduped = dedup_tracks([media_track_from_ytlite(t) for t in (raw_tracks or [])])
        raw_more = bool(getattr(res, "has_more", False) if not isinstance(res, dict) else res.get("has_more", False))
        out = {
            "query": q,
            "page": p,
            "limit": lim,
            "has_more": raw_more or len(deduped) > lim,
            "tracks": deduped[:lim],
            "source": str(getattr(res, "source", "ytlite_core") if not isinstance(res, dict) else res.get("source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return {**out, "tracks": list(out["tracks"])}

    def get_video_metadata(self, *, user_id: str, video_id: str) -> dict[str, Any]:
        uid = self._require_user_id(user_id)
        vid = str(video_id or "").strip()
        if not vid:
            raise YtliteError("invalid_input", "video_id is required", http_status=400)
        ck = (uid, "video", vid)
        hit, cached = self._cache_get(ck)
        if hit:
            return dict(cached)
        meta = self._run_client_op(lambda c: c.get_video_metadata(vid))
        track = media_track_from_ytlite(meta)
        out = {
            "kind": "video",
            "source_id": track.video_id,
            "title": track.title,
            "tracks": [track],
            "source": str(getattr(meta, "source", "ytlite_core") if not isinstance(meta, dict) else meta.get("source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return dict(out)

    def get_channel_details(self, *, user_id: str, channel_id_or_handle: str) -> dict[str, Any]:
        uid = self._require_user_id(user_id)
        target = str(channel_id_or_handle or "").strip()
        if not target:
            raise YtliteError("invalid_input", "channel_id_or_handle is required", http_status=400)
        ck = (uid, "channel", target)
        hit, cached = self._cache_get(ck)
        if hit:
            return dict(cached)
        det = self._run_client_op(lambda c: c.get_channel_details(target))
        vids = getattr(det, "videos", None) if not isinstance(det, dict) else det.get("videos", [])
        cid = str(getattr(det, "channel_id", target) if not isinstance(det, dict) else det.get("channel_id", target))
        out = {
            "kind": "channel",
            "source_id": cid,
            "channel_id": cid,
            "title": str(getattr(det, "title", target) if not isinstance(det, dict) else det.get("title", target)),
            "handle": getattr(det, "handle", None) if not isinstance(det, dict) else det.get("handle"),
            "avatar": str(getattr(det, "avatar", "") if not isinstance(det, dict) else det.get("avatar", "")),
            "tracks": [media_track_from_ytlite(t) for t in (vids or [])],
            "source": str(getattr(det, "source", "ytlite_core") if not isinstance(det, dict) else det.get("source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return dict(out)

    @staticmethod
    def _playlist_summary_dict(row: Any) -> dict[str, Any]:
        d = row.to_dict() if hasattr(row, "to_dict") else dict(row)
        pid = str(d.get("playlist_id") or "").strip()
        return {
            "playlist_id": pid,
            "title": str(d.get("title") or pid),
            "thumbnail": str(d.get("thumbnail") or ""),
            "video_count": int(d.get("video_count") or 0),
            "author": str(d.get("author") or ""),
            "author_id": str(d.get("author_id") or ""),
        }

    def get_channel_playlists(self, *, user_id: str, channel_id_or_handle: str) -> list[dict[str, Any]]:
        uid = self._require_user_id(user_id)
        target = str(channel_id_or_handle or "").strip()
        if not target:
            raise YtliteError("invalid_input", "channel_id_or_handle is required", http_status=400)
        ck = (uid, "channel_pls", target)
        hit, cached = self._cache_get(ck)
        if hit:
            return list(cached)
        pls = self._run_client_op(lambda c: c.get_channel_playlists(target))
        out = [self._playlist_summary_dict(row) for row in (pls or [])]
        self._cache_set(ck, out)
        return list(out)

    def search_playlists(self, *, user_id: str, query: str, page: int = 1, limit: int = 10) -> dict[str, Any]:
        """Search YouTube public playlists with tenant-isolated cache."""
        uid = self._require_user_id(user_id)
        q = str(query or "").strip()
        if not q:
            raise YtliteError("invalid_input", "query must not be empty", http_status=400)
        p = max(1, int(page))
        lim = max(1, min(30, int(limit)))
        ck = (uid, "search_pl", q.lower(), p, lim)
        hit, cached = self._cache_get(ck)
        if hit:
            return {**cached, "playlists": list(cached.get("playlists") or [])}
        fetch_lim = _overfetch_limit(lim, 30, max_extra=6, min_extra=3)
        res = self._run_client_op(lambda c: c.search_playlists(q, page=p, limit=fetch_lim))
        raw_pls = _fld(res, "playlists") or []
        deduped = dedup_playlists([self._playlist_summary_dict(row) for row in raw_pls])
        out = {
            "query": q,
            "page": p,
            "limit": lim,
            "has_more": bool(_fld(res, "has_more", False)) or len(deduped) > lim,
            "playlists": deduped[:lim],
            "source": str(_fld(res, "source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return {**out, "playlists": list(out["playlists"])}

    def search_catalog(
        self,
        *,
        user_id: str,
        query: str,
        page: int = 1,
        limit: int = 20,
        playlist_limit: int = 6,
    ) -> dict[str, Any]:
        """Combined video + public playlist search with strict per-user_id cache isolation."""
        uid = self._require_user_id(user_id)
        q = str(query or "").strip()
        if not q:
            raise YtliteError("invalid_input", "query must not be empty", http_status=400)
        p = max(1, int(page))
        lim = max(1, min(50, int(limit)))
        pl_lim = max(0, min(20, int(playlist_limit)))
        ck = (uid, "search_catalog", q.lower(), p, lim, pl_lim)
        hit, cached = self._cache_get(ck)
        if hit:
            return {
                **cached,
                "tracks": list(cached.get("tracks") or []),
                "playlists": list(cached.get("playlists") or []),
            }
        fetch_lim = _overfetch_limit(lim, 50)
        fetch_pl_lim = 0 if pl_lim == 0 else _overfetch_limit(pl_lim, 20, max_extra=6, min_extra=3)
        res = self._run_client_op(lambda c: c.search_catalog(q, page=p, limit=fetch_lim, playlist_limit=fetch_pl_lim))
        deduped_tracks = dedup_tracks([media_track_from_ytlite(t) for t in (_fld(res, "tracks") or [])])
        deduped_pls = dedup_playlists([self._playlist_summary_dict(row) for row in (_fld(res, "playlists") or [])])
        out = {
            "query": q,
            "page": p,
            "limit": lim,
            "has_more": bool(_fld(res, "has_more", False)) or len(deduped_tracks) > lim,
            "tracks": deduped_tracks[:lim],
            "playlists": deduped_pls[:pl_lim],
            "source": str(_fld(res, "source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return {**out, "tracks": list(out["tracks"]), "playlists": list(out["playlists"])}

    def get_playlist_details(
        self,
        *,
        user_id: str,
        playlist_id: str,
        page: int = 1,
        max_tracks: int | None = None,
    ) -> dict[str, Any]:
        uid = self._require_user_id(user_id)
        pid = str(playlist_id or "").strip()
        if not pid:
            raise YtliteError("invalid_input", "playlist_id is required", http_status=400)
        p = max(1, int(page))
        cap = None if max_tracks is None else max(1, min(200, int(max_tracks)))
        ck = (uid, "playlist", pid, p, cap)
        hit, cached = self._cache_get(ck)
        if hit:
            return dict(cached)

        def _invoke(c: Any) -> Any:
            sig = inspect.signature(c.get_playlist_details)
            kw: dict[str, Any] = {}
            if "page" in sig.parameters:
                kw["page"] = p
            if "max_tracks" in sig.parameters:
                kw["max_tracks"] = cap
            return c.get_playlist_details(pid, **kw)

        det = self._run_client_op(_invoke)
        raw_tracks = _fld(det, "tracks") or []
        tracks = [media_track_from_ytlite(t) for t in raw_tracks]
        if cap is not None:
            tracks = tracks[:cap]
        out_pid = str(_fld(det, "playlist_id", pid))
        out = {
            "kind": "playlist",
            "source_id": out_pid,
            "playlist_id": out_pid,
            "title": str(_fld(det, "title", pid)),
            "author": str(_fld(det, "author", "")),
            "video_count": max(len(tracks), int(_fld(det, "video_count", 0) or 0)),
            "page": p,
            "tracks": tracks,
            "source": str(_fld(det, "source", "ytlite_core")),
        }
        self._cache_set(ck, out)
        return dict(out)

    def resolve_url(self, *, user_id: str, url: str) -> dict[str, Any]:
        """Resolve any YouTube video, playlist, or channel URL/handle cleanly."""
        uid = self._require_user_id(user_id)
        clean = str(url or "").strip()
        if not clean:
            raise YtliteError("invalid_input", "url must not be empty", http_status=400)
        parsed = self.parse_youtube_url(clean)
        kind = str(parsed.get("kind") or "unknown")
        if kind == "video" and parsed.get("video_id"):
            return self.get_video_metadata(user_id=uid, video_id=str(parsed["video_id"]))
        if kind == "playlist" and parsed.get("playlist_id"):
            return self.get_playlist_details(user_id=uid, playlist_id=str(parsed["playlist_id"]))
        if kind == "channel":
            target = str(parsed.get("channel_id") or parsed.get("channel_handle") or clean)
            det = self.get_channel_details(user_id=uid, channel_id_or_handle=target)
            det["playlists"] = self.get_channel_playlists(user_id=uid, channel_id_or_handle=target)
            return det
        raise YtliteError("invalid_input", f"unsupported YouTube URL or identifier: {clean!r}", http_status=400)

    def resolve_audio_stream(self, *, user_id: str, video_id: str) -> dict[str, Any]:
        self._require_user_id(user_id)
        vid = str(video_id or "").strip()
        if not vid:
            raise YtliteError("invalid_input", "video_id is required", http_status=400)
        info = self._run_client_op(lambda c: c.resolve_audio_stream(vid))
        return info.to_dict() if hasattr(info, "to_dict") else dict(info)


__all__ = ["YtliteCoreBridge"]
