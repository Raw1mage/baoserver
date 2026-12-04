"""Pure-Python StandaloneMediaClient (yt-dlp + deno + RSS + Range proxy) & MediaRouterClient (A3)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from baoserver.providers.media.range_proxy import (
    RangeAudioProxy,
    ResolvedStreamUrl,
    ResolvedUrlCache,
    StandaloneAudioStream,
    extract_url_expire_epoch,
)
from baoserver.providers.media.rss_channels import ChannelSearchResult, ResolvedChannel, RssChannelClient
from baoserver.providers.media.ytlite import MediaTrack, YtliteClient, YtliteError

_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_ENGINE_MODES = frozenset({"standalone", "hybrid", "external_ytlite"})


class StandaloneMediaClient:
    """Self-contained pure-Python YouTube audio client (yt-dlp + deno + Atom RSS + Range proxy)."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        deno_bin: str = "/usr/local/bin/deno",
        timeout_s: float = 10.0,
        search_limit: int = 5,
        skip_live: bool = True,
        min_duration_s: int = 0,
        max_duration_s: int = 0,
        ytdlp_cache_ttl_s: int = 600,
        rss_cache_ttl_s: int = 300,
        rss_timeout_s: float = 8.0,
        invidious_api_url: str = "",
        ytdlp_module: Any = None,
        search_backend_fn: Callable[[str, int, float], list[dict[str, Any]]] | None = None,
        resolve_backend_fn: Callable[[str], ResolvedStreamUrl] | None = None,
        open_segment_fn: Any = None,
        rss_client: RssChannelClient | None = None,
        wall_clock: Callable[[], float] | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._cfg_lock = threading.RLock()
        self.enabled = bool(enabled)
        self.deno_bin = (deno_bin or "/usr/local/bin/deno").strip()
        self.timeout_s = max(1.0, float(timeout_s))
        self.search_limit = max(1, int(search_limit))
        self.skip_live = bool(skip_live)
        self.min_duration_s = max(0, int(min_duration_s))
        self.max_duration_s = max(0, int(max_duration_s))
        self.ytdlp_cache_ttl_s = max(1, int(ytdlp_cache_ttl_s))
        self.invidious_api_url = (invidious_api_url or "").strip().rstrip("/")

        self._ytdlp_module = ytlp_override = ytdlp_module
        self._search_backend_fn = search_backend_fn
        self._resolve_backend_fn = resolve_backend_fn
        self._log_fn = log_fn
        self._binary_health_lock = threading.Lock()

        self.cache = ResolvedUrlCache(ttl_s=self.ytdlp_cache_ttl_s, wall_clock=wall_clock)
        self.range_proxy = RangeAudioProxy(
            self._resolve_for_proxy,
            open_segment_fn=open_segment_fn,
            cache=self.cache,
            timeout_s=self.timeout_s,
            log_fn=log_fn,
        )
        self.rss = rss_client or RssChannelClient(
            cache_ttl_s=rss_cache_ttl_s,
            timeout_s=rss_timeout_s,
            log_fn=log_fn,
        )
        del ytlp_override

    def is_enabled(self) -> bool:
        with self._cfg_lock:
            return self.enabled

    def configure_runtime(
        self,
        *,
        enabled: bool | None = None,
        deno_bin: str | None = None,
        timeout_s: float | None = None,
        search_limit: int | None = None,
        skip_live: bool | None = None,
        min_duration_s: int | None = None,
        max_duration_s: int | None = None,
        ytdlp_cache_ttl_s: int | None = None,
        rss_cache_ttl_s: int | None = None,
        rss_timeout_s: float | None = None,
        invidious_api_url: str | None = None,
    ) -> None:
        with self._cfg_lock:
            if enabled is not None:
                self.enabled = bool(enabled)
            if deno_bin is not None:
                self.deno_bin = deno_bin.strip() or "/usr/local/bin/deno"
            if timeout_s is not None:
                self.timeout_s = max(1.0, float(timeout_s))
                self.range_proxy.timeout_s = self.timeout_s
            if search_limit is not None:
                self.search_limit = max(1, int(search_limit))
            if skip_live is not None:
                self.skip_live = bool(skip_live)
            if min_duration_s is not None:
                self.min_duration_s = max(0, int(min_duration_s))
            if max_duration_s is not None:
                self.max_duration_s = max(0, int(max_duration_s))
            if ytlp := ytdlp_cache_ttl_s:
                self.ytdlp_cache_ttl_s = max(1, int(ytlp))
                self.cache.configure(ttl_s=self.ytdlp_cache_ttl_s)
            if rss_cache_ttl_s is not None or rss_timeout_s is not None:
                self.rss.configure(
                    cache_ttl_s=rss_cache_ttl_s if rss_cache_ttl_s is not None else self.rss.cache_ttl_s,
                    timeout_s=rss_timeout_s if rss_timeout_s is not None else self.rss.timeout_s,
                )
            if invidious_api_url is not None:
                self.invidious_api_url = invidious_api_url.strip().rstrip("/")

    def _get_ytdlp(self) -> Any:
        if self._ytdlp_module is not None:
            return self._ytdlp_module
        try:
            import yt_dlp  # type: ignore[import-not-found]
        except ImportError as exc:
            raise YtliteError(
                "ytdlp_missing",
                "yt-dlp is not installed in baoserver runtime environment",
                http_status=503,
            ) from exc
        return yt_dlp

    def check_deno_binary(self) -> tuple[bool, str]:
        with self._cfg_lock:
            deno_path = self.deno_bin
        if not deno_path or not os.path.isfile(deno_path) or not os.access(deno_path, os.X_OK):
            return False, "missing"
        try:
            proc = subprocess.run(
                [deno_path, "--version"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode != 0:
                return False, "error"
            first_line = (proc.stdout or "").strip().splitlines()[0] if proc.stdout else ""
            ver = first_line.replace("deno", "").strip() or "unknown"
            return True, ver
        except Exception:
            return False, "error"

    def _ydl_opts(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._cfg_lock:
            timeout_s = self.timeout_s
            deno_path = self.deno_bin
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": timeout_s,
            "nocheckcertificate": False,
        }
        if deno_path and os.path.isfile(deno_path):
            opts["js_runtimes"] = {"deno": {"path": deno_path}}
        if extra:
            opts.update(extra)
        return opts

    def _filter_entries(
        self,
        raw_results: list[dict[str, Any]],
        *,
        skip_live: bool,
        min_duration_s: int,
        max_duration_s: int,
        query: str,
    ) -> list[MediaTrack]:
        tracks: list[MediaTrack] = []
        saw_live = False
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("videoId") or item.get("id") or "").strip()
            if not vid or not _VIDEO_ID_RX.fullmatch(vid):
                continue
            live_status = str(item.get("live_status") or "").strip().lower()
            live_now = bool(item.get("liveNow") or item.get("is_live") or live_status == "is_live")
            if live_now and skip_live:
                saw_live = True
                continue
            try:
                length_s = max(0, int(item.get("lengthSeconds") or item.get("duration") or 0))
            except (TypeError, ValueError):
                length_s = 0
            if min_duration_s > 0 and not live_now and length_s < min_duration_s:
                continue
            if max_duration_s > 0 and not live_now and length_s > max_duration_s:
                continue
            title = str(item.get("title") or vid).strip()
            author = str(item.get("author") or item.get("channel") or item.get("uploader") or "").strip()
            author_id = str(item.get("authorId") or item.get("channel_id") or "").strip()
            thumb = str(item.get("thumbnail") or "").strip()
            tracks.append(
                MediaTrack(
                    video_id=vid,
                    title=title or vid,
                    author=author,
                    author_id=author_id,
                    length_seconds=length_s,
                    thumbnail=thumb,
                    live_now=live_now,
                )
            )
        if not tracks and saw_live:
            raise YtliteError("live_only", f"only live streams found for query {query!r}", http_status=422)
        return tracks

    def search(
        self,
        query: str,
        *,
        limit: int | None = None,
        skip_live: bool | None = None,
        min_duration_s: int | None = None,
        max_duration_s: int | None = None,
    ) -> list[MediaTrack]:
        q = (query or "").strip()
        if not q or len(q) > 200:
            raise YtliteError("invalid_query", "query must be 1..200 characters", http_status=400)
        with self._cfg_lock:
            eff_limit = max(1, min(20, int(limit if limit is not None else self.search_limit)))
            eff_skip_live = self.skip_live if skip_live is None else bool(skip_live)
            eff_min_dur = self.min_duration_s if min_duration_s is None else max(0, int(min_duration_s))
            eff_max_dur = self.max_duration_s if max_duration_s is None else max(0, int(max_duration_s))
            timeout_s = self.timeout_s

        if self._search_backend_fn is not None:
            raw_entries = self._search_backend_fn(q, eff_limit, timeout_s)
        else:
            yt_dlp = self._get_ytdlp()
            opts = self._ydl_opts({"extract_flat": "in_playlist", "skip_download": True})
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(f"ytsearch{eff_limit}:{q}", download=False)
            except YtliteError:
                raise
            except Exception as exc:
                raise YtliteError("search_failed", f"yt-dlp search failed: {exc}", http_status=502) from exc
            raw_entries = list((info or {}).get("entries") or [])

        return self._filter_entries(
            raw_entries,
            skip_live=eff_skip_live,
            min_duration_s=eff_min_dur,
            max_duration_s=eff_max_dur,
            query=q,
        )

    def _head_content_length(self, url: str, headers: Mapping[str, str], timeout_s: float) -> int:
        req = urllib.request.Request(url, headers=dict(headers), method="HEAD")
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                return int(cl)
        return 0

    def _resolve_for_proxy(self, video_id: str) -> ResolvedStreamUrl:
        vid = (video_id or "").strip()
        if not _VIDEO_ID_RX.fullmatch(vid):
            raise YtliteError("invalid_video_id", f"invalid videoId: {video_id!r}", http_status=400)
        if self._resolve_backend_fn is not None:
            return self._resolve_backend_fn(vid)

        deno_ok, _ = self.check_deno_binary()
        if not deno_ok:
            raise YtliteError(
                "deno_missing",
                f"configured deno binary missing or not executable: {self.deno_bin}",
                http_status=503,
            )

        yt_dlp = self._get_ytdlp()
        opts = self._ydl_opts({"format": "140/bestaudio[ext=m4a]/bestaudio", "skip_download": True})
        url_watch = f"https://www.youtube.com/watch?v={urllib.parse.quote(vid, safe='')}"
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url_watch, download=False)
        except YtliteError:
            raise
        except Exception as exc:
            raise YtliteError("extract_failed", f"yt-dlp extract failed for {vid}: {exc}", http_status=502) from exc

        if not isinstance(info, dict) or not info.get("url"):
            raise YtliteError("extract_failed", f"yt-dlp returned no audio URL for {vid}", http_status=502)

        direct_url = str(info["url"])
        http_headers = {str(k): str(v) for k, v in (info.get("http_headers") or {}).items()}
        cl = int(info.get("filesize") or info.get("filesize_approx") or 0)
        if cl <= 0:
            try:
                cl = self._head_content_length(direct_url, http_headers, self.timeout_s)
            except Exception as exc:
                raise YtliteError("extract_failed", f"could not determine audio content_length: {exc}", http_status=502) from exc
        if cl <= 0:
            raise YtliteError("extract_failed", f"audio content_length unavailable for {vid}", http_status=502)

        return ResolvedStreamUrl(
            video_id=vid,
            url=direct_url,
            content_length=cl,
            content_type="audio/mp4",
            http_headers=http_headers,
            expires_at_epoch=extract_url_expire_epoch(direct_url),
        )

    def open_audio_stream(
        self,
        video_id: str,
        *,
        method: str = "GET",
        range_header: str | None = None,
    ) -> StandaloneAudioStream:
        return self.range_proxy.open_audio_stream(video_id, method=method, range_header=range_header)

    def probe_stream_head(self, video_id: str) -> dict[str, Any]:
        t0 = time.monotonic()
        stream = self.open_audio_stream(video_id, method="HEAD")
        try:
            return {
                "ok": stream.status in (200, 206),
                "status": stream.status,
                "http_status": stream.status,
                "content_length": stream.content_length,
                "content_type": stream.content_type,
                "accept_ranges": stream.accept_ranges,
                "latency_ms": max(0, int((time.monotonic() - t0) * 1000)),
            }
        finally:
            stream.close()

    def fetch_channel_videos(self, channel_id: str, *, limit: int = 15) -> list[MediaTrack]:
        return self.rss.fetch_channel_videos(channel_id, limit=limit)

    def resolve_channel(self, raw_input: str) -> ResolvedChannel:
        return self.rss.resolve_channel(raw_input)

    def search_channels(self, query: str, *, limit: int = 6) -> list[ChannelSearchResult]:
        return self.rss.search_channels(query, limit=limit)

    def probe_health(
        self,
        query: str = "理財達人秀",
        *,
        check_stream: bool = True,
        rss_probe_channel_id: str = "UC_x5XG1OV2P6uZZ5FSM9Ttw",
    ) -> dict[str, Any]:
        yt_ver = "missing"
        try:
            yt_mod = self._get_ytdlp()
            yt_ver = str(getattr(getattr(yt_mod, "version", None), "__version__", "installed"))
        except YtliteError:
            yt_ver = "missing"

        deno_ok, deno_ver = self.check_deno_binary()
        rss_ms: int | None = None
        if rss_probe_channel_id:
            t_rss = time.monotonic()
            try:
                self.rss.fetch_channel_videos(rss_probe_channel_id, limit=3)
                rss_ms = max(0, int((time.monotonic() - t_rss) * 1000))
            except YtliteError:
                rss_ms = None

        t_search = time.monotonic()
        tracks = self.search(query, limit=3)
        search_ms = max(0, int((time.monotonic() - t_search) * 1000))

        stream_probe: dict[str, Any] | None = None
        resolve_ms = 0
        if check_stream and tracks:
            stream_probe = self.probe_stream_head(tracks[0].video_id)
            resolve_ms = self.cache.last_resolve_latency_ms
        return {
            "ok": bool(tracks) and (stream_probe["ok"] if stream_probe is not None else True),
            "engine_mode": "standalone",
            "yt_dlp_version": yt_ver,
            "deno_ok": deno_ok,
            "deno_version": deno_ver,
            "rss_latency_ms": rss_ms,
            "search_latency_ms": search_ms,
            "resolve_latency_ms": resolve_ms,
            "cache_hit": self.cache.last_cache_hit,
            "stream_probe": stream_probe,
            "tracks": [
                {
                    "video_id": t.video_id,
                    "title": t.title,
                    "author": t.author,
                    "length_seconds": t.length_seconds,
                }
                for t in tracks
            ],
        }

    def telemetry_snapshot(self) -> dict[str, Any]:
        snap = self.range_proxy.stats()
        snap.update(self.rss.stats())
        return snap


