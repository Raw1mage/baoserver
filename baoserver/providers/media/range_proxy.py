"""Pure-Python RFC 9110 Range audio proxy, 8 MiB segment streamer, and per-videoId resolver cache (A3)."""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import io
import json
import os
import re
import socket
import ssl
import threading
import time
from typing import Any, Callable, Iterator, Mapping
import urllib.parse
import wave

from baoserver.providers.media.ytlite import YtliteError
from baoserver.providers.speech import synthesize_tone_pcm


class MediaResponse:
    """Duck-typed HTTP response compatible with edge.http1 Handler without edge import."""

    def __init__(
        self, status: int = 200, body: Any = b"", ctype: str = "application/json; charset=utf-8",
        headers: dict[str, str] | None = None, stream: Iterator[bytes] | None = None,
        content_length: int | None = None, on_close: Callable[[], Any] | None = None,
    ) -> None:
        if stream is None:
            body = json.dumps(body, ensure_ascii=False).encode("utf-8") if isinstance(body, (dict, list)) else (body.encode("utf-8") if isinstance(body, str) else body)
        self.status, self.body, self.ctype, self.headers = status, body, ctype, headers or {}
        self.stream, self.content_length, self.on_close = stream, content_length, on_close


def _json_resp(obj: Any, status: int = 200) -> MediaResponse:
    return MediaResponse(status, obj)

UPSTREAM_CHUNK = 8 * 1024 * 1024  # 8 MiB segment window
READ_CHUNK = 64 * 1024  # 64 KiB read/stream slice
DEFAULT_YTDLP_CACHE_TTL_S = 600
EXPIRE_SAFETY_MARGIN_S = 300
_RANGE_RX = re.compile(r"^bytes=(\d*)-(\d*)$")


class RangeUnsatisfiableError(YtliteError):
    """Raised when an HTTP Range header falls outside [0, total_size - 1]."""

    def __init__(self, total_size: int) -> None:
        self.total_size = max(0, int(total_size))
        super().__init__(
            "range_unsatisfiable",
            f"requested range not satisfiable for length {self.total_size}",
            http_status=416,
        )


def parse_range(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    """Parse single RFC 9110 byte-range header into inclusive (start, end) tuple or None."""
    raw = (range_header or "").strip()
    if not raw:
        return None
    if total_size <= 0:
        raise RangeUnsatisfiableError(total_size)
    m = _RANGE_RX.fullmatch(raw)
    if not m:
        raise RangeUnsatisfiableError(total_size)
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        raise RangeUnsatisfiableError(total_size)
    if not start_s:
        # Suffix-byte-range: bytes=-N
        suffix_len = int(end_s)
        if suffix_len <= 0:
            raise RangeUnsatisfiableError(total_size)
        start = max(0, total_size - suffix_len)
        end = total_size - 1
        return start, end
    start = int(start_s)
    if start >= total_size:
        raise RangeUnsatisfiableError(total_size)
    if not end_s:
        return start, total_size - 1
    end = int(end_s)
    if end < start:
        raise RangeUnsatisfiableError(total_size)
    return start, min(end, total_size - 1)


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
        self,
        *,
        status: int,
        content_type: str,
        content_length: int | None,
        content_range: str | None,
        accept_ranges: str | None = "bytes",
        method: str = "GET",
        chunk_iter_fn: Callable[[int], Iterator[bytes]] | None = None,
        on_close: Callable[[], None] | None = None,
        error_body: bytes = b"",
    ) -> None:
        self.status = int(status)
        self.content_type = content_type
        self.content_length = content_length
        self.content_range = content_range
        self.accept_ranges = accept_ranges
        self._method = (method or "GET").upper()
        self._chunk_iter_fn = chunk_iter_fn
        self._on_close = on_close
        self._resp = _EmptyRespShim(error_body)
        self._closed = False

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
        try:
            self._resp.close()
        except Exception:
            pass
        if self._on_close is not None:
            try:
                self._on_close()
            except Exception:
                pass


