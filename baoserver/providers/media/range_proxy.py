"""Pure-Python RFC 9110 Range audio proxy, 8 MiB segment streamer, and per-videoId resolver cache (A3)."""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import inspect
import io
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from typing import Any, Callable, Iterator, Mapping
import urllib.parse
import wave

from baoserver.providers.media.file_range import (
    MEDIA_MIME as _MEDIA_MIME,
    MediaResponse,
    READ_CHUNK,
    RangeUnsatisfiableError,
    _header_get,
    json_resp as _json_resp,
    parse_byte_range as parse_range,
    serve_file_range,
)
from baoserver.providers.media.shared_store import SharedStoreError, validate_video_id
from baoserver.providers.media.ytlite import YtliteError
from baoserver.providers.speech import synthesize_tone_pcm

_LOGGER = logging.getLogger("baoserver.providers.media.range_proxy")
UPSTREAM_CHUNK = 8 * 1024 * 1024  # 8 MiB segment window
DEFAULT_YTDLP_CACHE_TTL_S = 600
EXPIRE_SAFETY_MARGIN_S = 300


def extract_url_expire_epoch(url: str) -> float | None:
    """Extract UNIX epoch `expire=` query parameter from signed CDN URL if present."""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        vals = qs.get("expire")
        if vals:
            return float(vals[0])
    except (TypeError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class ResolvedStreamUrl:
    """Resolved direct itag 140 CDN URL + immutable size/header metadata."""

    video_id: str
    url: str
    content_length: int
    content_type: str = "audio/mp4"
    http_headers: dict[str, str] = field(default_factory=dict)
    expires_at_epoch: float | None = None


@dataclass
class _CacheRecord:
    info: ResolvedStreamUrl
    cached_until_wall: float


@dataclass
class UpstreamSegmentResponse:
    """Lightweight handle for one upstream CDN HTTP GET/HEAD segment."""

    status: int
    headers: dict[str, str]
    read_fn: Callable[[int], bytes]
    close_fn: Callable[[], None]

    def read(self, n: int = READ_CHUNK) -> bytes:
        return self.read_fn(n)

    def close(self) -> None:
        self.close_fn()


def _close_quietly(*objs: Any) -> None:
    for obj in objs:
        if obj is not None:
            try:
                obj.close()
            except Exception:
                pass


class _EmptyRespShim:
    """Compat shim for callers inspecting stream._resp on non-200/206 status."""

    def __init__(self, body: bytes = b"") -> None:
        self._buf = io.BytesIO(body)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def close(self) -> None:
        self._buf.close()


class StandaloneAudioStream:
    """Buffered 8 MiB segmented audio stream exposing the UpstreamAudioStream contract."""

    def __init__(
        self, *, status: int, content_type: str, content_length: int | None,
        content_range: str | None, accept_ranges: str | None = "bytes", method: str = "GET",
        chunk_iter_fn: Callable[[int], Iterator[bytes]] | None = None,
        on_close: Callable[[], None] | None = None, error_body: bytes = b"",
    ) -> None:
        self.status, self.content_type = int(status), content_type
        self.content_length, self.content_range, self.accept_ranges = content_length, content_range, accept_ranges
        self._method = (method or "GET").upper()
        self._chunk_iter_fn, self._on_close = chunk_iter_fn, on_close
        self._resp, self._closed = _EmptyRespShim(error_body), False

    def response_headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self.accept_ranges:
            hdrs["Accept-Ranges"] = self.accept_ranges
        if self.content_range:
            hdrs["Content-Range"] = self.content_range
        return hdrs

    def iter_chunks(self, chunk_size: int = READ_CHUNK) -> Iterator[bytes]:
        if self._method == "HEAD" or self._chunk_iter_fn is None or self._closed:
            return
        try:
            yield from self._chunk_iter_fn(chunk_size)
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _close_quietly(self._resp)
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass


def default_open_upstream_segment(
    url: str, byte_start: int | None, byte_end: int | None,
    http_headers: Mapping[str, str], method: str, timeout_s: float,
) -> UpstreamSegmentResponse:
    """Open one HTTPS/HTTP CDN segment via http.client cleanly without buffering whole audio."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise YtliteError("invalid_upstream_url", "resolved media URL invalid", http_status=502)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = f"{parsed.path or '/'}?{parsed.query}" if parsed.query else (parsed.path or "/")
    conn: http.client.HTTPConnection = (
        http.client.HTTPSConnection(host, port, timeout=timeout_s, context=ssl.create_default_context())
        if parsed.scheme == "https" else http.client.HTTPConnection(host, port, timeout=timeout_s)
    )
    hdrs = {str(k): str(v) for k, v in (http_headers or {}).items()}
    hdrs.setdefault("User-Agent", "Mozilla/5.0")
    if method.upper() != "HEAD" and byte_start is not None and byte_end is not None:
        hdrs["Range"] = f"bytes={byte_start}-{byte_end}"
    try:
        conn.request(method.upper(), path, headers=hdrs)
        resp = conn.getresponse()
    except (TimeoutError, socket.timeout) as exc:
        _close_quietly(conn)
        raise YtliteError("timeout", f"upstream CDN timed out after {timeout_s}s: {exc}", http_status=504) from exc
    except (http.client.HTTPException, OSError) as exc:
        _close_quietly(conn)
        raise YtliteError("network_error", f"upstream CDN request failed: {type(exc).__name__}", http_status=502) from exc

    resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
    if method.upper() == "HEAD":
        try:
            resp.read(0)
        except Exception:
            pass
        _close_quietly(conn)
        return UpstreamSegmentResponse(int(resp.status), resp_hdrs, lambda _n=READ_CHUNK: b"", lambda: None)

    return UpstreamSegmentResponse(
        status=int(resp.status), headers=resp_hdrs, read_fn=resp.read, close_fn=lambda: _close_quietly(resp, conn),
    )


def _sanitize_stream_detail(raw: Any) -> str:
    txt = re.sub(r"https?://\S+", "<URL>", str(raw or ""))
    return re.sub(r"[\x00-\x1f\x7f]+", " ", txt).strip()[:240]


def _parse_content_range_start(hdr: str | None) -> int | None:
    if not hdr or not (s := hdr.strip()).lower().startswith("bytes "):
        return None
    span = s[6:].split("/", 1)[0].strip()
    if "-" not in span:
        return None
    try:
        return int(span.partition("-")[0].strip())
    except ValueError:
        return None


class ResolvedUrlCache:
    """Thread-safe per-videoId URL cache with expire safety clamp and singleflight coalescing."""

    def __init__(self, *, ttl_s: int = DEFAULT_YTDLP_CACHE_TTL_S, wall_clock: Callable[[], float] | None = None) -> None:
        self.ttl_s, self._clock = max(1, int(ttl_s)), wall_clock or time.time
        self._lock, self._entries, self._vid_locks = threading.RLock(), {}, {}
        self.hits = self.misses = self.coalesced_waiters = self.last_resolve_latency_ms = 0
        self.last_cache_hit = False

    def configure(self, *, ttl_s: int) -> None:
        with self._lock: self.ttl_s = max(1, int(ttl_s))

    def _get_vid_lock(self, video_id: str) -> tuple[threading.Lock, bool]:
        with self._lock:
            lk = self._vid_locks.setdefault(video_id, threading.Lock())
            busy = lk.locked()
            if busy: self.coalesced_waiters += 1
            return lk, busy

    def _compute_effective_ttl(self, info: ResolvedStreamUrl, now: float) -> float:
        ttl = float(self.ttl_s)
        exp = info.expires_at_epoch if info.expires_at_epoch is not None else extract_url_expire_epoch(info.url)
        if exp is not None:
            rem = exp - now - EXPIRE_SAFETY_MARGIN_S
            return min(ttl, rem) if rem > 1.0 else max(1.0, min(ttl, max(1.0, exp - now - 5.0)))
        return ttl

    def get_or_resolve(self, video_id: str, resolve_fn: Callable[[str], ResolvedStreamUrl]) -> tuple[ResolvedStreamUrl, bool, float]:
        """Return (ResolvedStreamUrl, cache_hit, effective_ttl_s), coalescing concurrent resolves."""
        now = self._clock()
        with self._lock:
            if (rec := self._entries.get(video_id)) is not None and now < rec.cached_until_wall:
                self.hits += 1; self.last_cache_hit = True
                return rec.info, True, max(0.0, rec.cached_until_wall - now)
        vid_lock, _ = self._get_vid_lock(video_id)
        with vid_lock:
            now = self._clock()
            with self._lock:
                if (rec := self._entries.get(video_id)) is not None and now < rec.cached_until_wall:
                    self.hits += 1; self.last_cache_hit = True
                    return rec.info, True, max(0.0, rec.cached_until_wall - now)
            t0 = time.monotonic()
            info = resolve_fn(video_id)
            lat_ms, resolved_at = max(0, int((time.monotonic() - t0) * 1000)), self._clock()
            eff_ttl = self._compute_effective_ttl(info, resolved_at)
            with self._lock:
                self.misses += 1; self.last_cache_hit = False; self.last_resolve_latency_ms = lat_ms
                self._entries[video_id] = _CacheRecord(info=info, cached_until_wall=resolved_at + eff_ttl)
            return info, False, eff_ttl

    def invalidate_if_matches(self, video_id: str, url: str) -> None:
        with self._lock:
            if (rec := self._entries.get(video_id)) is not None and rec.info.url == url:
                self._entries.pop(video_id, None)

    def clear(self) -> None:
        with self._lock: self._entries.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            return {
                "cache_entries": sum(1 for r in self._entries.values() if now < r.cached_until_wall),
                "cache_hits": self.hits, "cache_misses": self.misses,
                "coalesced_waiters": self.coalesced_waiters,
                "last_resolve_latency_ms": self.last_resolve_latency_ms, "last_cache_hit": self.last_cache_hit,
            }


class RangeAudioProxy:
    """RFC 9110 Range proxy opening segments in 8 MiB windows with pre-header open & retry."""

    def __init__(
        self,
        resolve_fn: Callable[[str], ResolvedStreamUrl],
        *,
        open_segment_fn: Callable[
            [str, int | None, int | None, Mapping[str, str], str, float], UpstreamSegmentResponse
        ]
        | None = None,
        cache: ResolvedUrlCache | None = None,
        timeout_s: float = 10.0,
        log_fn: Callable[[dict[str, Any]], None] | None = None,
        on_stream_error: Callable[[dict[str, Any]], Any] | None = None,
        on_stream_eof: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._resolve_fn = resolve_fn
        self._open_segment_fn = open_segment_fn or default_open_upstream_segment
        self.cache = cache or ResolvedUrlCache()
        self.timeout_s = max(1.0, float(timeout_s))
        self._log_fn = log_fn
        self._on_stream_error = on_stream_error
        self._on_stream_eof = on_stream_eof
        self._metrics_lock = threading.Lock()
        self.stream_retries = 0
        self.short_read_aborts = 0

    def _notify_cb(self, fn: Callable[[dict[str, Any]], Any] | None, payload: dict[str, Any]) -> None:
        if fn is not None:
            try: fn(payload)
            except Exception: pass

    def _emit(self, payload: dict[str, Any]) -> None:
        self._notify_cb(self._log_fn, payload)

    def _inc_retry(self) -> None:
        with self._metrics_lock: self.stream_retries += 1

    def _inc_short_read(self) -> None:
        with self._metrics_lock: self.short_read_aborts += 1

    def stats(self) -> dict[str, Any]:
        base = self.cache.stats()
        with self._metrics_lock:
            base["stream_retries"], base["short_read_aborts"] = self.stream_retries, self.short_read_aborts
        return base

    def _open_segment_with_retry(
        self, video_id: str, info: ResolvedStreamUrl, seg_start: int | None, seg_end: int | None, method: str,
    ) -> tuple[ResolvedStreamUrl, UpstreamSegmentResponse]:
        seg = self._open_segment_fn(info.url, seg_start, seg_end, info.http_headers, method, self.timeout_s)
        if seg.status not in (200, 206):
            orig_status = int(seg.status)
            seg.close()
            self._inc_retry()
            self.cache.invalidate_if_matches(video_id, info.url)
            fresh_info, _, _ = self.cache.get_or_resolve(video_id, self._resolve_fn)
            if fresh_info.content_length != info.content_length:
                self.cache.invalidate_if_matches(video_id, fresh_info.url)
                self._emit({"kind": "ytlite.standalone.range_retry", "video_id": video_id, "http_status": orig_status, "retry_ok": False})
                raise YtliteError("upstream_size_mismatch", f"re-resolved audio size changed ({info.content_length} -> {fresh_info.content_length})", http_status=502, upstream_status=orig_status)
            retry_seg = self._open_segment_fn(fresh_info.url, seg_start, seg_end, fresh_info.http_headers, method, self.timeout_s)
            retry_status = int(retry_seg.status)
            ok = retry_status in (200, 206)
            self._emit({"kind": "ytlite.standalone.range_retry", "video_id": video_id, "http_status": orig_status, "retry_status": retry_status, "retry_ok": ok})
            if not ok:
                retry_seg.close()
                self.cache.invalidate_if_matches(video_id, fresh_info.url)
                err_code = "upstream_forbidden" if (orig_status in (403, 410) or retry_status in (403, 410)) else "upstream_http_error"
                raise YtliteError(err_code, f"upstream CDN rejected retry with HTTP {retry_status}", http_status=502, upstream_status=retry_status)
            info, seg = fresh_info, retry_seg
        return info, seg

    def open_audio_stream(
        self, video_id: str, *, method: str = "GET", range_header: str | None = None,
        devid: str = "", epoch_id: int | None = None, stream_token: str = "",
    ) -> StandaloneAudioStream:
        norm_method = (method or "GET").strip().upper()
        if norm_method not in ("GET", "HEAD"):
            raise YtliteError("invalid_method", f"unsupported method: {method!r}", http_status=405)

        def _err(exc: YtliteError) -> None:
            up_st = getattr(exc, "upstream_status", None)
            detail = _sanitize_stream_detail(exc.message)
            err_code = str(exc.code or "STREAM_ERROR")
            st_code = int(exc.http_status or 502)
            self._emit({
                "kind": "media.stream.error", "video_id": video_id, "devid": devid, "epoch_id": epoch_id,
                "status": st_code, "upstream_status": up_st, "error_code": err_code, "detail": detail,
            })
            setattr(exc, "_stream_error_emitted", True)
            self._notify_cb(self._on_stream_error, {
                "video_id": video_id, "devid": devid, "epoch_id": epoch_id, "token": stream_token,
                "status": st_code, "upstream_status": up_st, "error_code": err_code, "detail": detail,
            })

        try:
            info, cache_hit, eff_ttl = self.cache.get_or_resolve(video_id, self._resolve_fn)
            total_size = int(info.content_length)
            if total_size <= 0:
                raise YtliteError("bad_payload", f"resolved audio missing content_length for {video_id}", http_status=502)
        except YtliteError as exc:
            _err(exc); raise

        try:
            byte_range = parse_range(range_header, total_size)
        except RangeUnsatisfiableError:
            return StandaloneAudioStream(status=416, content_type="application/json; charset=utf-8", content_length=0, content_range=f"bytes */{total_size}", accept_ranges="bytes", method=norm_method)

        if byte_range is None:
            req_start, req_end, out_status, out_content_range = 0, total_size - 1, 200, None
        else:
            req_start, req_end = byte_range
            out_status, out_content_range = 206, f"bytes {req_start}-{req_end}/{total_size}"
        out_len = req_end - req_start + 1

        if norm_method == "HEAD":
            try:
                info, head_seg = self._open_segment_with_retry(video_id, info, req_start, min(req_end, req_start + READ_CHUNK - 1), "HEAD")
                head_status = head_seg.status; head_seg.close()
                if head_status not in (200, 206):
                    raise YtliteError("upstream_http_error", f"upstream HEAD returned HTTP {head_status}", http_status=head_status if head_status in (410, 502, 504) else 502)
            except YtliteError as exc:
                _err(exc); raise
            return StandaloneAudioStream(status=out_status, content_type=info.content_type or "audio/mp4", content_length=out_len, content_range=out_content_range, accept_ranges="bytes", method="HEAD")

        def _check_seg_ok(seg: UpstreamSegmentResponse, start_offset: int) -> None:
            if seg.status not in (200, 206):
                raise YtliteError("upstream_http_error", f"upstream GET returned HTTP {seg.status}", http_status=seg.status if seg.status in (410, 502, 504) else 502)
            if start_offset > 0 and seg.status == 200:
                raise YtliteError("bad_upstream_range", f"upstream GET returned HTTP 200 for non-zero offset {start_offset}", http_status=502)
            if seg.status == 206 and (cr_start := _parse_content_range_start(seg.headers.get("content-range"))) is not None and cr_start != start_offset:
                raise YtliteError("bad_upstream_range", f"upstream Content-Range start {cr_start} != requested {start_offset}", http_status=502)

        first_end = min(req_end, req_start + UPSTREAM_CHUNK - 1)
        try:
            info, first_seg = self._open_segment_with_retry(video_id, info, req_start, first_end, "GET")
            try: _check_seg_ok(first_seg, req_start)
            except Exception: first_seg.close(); raise
        except YtliteError as exc:
            _err(exc); raise

        self._emit({
            "kind": "ytlite.standalone.extract", "video_id": video_id, "cold_resolve": not cache_hit,
            "coalesced_waiters": self.cache.stats()["coalesced_waiters"],
            "latency_ms": self.cache.last_resolve_latency_ms, "cache_ttl_s": int(eff_ttl), "ok": True,
        })
        active_seg_box: list[UpstreamSegmentResponse | None] = [first_seg]

        def _close_active() -> None:
            if (seg_cur := active_seg_box[0]) is not None:
                active_seg_box[0] = None
                try: seg_cur.close()
                except Exception: pass

        def _iter_segments(chunk_size: int) -> Iterator[bytes]:
            nonlocal info
            seg_start, seg_end, seg_cur = req_start, first_end, active_seg_box[0]
            try:
                short_read_retries = 0
                while seg_start <= req_end:
                    if seg_cur is None:
                        seg_end = min(req_end, seg_start + UPSTREAM_CHUNK - 1)
                        info, seg_cur = self._open_segment_with_retry(video_id, info, seg_start, seg_end, "GET")
                        active_seg_box[0] = seg_cur
                        _check_seg_ok(seg_cur, seg_start)
                    expected = seg_end - seg_start + 1
                    delivered, step, short_read_hit = 0, max(4096, min(chunk_size or READ_CHUNK, READ_CHUNK * 4)), False
                    while delivered < expected:
                        if not (data := seg_cur.read(min(step, expected - delivered))):
                            short_read_hit = True; break
                        if len(data) > expected - delivered: data = data[: expected - delivered]
                        delivered += len(data); yield data
                    _close_active(); seg_cur = None
                    if short_read_hit:
                        if short_read_retries < 2:
                            short_read_retries += 1; self._inc_retry(); seg_start += delivered
                            self._emit({"kind": "ytlite.standalone.short_read_retry", "video_id": video_id, "offset": seg_start, "attempt": short_read_retries})
                            continue
                        self._inc_short_read()
                        raise YtliteError("upstream_short_read", f"upstream closed early after {delivered}/{expected} bytes", http_status=502)
                    short_read_retries = 0; seg_start = seg_end + 1
                if req_end >= total_size - 1:
                    self._notify_cb(self._on_stream_eof, {"video_id": video_id, "devid": devid, "epoch_id": epoch_id, "token": stream_token, "bytes_delivered": out_len, "total_size": total_size})
            except YtliteError as exc:
                _err(exc); raise
            finally:
                _close_active()

        return StandaloneAudioStream(status=out_status, content_type=info.content_type or "audio/mp4", content_length=out_len, content_range=out_content_range, accept_ranges="bytes", method="GET", chunk_iter_fn=_iter_segments, on_close=_close_active)


# Local LAN media serving uses file_range.MEDIA_MIME via serve_static_media_file().
_ALARM_CHIME_WAV_CACHE: bytes | None = None


def build_alarm_chime_wav_bytes() -> bytes:
    """Build seekable RIFF/WAV fallback chime (16kHz mono s16le)."""
    global _ALARM_CHIME_WAV_CACHE
    if _ALARM_CHIME_WAV_CACHE is not None:
        return _ALARM_CHIME_WAV_CACHE
    pcm, _meta = synthesize_tone_pcm(16000)
    full_pcm = (pcm + (b"\x00" * (16000 // 5) * 2)) * 3
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(full_pcm)
    _ALARM_CHIME_WAV_CACHE = buf.getvalue()
    return _ALARM_CHIME_WAV_CACHE


def serve_fallback_alarm_chime_wav(req: Any) -> MediaResponse:
    """Serve RIFF/WAV fallback alarm chime supporting HEAD, GET, and byte-Range 206."""
    wav_bytes = build_alarm_chime_wav_bytes()
    total = len(wav_bytes)
    rng = _header_get(getattr(req, "headers", None), "Range")
    req.note["range"], req.note["alarm_fallback_chime"] = rng or None, True
    try:
        parsed_rng = parse_range(rng or None, total)
    except RangeUnsatisfiableError:
        return MediaResponse(416, b"", "audio/wav", {"Accept-Ranges": "bytes", "Content-Range": f"bytes */{total}"}, content_length=0)
    if parsed_rng is not None:
        start, end = parsed_rng
        body = b"" if req.method == "HEAD" else wav_bytes[start : end + 1]
        return MediaResponse(206, body, "audio/wav", {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}"}, content_length=end - start + 1)
    return MediaResponse(200, b"" if req.method == "HEAD" else wav_bytes, "audio/wav", {"Accept-Ranges": "bytes"}, content_length=total)


def schedule_next_track_prewarm(
    next_video_id: str, *, ytlite_client: Any = None, prewarm_fn: Callable[[str], Any] | None = None,
) -> bool:
    """Trigger non-blocking next-track URL pre-warming when current track starts streaming."""
    vid = (next_video_id or "").strip()
    if not vid:
        return False
    fn = prewarm_fn or getattr(ytlite_client, "prewarm_track_url", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(vid))
    except Exception:
        return False


def _emit_tier_event(shared_store: Any, event: dict[str, Any]) -> None:
    fn = getattr(shared_store, "_log_fn", None)
    if fn is not None:
        try:
            fn(event)
            return
        except Exception:
            pass
    _LOGGER.info("%s", json.dumps(event, ensure_ascii=False))


def _try_tier1_shared_media(
    req: Any, video_id: str, *, shared_store: Any, ytlite_client: Any,
    coordinator: Any, next_video_id: str, prewarm_next_fn: Callable[[str], Any] | None,
) -> tuple[MediaResponse | None, str]:
    """Attempt Tier-1 local NFS read via SharedMediaStore + file_range.serve_file_range."""
    if shared_store is None or not shared_store.is_configured():
        return None, ""
    try:
        validate_video_id(video_id)
    except SharedStoreError:
        return None, "invalid_id"
    try:
        if not shared_store.is_mounted():
            return None, "unmounted"
        ready = shared_store.get_ready_paths(video_id)
    except Exception:
        return None, "io_error"
    if not ready:
        return None, "miss"

    shared_store.touch_lru(video_id)
    meta = ready["meta"]
    resp = serve_file_range(req, ready["audio_path"], str(meta.get("content_type") or "audio/mp4"))
    note = getattr(req, "note", None)
    if isinstance(note, dict):
        note["tier"] = "tier1_nfs"
    ok = resp.status in (200, 206)
    if coordinator is not None:
        coordinator.record_stream(ok, resp.status, video_id, None if ok else "RANGE_NOT_SATISFIABLE")
    _emit_tier_event(shared_store, {
        "kind": "media.stream.tier1_hit", "video_id": video_id, "status": resp.status,
        "range": _header_get(getattr(req, "headers", None), "Range") or None, "bytes_total": meta.get("audio_bytes"),
    })
    if ok and str(getattr(req, "method", "GET") or "GET").upper() != "HEAD":
        schedule_next_track_prewarm(next_video_id, ytlite_client=ytlite_client, prewarm_fn=prewarm_next_fn)
    return resp, "hit"


def stream_ytlite_video(
    req: Any, video_id: str, *, ytlite_client: Any, coordinator: Any = None,
    allow_chime_fallback: bool = False, next_video_id: str = "",
    prewarm_next_fn: Callable[[str], Any] | None = None,
    shared_store: Any = None, ingest_worker: Any = None, cache_on_play: bool = False,
    devid: str = "", epoch_id: int | None = None, stream_token: str = "",
    playback_actor: Any = None,
    on_stream_error: Callable[[dict[str, Any]], Any] | None = None,
    on_stream_eof: Callable[[dict[str, Any]], Any] | None = None,
    log_fn: Callable[[dict[str, Any]], None] | None = None,
) -> MediaResponse:
    """Stream YouTube M4A audio: Tier-1 NFS cache first, then Tier-2 ytlite live fallback."""
    def _report_err(err_code: str, status: int, detail: str = "", *, upstream_status: int | None = None, already_logged: bool = False) -> None:
        clean_detail = _sanitize_stream_detail(detail)
        if not already_logged:
            ev = {
                "kind": "media.stream.error", "video_id": video_id, "devid": devid, "epoch_id": epoch_id,
                "status": int(status), "upstream_status": upstream_status, "error_code": err_code, "detail": clean_detail,
            }
            if callable(log_fn):
                try: log_fn(ev)
                except Exception: pass
            else:
                _emit_tier_event(shared_store, ev)
        if playback_actor is not None and devid and not allow_chime_fallback:
            try: playback_actor.report_stream_error(devid, epoch_id=epoch_id, error_code=err_code)
            except Exception: pass
        if on_stream_error is not None:
            try: on_stream_error({"video_id": video_id, "devid": devid, "epoch_id": epoch_id, "token": stream_token, "status": status, "upstream_status": upstream_status, "error_code": err_code, "detail": clean_detail})
            except Exception: pass

    tier1_resp, tier1_reason = _try_tier1_shared_media(
        req, video_id, shared_store=shared_store, ytlite_client=ytlite_client,
        coordinator=coordinator, next_video_id=next_video_id, prewarm_next_fn=prewarm_next_fn,
    )
    if tier1_resp is not None:
        if on_stream_eof is not None and tier1_resp.status in (200, 206) and str(getattr(req, "method", "GET")).upper() != "HEAD" and tier1_resp.stream is not None:
            orig_stream = tier1_resp.stream
            def _tier1_eof_stream() -> Iterator[bytes]:
                n_bytes = 0
                for chunk in orig_stream:
                    n_bytes += len(chunk)
                    yield chunk
                try: on_stream_eof({"video_id": video_id, "devid": devid, "epoch_id": epoch_id, "token": stream_token, "bytes_delivered": n_bytes})
                except Exception: pass
            tier1_resp.stream = _tier1_eof_stream()
        return tier1_resp

    if cache_on_play and tier1_reason == "miss" and ingest_worker is not None and str(getattr(req, "method", "GET")).upper() != "HEAD":
        try:
            ingest_worker.enqueue(video_id, trigger="play")
        except Exception:
            pass

    def _emit_tier2_log(status: int) -> None:
        if shared_store is not None and shared_store.is_configured() and tier1_reason in ("miss", "unmounted", "io_error"):
            note = getattr(req, "note", None)
            if isinstance(note, dict):
                note["tier"] = "tier2_live"
            _emit_tier_event(shared_store, {"kind": "media.stream.tier2_fallback", "video_id": video_id, "reason": tier1_reason, "status": status})

    if ytlite_client is None or (not allow_chime_fallback and coordinator is not None and not coordinator.is_enabled()) or not ytlite_client.is_enabled():
        if coordinator is not None:
            coordinator.record_stream(False, 503, video_id, "YTLITE_DISABLED")
        _emit_tier2_log(503)
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else _json_resp({"code": "503", "error": "YTLITE_DISABLED", "desc": "ytlite media proxy disabled"}, 503)

    rng = _header_get(getattr(req, "headers", None), "Range")
    req.note["range"] = rng or None
    open_kw: dict[str, Any] = {"method": req.method, "range_header": rng or None}
    try:
        sig_params = inspect.signature(ytlite_client.open_audio_stream).parameters
        if "devid" in sig_params:
            open_kw["devid"] = devid
        if "epoch_id" in sig_params:
            open_kw["epoch_id"] = epoch_id
        if "stream_token" in sig_params:
            open_kw["stream_token"] = stream_token
    except (TypeError, ValueError):
        pass
    try:
        stream = ytlite_client.open_audio_stream(video_id, **open_kw)
    except YtliteError as exc:
        status = exc.http_status or 502
        if coordinator is not None:
            coordinator.record_stream(False, status, video_id, exc.code)
        _report_err(exc.code, status, exc.message, upstream_status=getattr(exc, "upstream_status", None), already_logged=bool(getattr(exc, "_stream_error_emitted", False)))
        _emit_tier2_log(status)
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else _json_resp({"code": str(status), "error": exc.code, "desc": exc.message}, status)

    hdrs = dict(stream.response_headers())
    hdrs.setdefault("Accept-Ranges", "bytes")
    if stream.status not in (200, 206):
        if coordinator is not None:
            coordinator.record_stream(False, stream.status, video_id, f"http_{stream.status}")
        if stream.status in (410, 502, 504):
            _report_err(f"http_{stream.status}", stream.status, f"upstream stream status HTTP {stream.status}", upstream_status=int(stream.status))
        try:
            err_body = b"" if req.method == "HEAD" else stream._resp.read(65536)
        finally:
            stream.close()
        _emit_tier2_log(stream.status)
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else MediaResponse(stream.status, err_body, stream.content_type, hdrs, content_length=stream.content_length if req.method == "HEAD" else None)

    if coordinator is not None:
        coordinator.record_stream(True, stream.status, video_id, None)
    _emit_tier2_log(stream.status)
    if req.method == "HEAD":
        stream.close()
        return MediaResponse(stream.status, b"", stream.content_type, hdrs, content_length=stream.content_length)
    schedule_next_track_prewarm(next_video_id, ytlite_client=ytlite_client, prewarm_fn=prewarm_next_fn)

    def _guarded_chunks() -> Iterator[bytes]:
        bytes_delivered = 0
        try:
            for chunk in stream.iter_chunks():
                bytes_delivered += len(chunk)
                yield chunk
            if on_stream_eof is not None:
                try:
                    on_stream_eof({"video_id": video_id, "devid": devid, "epoch_id": epoch_id, "token": stream_token, "bytes_delivered": bytes_delivered})
                except Exception:
                    pass
        except YtliteError as exc:
            _report_err(exc.code, exc.http_status or 502, exc.message, upstream_status=getattr(exc, "upstream_status", None), already_logged=bool(getattr(exc, "_stream_error_emitted", False)))
            raise

    return MediaResponse(stream.status, b"", stream.content_type, hdrs, stream=_guarded_chunks(), content_length=stream.content_length, on_close=stream.close)


def serve_static_media_file(req: Any, media_dir: str) -> MediaResponse:
    """Serve local LAN media asset file with O(64 KiB) chunked byte-Range streaming."""
    return serve_file_range(req, os.path.join(media_dir, os.path.basename(req.path)))