class MediaRouterClient:
    """Thread-safe media router multiplexing standalone, hybrid, and external_ytlite backends."""

    def __init__(
        self,
        *,
        engine_mode: str = "standalone",
        standalone: StandaloneMediaClient,
        external: YtliteClient | None = None,
        invidious_api_url: str = "",
        enabled: bool = True,
    ) -> None:
        norm_mode = (engine_mode or "standalone").strip().lower()
        if norm_mode not in ALLOWED_ENGINE_MODES:
            raise YtliteError("invalid_config", f"invalid engine_mode: {engine_mode!r}")
        self._lock = threading.RLock()
        self.engine_mode = norm_mode
        self.standalone = standalone
        self.external = external
        self.invidious_api_url = (invidious_api_url or "").strip().rstrip("/")
        self.enabled = bool(enabled)

    @classmethod
    def from_config(
        cls,
        yt_cfg: Any,
        *,
        token_resolver: Callable[[], str] | None = None,
        standalone_client: StandaloneMediaClient | None = None,
        external_client: YtliteClient | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> "MediaRouterClient":
        st = standalone_client or StandaloneMediaClient(
            enabled=yt_cfg.enabled,
            deno_bin=getattr(yt_cfg, "deno_bin", "/usr/local/bin/deno"),
            timeout_s=yt_cfg.timeout_s,
            search_limit=yt_cfg.search_limit,
            skip_live=yt_cfg.skip_live,
            min_duration_s=yt_cfg.min_duration_s,
            max_duration_s=yt_cfg.max_duration_s,
            ytdlp_cache_ttl_s=getattr(yt_cfg, "ytdlp_cache_ttl_s", 600),
            rss_cache_ttl_s=getattr(yt_cfg, "rss_cache_ttl_s", 300),
            rss_timeout_s=getattr(yt_cfg, "rss_timeout_s", 8.0),
            invidious_api_url=getattr(yt_cfg, "invidious_api_url", ""),
            log_fn=log_fn,
        )
        ext = external_client
        if ext is None and getattr(yt_cfg, "base_url", ""):
            ext = YtliteClient(
                base_url=yt_cfg.base_url,
                token_file=yt_cfg.token_file,
                timeout_s=yt_cfg.timeout_s,
                search_limit=yt_cfg.search_limit,
                enabled=yt_cfg.enabled,
                skip_live=yt_cfg.skip_live,
                min_duration_s=yt_cfg.min_duration_s,
                max_duration_s=yt_cfg.max_duration_s,
                token_resolver=token_resolver,
            )
        return cls(
            engine_mode=getattr(yt_cfg, "engine_mode", "standalone"),
            standalone=st,
            external=ext,
            invidious_api_url=getattr(yt_cfg, "invidious_api_url", ""),
            enabled=yt_cfg.enabled,
        )

    def is_enabled(self) -> bool:
        with self._lock:
            return self.enabled

    def configure_runtime(
        self,
        *,
        engine_mode: str | None = None,
        base_url: str | None = None,
        invidious_api_url: str | None = None,
        deno_bin: str | None = None,
        ytdlp_cache_ttl_s: int | None = None,
        rss_cache_ttl_s: int | None = None,
        rss_timeout_s: float | None = None,
        token_file: str | None = None,
        token_resolver: Callable[[], str] | None = None,
        timeout_s: float | None = None,
        search_limit: int | None = None,
        enabled: bool | None = None,
        skip_live: bool | None = None,
        min_duration_s: int | None = None,
        max_duration_s: int | None = None,
    ) -> None:
        with self._lock:
            if engine_mode is not None:
                norm_mode = engine_mode.strip().lower()
                if norm_mode not in ALLOWED_ENGINE_MODES:
                    raise YtliteError("invalid_config", f"invalid engine_mode: {engine_mode!r}")
                self.engine_mode = norm_mode
            if enabled is not None:
                self.enabled = bool(enabled)
            if invidious_api_url is not None:
                self.invidious_api_url = invidious_api_url.strip().rstrip("/")
            self.standalone.configure_runtime(
                enabled=enabled,
                deno_bin=deno_bin,
                timeout_s=timeout_s,
                search_limit=search_limit,
                skip_live=skip_live,
                min_duration_s=min_duration_s,
                max_duration_s=max_duration_s,
                ytdlp_cache_ttl_s=ytdlp_cache_ttl_s,
                rss_cache_ttl_s=rss_cache_ttl_s,
                rss_timeout_s=rss_timeout_s,
                invidious_api_url=invidious_api_url,
            )
            if self.external is not None:
                self.external.configure_runtime(
                    base_url=base_url,
                    token_file=token_file,
                    token_resolver=token_resolver,
                    timeout_s=timeout_s,
                    search_limit=search_limit,
                    enabled=enabled,
                    skip_live=skip_live,
                    min_duration_s=min_duration_s,
                    max_duration_s=max_duration_s,
                )

    def _can_use_external(self) -> bool:
        ext = self.external
        if ext is None:
            return False
        if ext._token_resolver is not None:
            try:
                return bool(ext._token_resolver())
            except Exception:
                return False
        return bool(ext.token_file and os.path.isfile(ext.token_file))

    def _search_invidious(self, query: str, limit: int) -> list[MediaTrack]:
        base = self.invidious_api_url
        if not base:
            raise YtliteError("invidious_not_configured", "invidious_api_url not configured", http_status=503)
        qs = urllib.parse.urlencode({"q": query, "type": "video"})
        url = f"{base}/api/v1/search?{qs}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.standalone.timeout_s) as resp:
                data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
        except Exception as exc:
            raise YtliteError("invidious_failed", f"Invidious fallback search failed: {exc}", http_status=502) from exc
        if not isinstance(data, list):
            raise YtliteError("invidious_failed", "Invidious search returned non-list payload", http_status=502)
        return self.standalone._filter_entries(
            data[:limit],
            skip_live=self.standalone.skip_live,
            min_duration_s=self.standalone.min_duration_s,
            max_duration_s=self.standalone.max_duration_s,
            query=query,
        )

    def search(
        self,
        query: str,
        *,
        limit: int | None = None,
        skip_live: bool | None = None,
        min_duration_s: int | None = None,
        max_duration_s: int | None = None,
    ) -> list[MediaTrack]:
        with self._lock:
            mode = self.engine_mode
            ext = self.external
            st = self.standalone
            inv = self.invidious_api_url

        if mode == "external_ytlite":
            if ext is None:
                raise YtliteError("external_not_configured", "external ytlite client not configured", http_status=503)
            return ext.search(query, limit=limit)

        if mode == "standalone":
            return st.search(
                query,
                limit=limit,
                skip_live=skip_live,
                min_duration_s=min_duration_s,
                max_duration_s=max_duration_s,
            )

        # mode == "hybrid"
        try:
            return st.search(
                query,
                limit=limit,
                skip_live=skip_live,
                min_duration_s=min_duration_s,
                max_duration_s=max_duration_s,
            )
        except YtliteError as primary_err:
            if primary_err.code in ("invalid_query", "live_only"):
                raise
            if inv:
                try:
                    return self._search_invidious(query, limit or st.search_limit)
                except YtliteError:
                    pass
            if self._can_use_external() and ext is not None:
                return ext.search(query, limit=limit)
            raise

    def open_audio_stream(
        self,
        video_id: str,
        *,
        method: str = "GET",
        range_header: str | None = None,
    ) -> Any:
        with self._lock:
            mode = self.engine_mode
            ext = self.external
            st = self.standalone

        if mode == "external_ytlite":
            if ext is None:
                raise YtliteError("external_not_configured", "external ytlite client not configured", http_status=503)
            return ext.open_audio_stream(video_id, method=method, range_header=range_header)

        if mode == "standalone":
            return st.open_audio_stream(video_id, method=method, range_header=range_header)

        try:
            return st.open_audio_stream(video_id, method=method, range_header=range_header)
        except YtliteError as primary_err:
            if primary_err.code in ("invalid_video_id", "invalid_method"):
                raise
            if self._can_use_external() and ext is not None:
                return ext.open_audio_stream(video_id, method=method, range_header=range_header)
            raise

    def probe_stream_head(self, video_id: str) -> dict[str, Any]:
        with self._lock:
            mode = self.engine_mode
            ext = self.external
            st = self.standalone
        if mode == "external_ytlite":
            if ext is None:
                raise YtliteError("external_not_configured", "external ytlite client not configured", http_status=503)
            return ext.probe_stream_head(video_id)
        if mode == "standalone":
            return st.probe_stream_head(video_id)
        try:
            return st.probe_stream_head(video_id)
        except YtliteError:
            if self._can_use_external() and ext is not None:
                return ext.probe_stream_head(video_id)
            raise

    def fetch_channel_videos(self, channel_id: str, *, limit: int = 15) -> list[MediaTrack]:
        return self.standalone.fetch_channel_videos(channel_id, limit=limit)

    def resolve_channel(self, raw_input: str) -> ResolvedChannel:
        return self.standalone.resolve_channel(raw_input)

    def search_channels(self, query: str, *, limit: int = 6) -> list[ChannelSearchResult]:
        return self.standalone.search_channels(query, limit=limit)

    def probe_health(self, query: str = "理財達人秀", *, check_stream: bool = True) -> dict[str, Any]:
        with self._lock:
            mode = self.engine_mode
        res = self.standalone.probe_health(query, check_stream=check_stream)
        res["engine_mode"] = mode
        return res

    def telemetry_snapshot(self) -> dict[str, Any]:
        with self._lock:
            mode = self.engine_mode
        snap = self.standalone.telemetry_snapshot()
        snap["engine_mode"] = mode
        return snap
