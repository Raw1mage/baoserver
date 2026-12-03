"""Ytlite LAN audio search & itag 140 M4A streaming client."""
from __future__ import annotations

from dataclasses import dataclass
import http.client
import json
import os
import re
import socket
import threading
import time
from typing import Any, Callable, Iterator
import urllib.parse

from baoserver.core.config import ConfigError, SecretPermissionError, check_secret_file

_VIDEO_ID_RX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class YtliteError(RuntimeError):
    """Typed error for ytlite configuration, auth, network, or upstream failures (no silent fallback)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status

    def __str__(self) -> str:
        if self.http_status is not None:
            return f"[ytlite:{self.code}:http={self.http_status}] {self.message}"
        return f"[ytlite:{self.code}] {self.message}"


@dataclass(frozen=True)
class MediaTrack:
    video_id: str
    title: str
    author: str = ""
    author_id: str = ""
    length_seconds: int = 0
    thumbnail: str = ""
    live_now: bool = False


class UpstreamAudioStream:
    """Streaming HTTP response wrapper holding an open upstream connection."""

    def __init__(
        self,
        *,
        status: int,
        content_type: str,
        content_length: int | None,
        content_range: str | None,
        accept_ranges: str | None,
        resp: http.client.HTTPResponse,
        conn: http.client.HTTPConnection,
        method: str = "GET",
    ):
        self.status = int(status)
        self.content_type = content_type
        self.content_length = content_length
        self.content_range = content_range
        self.accept_ranges = accept_ranges
        self._resp = resp
        self._conn = conn
        self._method = method.upper()
        self._closed = False

    def response_headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if self.accept_ranges:
            hdrs["Accept-Ranges"] = self.accept_ranges
        if self.content_range:
            hdrs["Content-Range"] = self.content_range
        return hdrs

    def iter_chunks(self, chunk_size: int = 65536) -> Iterator[bytes]:
        if self._method == "HEAD":
            return
        try:
            while not self._closed:
                chunk = self._resp.read(chunk_size)
                if not chunk:
                    break
                yield chunk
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
        try:
            self._conn.close()
        except Exception:
            pass


def _scrub_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "<REDACTED>")
    return text


class YtliteClient:
    """Thread-safe HTTP client for ytlite LAN audio search & Range-aware M4A proxy."""

    def __init__(
        self,
        *,
        base_url: str,
        token_file: str = "",
        timeout_s: float = 10.0,
        search_limit: int = 5,
        enabled: bool = True,
        skip_live: bool = True,
        min_duration_s: int = 0,
        max_duration_s: int = 0,
        token_resolver: Callable[[], str] | None = None,
    ):
        clean_base = (base_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlsplit(clean_base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise YtliteError("invalid_config", f"invalid ytlite.base_url: {base_url!r}")
        if float(timeout_s) <= 0:
            raise YtliteError("invalid_config", f"ytlite.timeout_s must be > 0, got {timeout_s}")
        if int(search_limit) < 1:
            raise YtliteError("invalid_config", f"ytlite.search_limit must be >= 1, got {search_limit}")

        self._cfg_lock = threading.RLock()
        self.base_url = clean_base
        self._scheme = parsed.scheme
        self._host = parsed.hostname or ""
        self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self._base_path = parsed.path.rstrip("/")
        self.token_file = (token_file or "").strip()
        self.timeout_s = float(timeout_s)
        self.search_limit = int(search_limit)
        self.enabled = bool(enabled)
        self.skip_live = bool(skip_live)
        self.min_duration_s = max(0, int(min_duration_s))
        self.max_duration_s = max(0, int(max_duration_s))
        self._token_resolver = token_resolver

        self._token_lock = threading.Lock()
        self._cached_token: str | None = None
        self._cached_stat: tuple[int, int] | None = None

    def is_enabled(self) -> bool:
        with self._cfg_lock:
            return bool(self.enabled)

    def configure_runtime(
        self,
        *,
        enabled: bool | None = None,
        base_url: str | None = None,
        timeout_s: float | None = None,
        search_limit: int | None = None,
        skip_live: bool | None = None,
        min_duration_s: int | None = None,
        max_duration_s: int | None = None,
        token_file: str | None = None,
        token_resolver: Callable[[], str] | None = None,
        clear_token_resolver: bool = False,
    ) -> None:
        """Atomically hot-reload client target, timeouts, filtering, and token source."""
        with self._cfg_lock:
            if base_url is not None:
                clean_base = (base_url or "").strip().rstrip("/")
                parsed = urllib.parse.urlsplit(clean_base)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    raise YtliteError("invalid_config", f"invalid ytlite.base_url: {base_url!r}")
                self.base_url = clean_base
                self._scheme = parsed.scheme
                self._host = parsed.hostname or ""
                self._port = parsed.port or (443 if parsed.scheme == "https" else 80)
                self._base_path = parsed.path.rstrip("/")
            if timeout_s is not None:
                if float(timeout_s) <= 0:
                    raise YtliteError("invalid_config", f"ytlite.timeout_s must be > 0, got {timeout_s}")
                self.timeout_s = float(timeout_s)
            if search_limit is not None:
                if int(search_limit) < 1:
                    raise YtliteError("invalid_config", f"ytlite.search_limit must be >= 1, got {search_limit}")
                self.search_limit = int(search_limit)
            if enabled is not None:
                self.enabled = bool(enabled)
            if skip_live is not None:
                self.skip_live = bool(skip_live)
            if min_duration_s is not None:
                self.min_duration_s = max(0, int(min_duration_s))
            if max_duration_s is not None:
                self.max_duration_s = max(0, int(max_duration_s))
            if token_file is not None or token_resolver is not None or clear_token_resolver:
                with self._token_lock:
                    if token_file is not None:
                        self.token_file = (token_file or "").strip()
                    if clear_token_resolver:
                        self._token_resolver = None
                    elif token_resolver is not None:
                        self._token_resolver = token_resolver
                    self._cached_token = None
                    self._cached_stat = None

    def _snapshot_cfg(self) -> tuple[str, int, str, float, int, bool, int, int, str, Callable[[], str] | None]:
        with self._cfg_lock:
            return (
                self._scheme,
                self._host,
                self._port,
                self._base_path,
                self.timeout_s,
                self.search_limit,
                self.skip_live,
                self.min_duration_s,
                self.max_duration_s,
                self.token_file,
                self._token_resolver,
            )

    def _load_token(self) -> str:
        with self._cfg_lock:
            token_file = self.token_file
            resolver = self._token_resolver

        if resolver is not None:
            try:
                resolved_tok = (resolver() or "").strip()
            except YtliteError:
                raise
            except Exception as exc:
                raise YtliteError("token_unavailable", f"ytlite token resolver failed: {exc}", http_status=503) from exc
            if not resolved_tok or any(ch in resolved_tok for ch in ("\r", "\n")):
                raise YtliteError("token_invalid", "resolved ytlite token is empty or multi-line", http_status=503)
            return resolved_tok

        if not token_file:
            raise YtliteError("token_missing", "ytlite.token_file must not be empty", http_status=503)
        with self._token_lock:
            try:
                check_secret_file(token_file, required=True)
            except SecretPermissionError as exc:
                self._cached_token = None
                self._cached_stat = None
                raise YtliteError("token_permission", str(exc), http_status=503) from exc
            except ConfigError as exc:
                self._cached_token = None
                self._cached_stat = None
                raise YtliteError("token_missing", str(exc), http_status=503) from exc

            try:
                st = os.stat(token_file)
                sig = (int(st.st_mtime_ns), int(st.st_size))
                if self._cached_token is not None and self._cached_stat == sig:
                    return self._cached_token
                with open(token_file, encoding="utf-8") as f:
                    token = f.read().strip()
            except OSError as exc:
                raise YtliteError("token_read_error", f"failed to read ytlite token_file: {exc}", http_status=503) from exc

            if not token or any(ch in token for ch in ("\r", "\n")):
                raise YtliteError("token_invalid", "ytlite token_file is empty or multi-line", http_status=503)
            self._cached_token = token
            self._cached_stat = sig
            return token

    @staticmethod
    def _make_conn_for(scheme: str, host: str, port: int, timeout_s: float) -> http.client.HTTPConnection:
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout_s)
        return http.client.HTTPConnection(host, port, timeout=timeout_s)

    def _make_conn(self) -> http.client.HTTPConnection:
        with self._cfg_lock:
            return self._make_conn_for(self._scheme, self._host, self._port, self.timeout_s)

    def search(self, query: str, limit: int | None = None) -> list[MediaTrack]:
        q = (query or "").strip()
        if not q:
            raise YtliteError("invalid_query", "search query must not be empty", http_status=422)
        (
            scheme,
            host,
            port,
            base_path,
            timeout_s,
            default_limit,
            skip_live,
            min_duration_s,
            max_duration_s,
            _tok_file,
            _resolver,
        ) = self._snapshot_cfg()
        eff_limit = max(1, int(default_limit if limit is None else limit))
        token = self._load_token()
        qs = urllib.parse.urlencode({"q": q, "limit": eff_limit})
        path = f"{base_path}/api/audio/search?{qs}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        conn = self._make_conn_for(scheme, host, port, timeout_s)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            status = int(resp.status)
            raw = resp.read(2 * 1024 * 1024 + 1)
        except (TimeoutError, socket.timeout) as exc:
            raise YtliteError(
                "timeout",
                f"ytlite search timed out after {timeout_s}s: {exc}",
                http_status=504,
            ) from exc
        except (http.client.HTTPException, OSError) as exc:
            raise YtliteError(
                "network_error",
                _scrub_secret(f"ytlite search failed: {type(exc).__name__}: {exc}", token),
                http_status=502,
            ) from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

        if status != 200:
            detail = _scrub_secret(raw[:240].decode("utf-8", "replace"), token)
            raise YtliteError(
                f"http_{status}",
                f"ytlite search HTTP {status}: {detail}",
                http_status=status,
            )

        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise YtliteError("bad_payload", f"ytlite search returned invalid JSON: {exc}", http_status=502) from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise YtliteError("bad_payload", "ytlite search payload missing results list", http_status=502)

        raw_results: list[Any] = payload["results"]
        if not raw_results:
            return []

        tracks: list[MediaTrack] = []
        saw_live = False
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            live_now = bool(item.get("liveNow", False))
            if live_now and skip_live:
                saw_live = True
                continue
            vid = str(item.get("videoId") or "").strip()
            title = str(item.get("title") or "").strip()
            if not vid or not _VIDEO_ID_RX.fullmatch(vid):
                continue
            try:
                length_s = max(0, int(item.get("lengthSeconds") or 0))
            except (TypeError, ValueError):
                length_s = 0
            if min_duration_s > 0 and not live_now and length_s < min_duration_s:
                continue
            if max_duration_s > 0 and not live_now and length_s > max_duration_s:
                continue
            tracks.append(
                MediaTrack(
                    video_id=vid,
                    title=title or vid,
                    author=str(item.get("author") or "").strip(),
                    author_id=str(item.get("authorId") or "").strip(),
                    length_seconds=length_s,
                    thumbnail=str(item.get("thumbnail") or "").strip(),
                    live_now=live_now,
                )
            )

        if not tracks and saw_live:
            raise YtliteError(
                "live_only",
                f"only live streams found for query {q!r}",
                http_status=422,
            )
        return tracks

    def open_audio_stream(
        self,
        video_id: str,
        *,
        method: str = "GET",
        range_header: str | None = None,
    ) -> UpstreamAudioStream:
        vid = (video_id or "").strip()
        if not _VIDEO_ID_RX.fullmatch(vid):
            raise YtliteError("invalid_video_id", f"invalid videoId: {video_id!r}", http_status=400)
        norm_method = (method or "GET").strip().upper()
        if norm_method not in ("GET", "HEAD"):
            raise YtliteError("invalid_method", f"unsupported method: {method!r}", http_status=405)

        scheme, host, port, base_path, timeout_s, *_rest = self._snapshot_cfg()
        token = self._load_token()
        headers = {"Authorization": f"Bearer {token}"}
        if range_header and range_header.strip():
            headers["Range"] = range_header.strip()

        path = f"{base_path}/api/audio/{urllib.parse.quote(vid, safe='')}"
        conn = self._make_conn_for(scheme, host, port, timeout_s)
        try:
            conn.request(norm_method, path, headers=headers)
            resp = conn.getresponse()
        except (TimeoutError, socket.timeout) as exc:
            try:
                conn.close()
            except Exception:
                pass
            raise YtliteError(
                "timeout",
                f"ytlite stream timed out after {timeout_s}s: {exc}",
                http_status=504,
            ) from exc
        except (http.client.HTTPException, OSError) as exc:
            try:
                conn.close()
            except Exception:
                pass
            raise YtliteError(
                "network_error",
                _scrub_secret(f"ytlite stream failed: {type(exc).__name__}: {exc}", token),
                http_status=502,
            ) from exc

        status = int(resp.status)
        hdrs_ci = {k.lower(): v for k, v in resp.getheaders()}
        ctype = hdrs_ci.get("content-type") or ("audio/mp4" if status in (200, 206) else "application/json; charset=utf-8")
        cl_raw = hdrs_ci.get("content-length")
        content_length: int | None = None
        if cl_raw is not None:
            try:
                content_length = max(0, int(cl_raw))
            except ValueError:
                content_length = None
        if norm_method == "HEAD":
            try:
                resp.read()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass

        return UpstreamAudioStream(
            status=status,
            content_type=ctype,
            content_length=content_length,
            content_range=hdrs_ci.get("content-range"),
            accept_ranges=hdrs_ci.get("accept-ranges"),
            resp=resp,
            conn=conn,
            method=norm_method,
        )

    def probe_stream_head(self, video_id: str) -> dict[str, Any]:
        """Run a lightweight HEAD request against /api/audio/{videoId} for Admin diagnostics."""
        t0 = time.monotonic()
        stream = self.open_audio_stream(video_id, method="HEAD")
        try:
            latency_ms = int(round(max(0.0, (time.monotonic() - t0) * 1000.0)))
            return {
                "checked": True,
                "video_id": video_id,
                "http_status": stream.status,
                "content_type": stream.content_type,
                "content_length": stream.content_length,
                "accept_ranges": stream.accept_ranges,
                "latency_ms": latency_ms,
            }
        finally:
            stream.close()