def default_open_upstream_segment(
    url: str,
    byte_start: int | None,
    byte_end: int | None,
    http_headers: Mapping[str, str],
    method: str,
    timeout_s: float,
) -> UpstreamSegmentResponse:
    """Open one HTTPS/HTTP CDN segment via http.client cleanly without buffering whole audio."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise YtliteError("invalid_upstream_url", "resolved media URL invalid", http_status=502)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    if parsed.scheme == "https":
        ctx = ssl.create_default_context()
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            host,
            port,
            timeout=timeout_s,
            context=ctx,
        )
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout_s)

    hdrs = {str(k): str(v) for k, v in (http_headers or {}).items()}
    hdrs.setdefault("User-Agent", "Mozilla/5.0")
    if method.upper() != "HEAD" and byte_start is not None and byte_end is not None:
        hdrs["Range"] = f"bytes={byte_start}-{byte_end}"

    try:
        conn.request(method.upper(), path, headers=hdrs)
        resp = conn.getresponse()
    except (TimeoutError, socket.timeout) as exc:
        try:
            conn.close()
        except Exception:
            pass
        raise YtliteError("timeout", f"upstream CDN timed out after {timeout_s}s: {exc}", http_status=504) from exc
    except (http.client.HTTPException, OSError) as exc:
        try:
            conn.close()
        except Exception:
            pass
        raise YtliteError("network_error", f"upstream CDN request failed: {type(exc).__name__}", http_status=502) from exc

    resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
    if method.upper() == "HEAD":
        try:
            resp.read(0)
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        return UpstreamSegmentResponse(
            status=int(resp.status),
            headers=resp_hdrs,
            read_fn=lambda _n=READ_CHUNK: b"",
            close_fn=lambda: None,
        )

    def _close() -> None:
        try:
            resp.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass

    return UpstreamSegmentResponse(
        status=int(resp.status),
        headers=resp_hdrs,
        read_fn=resp.read,
        close_fn=_close,
    )


def _parse_content_range_start(hdr: str | None) -> int | None:
    if not hdr:
        return None
    s = hdr.strip()
    if not s.lower().startswith("bytes "):
        return None
    span = s[6:].split("/", 1)[0].strip()
    if "-" not in span:
        return None
    start_s, _, _ = span.partition("-")
    try:
        return int(start_s.strip())
    except ValueError:
        return None


class ResolvedUrlCache:
    """Thread-safe per-videoId URL cache with expire safety clamp and singleflight coalescing."""

    def __init__(
        self,
        *,
        ttl_s: int = DEFAULT_YTDLP_CACHE_TTL_S,
        wall_clock: Callable[[], float] | None = None,
    ) -> None:
        self.ttl_s = max(1, int(ttl_s))
        self._clock = wall_clock or time.time
        self._lock = threading.RLock()
        self._entries: dict[str, _CacheRecord] = {}
        self._vid_locks: dict[str, threading.Lock] = {}
        self._in_flight: dict[str, int] = {}
        self.hits = 0
        self.misses = 0
        self.coalesced_waiters = 0
        self.last_resolve_latency_ms = 0
        self.last_cache_hit = False

    def configure(self, *, ttl_s: int) -> None:
        with self._lock:
            self.ttl_s = max(1, int(ttl_s))

    def _get_vid_lock(self, video_id: str) -> tuple[threading.Lock, bool]:
        with self._lock:
            lk = self._vid_locks.get(video_id)
            if lk is None:
                lk = threading.Lock()
                self._vid_locks[video_id] = lk
            already_busy = lk.locked()
            if already_busy:
                self.coalesced_waiters += 1
            return lk, already_busy

    def _compute_effective_ttl(self, info: ResolvedStreamUrl, now: float) -> float:
        ttl = float(self.ttl_s)
        exp = info.expires_at_epoch
        if exp is None:
            exp = extract_url_expire_epoch(info.url)
        if exp is not None:
            rem = exp - now - EXPIRE_SAFETY_MARGIN_S
            if rem > 1.0:
                ttl = min(ttl, rem)
            else:
                ttl = max(1.0, min(ttl, max(1.0, exp - now - 5.0)))
        return ttl

    def get_or_resolve(
        self,
        video_id: str,
        resolve_fn: Callable[[str], ResolvedStreamUrl],
    ) -> tuple[ResolvedStreamUrl, bool, float]:
        """Return (ResolvedStreamUrl, cache_hit, effective_ttl_s), coalescing concurrent resolves."""
        now = self._clock()
        with self._lock:
            rec = self._entries.get(video_id)
            if rec is not None and now < rec.cached_until_wall:
                self.hits += 1
                self.last_cache_hit = True
                return rec.info, True, max(0.0, rec.cached_until_wall - now)

        vid_lock, _ = self._get_vid_lock(video_id)
        with vid_lock:
            now = self._clock()
            with self._lock:
                rec = self._entries.get(video_id)
                if rec is not None and now < rec.cached_until_wall:
                    self.hits += 1
                    self.last_cache_hit = True
                    return rec.info, True, max(0.0, rec.cached_until_wall - now)

            t0 = time.monotonic()
            info = resolve_fn(video_id)
            lat_ms = max(0, int((time.monotonic() - t0) * 1000))
            resolved_at = self._clock()
            eff_ttl = self._compute_effective_ttl(info, resolved_at)
            with self._lock:
                self.misses += 1
                self.last_cache_hit = False
                self.last_resolve_latency_ms = lat_ms
                self._entries[video_id] = _CacheRecord(
                    info=info,
                    cached_until_wall=resolved_at + eff_ttl,
                )
            return info, False, eff_ttl

    def invalidate_if_matches(self, video_id: str, url: str) -> None:
        with self._lock:
            rec = self._entries.get(video_id)
            if rec is not None and rec.info.url == url:
                self._entries.pop(video_id, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            active = sum(1 for r in self._entries.values() if now < r.cached_until_wall)
            return {
                "cache_entries": active,
                "cache_hits": self.hits,
                "cache_misses": self.misses,
                "coalesced_waiters": self.coalesced_waiters,
                "last_resolve_latency_ms": self.last_resolve_latency_ms,
                "last_cache_hit": self.last_cache_hit,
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
    ) -> None:
        self._resolve_fn = resolve_fn
        self._open_segment_fn = open_segment_fn or default_open_upstream_segment
        self.cache = cache or ResolvedUrlCache()
        self.timeout_s = max(1.0, float(timeout_s))
        self._log_fn = log_fn
        self._metrics_lock = threading.Lock()
        self.stream_retries = 0
        self.short_read_aborts = 0

    def _emit(self, payload: dict[str, Any]) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(payload)
            except Exception:
                pass

    def _inc_retry(self) -> None:
        with self._metrics_lock:
            self.stream_retries += 1

    def _inc_short_read(self) -> None:
        with self._metrics_lock:
            self.short_read_aborts += 1

    def stats(self) -> dict[str, Any]:
        base = self.cache.stats()
        with self._metrics_lock:
            base["stream_retries"] = self.stream_retries
            base["short_read_aborts"] = self.short_read_aborts
        return base

    def _open_segment_with_retry(
        self,
        video_id: str,
        info: ResolvedStreamUrl,
        seg_start: int | None,
        seg_end: int | None,
        method: str,
    ) -> tuple[ResolvedStreamUrl, UpstreamSegmentResponse]:
        seg = self._open_segment_fn(
            info.url,
            seg_start,
            seg_end,
            info.http_headers,
            method,
            self.timeout_s,
        )
        if seg.status in (403, 410):
            seg.close()
            self._inc_retry()
            self.cache.invalidate_if_matches(video_id, info.url)
            fresh_info, _, _ = self.cache.get_or_resolve(video_id, self._resolve_fn)
            if fresh_info.content_length != info.content_length:
                self._emit({"kind": "ytlite.standalone.range_retry", "video_id": video_id, "http_status": seg.status, "retry_ok": False})
                raise YtliteError(
                    "upstream_size_mismatch",
                    f"re-resolved audio size changed ({info.content_length} -> {fresh_info.content_length})",
                    http_status=502,
                )
            retry_seg = self._open_segment_fn(
                fresh_info.url,
                seg_start,
                seg_end,
                fresh_info.http_headers,
                method,
                self.timeout_s,
            )
            ok = retry_seg.status in (200, 206)
            self._emit({"kind": "ytlite.standalone.range_retry", "video_id": video_id, "http_status": seg.status, "retry_ok": ok})
            if not ok:
                code = retry_seg.status
                retry_seg.close()
                raise YtliteError(
                    "upstream_forbidden",
                    f"upstream CDN rejected retry with HTTP {code}",
                    http_status=502,
                )
            info = fresh_info
            seg = retry_seg
        return info, seg

    def open_audio_stream(
        self,
        video_id: str,
        *,
        method: str = "GET",
        range_header: str | None = None,
    ) -> StandaloneAudioStream:
        norm_method = (method or "GET").strip().upper()
        if norm_method not in ("GET", "HEAD"):
            raise YtliteError("invalid_method", f"unsupported method: {method!r}", http_status=405)

        info, cache_hit, eff_ttl = self.cache.get_or_resolve(video_id, self._resolve_fn)
        total_size = int(info.content_length)
        if total_size <= 0:
            raise YtliteError("bad_payload", f"resolved audio missing content_length for {video_id}", http_status=502)

        try:
            byte_range = parse_range(range_header, total_size)
        except RangeUnsatisfiableError:
            return StandaloneAudioStream(
                status=416,
                content_type="application/json; charset=utf-8",
                content_length=0,
                content_range=f"bytes */{total_size}",
                accept_ranges="bytes",
                method=norm_method,
            )

        if byte_range is None:
            req_start, req_end = 0, total_size - 1
            out_status = 200
            out_content_range = None
        else:
            req_start, req_end = byte_range
            out_status = 206
            out_content_range = f"bytes {req_start}-{req_end}/{total_size}"

        out_len = req_end - req_start + 1

        if norm_method == "HEAD":
            info, head_seg = self._open_segment_with_retry(video_id, info, req_start, min(req_end, req_start + READ_CHUNK - 1), "HEAD")
            head_status = head_seg.status
            head_seg.close()
            if head_status not in (200, 206):
                raise YtliteError("upstream_http_error", f"upstream HEAD returned HTTP {head_status}", http_status=502)
            return StandaloneAudioStream(
                status=out_status,
                content_type=info.content_type or "audio/mp4",
                content_length=out_len,
                content_range=out_content_range,
                accept_ranges="bytes",
                method="HEAD",
            )

        # Pre-header open of the FIRST segment so CDN failures emit clean 502/504 before headers flush.
        first_end = min(req_end, req_start + UPSTREAM_CHUNK - 1)
        info, first_seg = self._open_segment_with_retry(video_id, info, req_start, first_end, "GET")
        if first_seg.status not in (200, 206):
            st = first_seg.status
            first_seg.close()
            raise YtliteError("upstream_http_error", f"upstream GET returned HTTP {st}", http_status=502)
        if first_seg.status == 206:
            cr_start = _parse_content_range_start(first_seg.headers.get("content-range"))
            if cr_start is not None and cr_start != req_start:
                first_seg.close()
                raise YtliteError(
                    "bad_upstream_range",
                    f"upstream Content-Range start {cr_start} != requested {req_start}",
                    http_status=502,
                )

        self._emit(
            {
                "kind": "ytlite.standalone.extract",
                "video_id": video_id,
                "cold_resolve": not cache_hit,
                "coalesced_waiters": self.cache.stats()["coalesced_waiters"],
                "latency_ms": self.cache.last_resolve_latency_ms,
                "cache_ttl_s": int(eff_ttl),
                "ok": True,
            }
        )

        active_seg_box: list[UpstreamSegmentResponse | None] = [first_seg]

        def _close_active() -> None:
            seg_cur = active_seg_box[0]
            active_seg_box[0] = None
            if seg_cur is not None:
                try:
                    seg_cur.close()
                except Exception:
                    pass

        def _iter_segments(chunk_size: int) -> Iterator[bytes]:
            nonlocal info
            seg_start = req_start
            seg_end = first_end
            seg_cur: UpstreamSegmentResponse | None = active_seg_box[0]
            try:
                while seg_start <= req_end:
                    if seg_cur is None:
                        seg_end = min(req_end, seg_start + UPSTREAM_CHUNK - 1)
                        info, seg_cur = self._open_segment_with_retry(video_id, info, seg_start, seg_end, "GET")
                        active_seg_box[0] = seg_cur
                        if seg_cur.status not in (200, 206):
                            raise YtliteError(
                                "upstream_http_error",
                                f"upstream segment GET returned HTTP {seg_cur.status}",
                                http_status=502,
                            )
                        if seg_cur.status == 206:
                            cr_start = _parse_content_range_start(seg_cur.headers.get("content-range"))
                            if cr_start is not None and cr_start != seg_start:
                                raise YtliteError(
                                    "bad_upstream_range",
                                    f"upstream segment Content-Range start {cr_start} != {seg_start}",
                                    http_status=502,
                                )
                    expected = seg_end - seg_start + 1
                    delivered = 0
                    step = max(4096, min(chunk_size or READ_CHUNK, READ_CHUNK * 4))
                    while delivered < expected:
                        to_read = min(step, expected - delivered)
                        data = seg_cur.read(to_read)
                        if not data:
                            self._inc_short_read()
                            raise YtliteError(
                                "upstream_short_read",
                                f"upstream closed early after {delivered}/{expected} bytes",
                                http_status=502,
                            )
                        if len(data) > expected - delivered:
                            data = data[: expected - delivered]
                        delivered += len(data)
                        yield data
                    _close_active()
                    seg_cur = None
                    seg_start = seg_end + 1
            finally:
                _close_active()

        return StandaloneAudioStream(
            status=out_status,
            content_type=info.content_type or "audio/mp4",
            content_length=out_len,
            content_range=out_content_range,
            accept_ranges="bytes",
            method="GET",
            chunk_iter_fn=_iter_segments,
            on_close=_close_active,
        )


_MEDIA_MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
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
    rng = req.headers.get("Range", "")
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


def stream_ytlite_video(
    req: Any,
    video_id: str,
    *,
    ytlite_client: Any,
    coordinator: Any = None,
    allow_chime_fallback: bool = False,
    next_video_id: str = "",
    prewarm_next_fn: Callable[[str], Any] | None = None,
) -> MediaResponse:
    """Stream YouTube M4A audio via ytlite_client with HEAD/GET/Range support and next-track pre-warming."""
    if ytlite_client is None or (not allow_chime_fallback and coordinator is not None and not coordinator.is_enabled()) or not ytlite_client.is_enabled():
        if coordinator is not None:
            coordinator.record_stream(False, 503, video_id, "YTLITE_DISABLED")
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else _json_resp({"code": "503", "error": "YTLITE_DISABLED", "desc": "ytlite media proxy disabled"}, 503)

    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    try:
        stream = ytlite_client.open_audio_stream(video_id, method=req.method, range_header=rng or None)
    except YtliteError as exc:
        status = exc.http_status or 502
        if coordinator is not None:
            coordinator.record_stream(False, status, video_id, exc.code)
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else _json_resp({"code": str(status), "error": exc.code, "desc": exc.message}, status)

    hdrs = dict(stream.response_headers())
    hdrs.setdefault("Accept-Ranges", "bytes")
    if stream.status not in (200, 206):
        if coordinator is not None:
            coordinator.record_stream(False, stream.status, video_id, f"http_{stream.status}")
        try:
            err_body = b"" if req.method == "HEAD" else stream._resp.read(65536)
        finally:
            stream.close()
        return serve_fallback_alarm_chime_wav(req) if allow_chime_fallback else MediaResponse(stream.status, err_body, stream.content_type, hdrs, content_length=stream.content_length if req.method == "HEAD" else None)

    if coordinator is not None:
        coordinator.record_stream(True, stream.status, video_id, None)
    if req.method == "HEAD":
        stream.close()
        return MediaResponse(stream.status, b"", stream.content_type, hdrs, content_length=stream.content_length)
    schedule_next_track_prewarm(next_video_id, ytlite_client=ytlite_client, prewarm_fn=prewarm_next_fn)
    return MediaResponse(stream.status, b"", stream.content_type, hdrs, stream=stream.iter_chunks(), content_length=stream.content_length, on_close=stream.close)


def serve_static_media_file(req: Any, media_dir: str) -> MediaResponse:
    """Serve local LAN media asset file with optional byte-Range 206 response."""
    p = os.path.join(media_dir, os.path.basename(req.path))
    if not os.path.isfile(p):
        return _json_resp({"code": "404"}, 404)
    with open(p, "rb") as f:
        data = f.read()
    rng = req.headers.get("Range", "")
    req.note["range"] = rng or None
    ct = _MEDIA_MIME.get(os.path.splitext(p)[1], "application/octet-stream")
    if rng.startswith("bytes="):
        a, _, b = rng[6:].partition("-")
        a_i, b_i = int(a or 0), (int(b) if b else len(data) - 1)
        part = data[a_i : b_i + 1]
        return MediaResponse(206, part, ct, {"Content-Range": f"bytes {a_i}-{a_i + len(part) - 1}/{len(data)}", "Accept-Ranges": "bytes"})
    return MediaResponse(200, data, ct, {"Accept-Ranges": "bytes"})
