"""Standalone/Hybrid MediaRouterClient facade (A33)."""
from __future__ import annotations

import json
import os
import threading
from typing import Any, Callable
import urllib.parse
import urllib.request

from baoserver.providers.media.range_proxy import (
    RangeAudioProxy,
    ResolvedStreamUrl,
    ResolvedUrlCache,
    StandaloneAudioStream,
)
from baoserver.providers.media.rss_channels import ChannelSearchResult, ResolvedChannel, RssChannelClient
from baoserver.providers.media.ytdlp_client import StandaloneMediaClient
from baoserver.providers.media.ytlite import MediaTrack, YtliteClient, YtliteError

ALLOWED_ENGINE_MODES = frozenset({"standalone", "hybrid", "external_ytlite"})


class MediaRouterClient:
    """Thread-safe media router multiplexing standalone, hybrid, and external_ytlite backends."""

    def __init__(
        self, *, engine_mode: str = "standalone", standalone: StandaloneMediaClient,
        external: YtliteClient | None = None, invidious_api_url: str = "", enabled: bool = True,
    ) -> None:
        if (norm_mode := (engine_mode or "standalone").strip().lower()) not in ALLOWED_ENGINE_MODES:
            raise YtliteError("invalid_config", f"invalid engine_mode: {engine_mode!r}")
        self._lock = threading.RLock()
        self.engine_mode = norm_mode
        self.standalone = standalone
        self.external = external
        self.invidious_api_url = (invidious_api_url or "").strip().rstrip("/")
        self.enabled = bool(enabled)

    @classmethod
    def from_config(
        cls, yt_cfg: Any, *, token_resolver: Callable[[], str] | None = None,
        standalone_client: StandaloneMediaClient | None = None, external_client: YtliteClient | None = None,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
    ) -> "MediaRouterClient":
        st = standalone_client or StandaloneMediaClient(
            enabled=yt_cfg.enabled, deno_bin=getattr(yt_cfg, "deno_bin", "/usr/local/bin/deno"),
            timeout_s=yt_cfg.timeout_s, search_limit=yt_cfg.search_limit, skip_live=yt_cfg.skip_live,
            min_duration_s=yt_cfg.min_duration_s, max_duration_s=yt_cfg.max_duration_s,
            ytdlp_cache_ttl_s=getattr(yt_cfg, "ytdlp_cache_ttl_s", 600),
            rss_cache_ttl_s=getattr(yt_cfg, "rss_cache_ttl_s", 300),
            rss_timeout_s=getattr(yt_cfg, "rss_timeout_s", 8.0),
            invidious_api_url=getattr(yt_cfg, "invidious_api_url", ""), log_fn=log_fn,
        )
        ext = external_client
        if ext is None and getattr(yt_cfg, "base_url", ""):
            ext = YtliteClient(
                base_url=yt_cfg.base_url, token_file=yt_cfg.token_file, timeout_s=yt_cfg.timeout_s,
                search_limit=yt_cfg.search_limit, enabled=yt_cfg.enabled, skip_live=yt_cfg.skip_live,
                min_duration_s=yt_cfg.min_duration_s, max_duration_s=yt_cfg.max_duration_s, token_resolver=token_resolver,
            )
        return cls(
            engine_mode=getattr(yt_cfg, "engine_mode", "standalone"), standalone=st, external=ext,
            invidious_api_url=getattr(yt_cfg, "invidious_api_url", ""), enabled=yt_cfg.enabled,
        )

    def is_enabled(self) -> bool:
        with self._lock:
            return self.enabled

    def configure_runtime(
        self, *, engine_mode: str | None = None, base_url: str | None = None, invidious_api_url: str | None = None,
        deno_bin: str | None = None, ytdlp_cache_ttl_s: int | None = None, rss_cache_ttl_s: int | None = None,
        rss_timeout_s: float | None = None, token_file: str | None = None, token_resolver: Callable[[], str] | None = None,
        timeout_s: float | None = None, search_limit: int | None = None, enabled: bool | None = None,
        skip_live: bool | None = None, min_duration_s: int | None = None, max_duration_s: int | None = None,
    ) -> None:
        with self._lock:
            if engine_mode is not None:
                if (norm_mode := engine_mode.strip().lower()) not in ALLOWED_ENGINE_MODES:
                    raise YtliteError("invalid_config", f"invalid engine_mode: {engine_mode!r}")
                self.engine_mode = norm_mode
            if enabled is not None:
                self.enabled = bool(enabled)
            if invidious_api_url is not None:
                self.invidious_api_url = invidious_api_url.strip().rstrip("/")
            self.standalone.configure_runtime(
                enabled=enabled, deno_bin=deno_bin, timeout_s=timeout_s, search_limit=search_limit,
                skip_live=skip_live, min_duration_s=min_duration_s, max_duration_s=max_duration_s,
                ytdlp_cache_ttl_s=ytdlp_cache_ttl_s, rss_cache_ttl_s=rss_cache_ttl_s,
                rss_timeout_s=rss_timeout_s, invidious_api_url=invidious_api_url,
            )
            if self.external is not None:
                self.external.configure_runtime(
                    base_url=base_url, token_file=token_file, token_resolver=token_resolver,
                    timeout_s=timeout_s, search_limit=search_limit, enabled=enabled,
                    skip_live=skip_live, min_duration_s=min_duration_s, max_duration_s=max_duration_s,
                )

    def _can_use_external(self) -> bool:
        if (ext := self.external) is None:
            return False
        if ext._token_resolver is not None:
            try:
                return bool(ext._token_resolver())
            except Exception:
                return False
        return bool(ext.token_file and os.path.isfile(ext.token_file))

    def _search_invidious(self, query: str, limit: int) -> list[MediaTrack]:
        if not (base := self.invidious_api_url):
            raise YtliteError("invidious_not_configured", "invidious_api_url not configured", http_status=503)
        url = f"{base}/api/v1/search?{urllib.parse.urlencode({'q': query, 'type': 'video'})}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.standalone.timeout_s) as resp:
                data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
        except Exception as exc:
            raise YtliteError("invidious_failed", f"Invidious fallback search failed: {exc}", http_status=502) from exc
        if not isinstance(data, list):
            raise YtliteError("invidious_failed", "Invidious search returned non-list payload", http_status=502)
        return self.standalone._filter_entries(
            data[:limit], skip_live=self.standalone.skip_live, min_duration_s=self.standalone.min_duration_s,
            max_duration_s=self.standalone.max_duration_s, query=query,
        )

    def search(
        self, query: str, *, limit: int | None = None, skip_live: bool | None = None,
        min_duration_s: int | None = None, max_duration_s: int | None = None,
    ) -> list[MediaTrack]:
        with self._lock:
            mode, ext, st, inv = self.engine_mode, self.external, self.standalone, self.invidious_api_url
        if mode == "external_ytlite":
            if ext is None:
                raise YtliteError("external_not_configured", "external ytlite client not configured", http_status=503)
            return ext.search(query, limit=limit)
        if mode == "standalone":
            return st.search(query, limit=limit, skip_live=skip_live, min_duration_s=min_duration_s, max_duration_s=max_duration_s)
        try:
            return st.search(query, limit=limit, skip_live=skip_live, min_duration_s=min_duration_s, max_duration_s=max_duration_s)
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

    def open_audio_stream(self, video_id: str, *, method: str = "GET", range_header: str | None = None) -> Any:
        with self._lock:
            mode, ext, st = self.engine_mode, self.external, self.standalone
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

    def prewarm_track_url(self, video_id: str, *, async_bg: bool = True) -> bool:
        with self._lock:
            mode, st = self.engine_mode, self.standalone
        return False if mode == "external_ytlite" else st.prewarm_track_url(video_id, async_bg=async_bg)

    def probe_stream_head(self, video_id: str) -> dict[str, Any]:
        with self._lock:
            mode, ext, st = self.engine_mode, self.external, self.standalone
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


__all__ = [
    "ALLOWED_ENGINE_MODES", "ChannelSearchResult", "MediaRouterClient", "MediaTrack",
    "RangeAudioProxy", "ResolvedChannel", "ResolvedStreamUrl", "ResolvedUrlCache",
    "RssChannelClient", "StandaloneAudioStream", "StandaloneMediaClient", "YtliteClient", "YtliteError",
]
