"""Streaming RFC 9110 byte-range local file responder (zero upward imports)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from typing import Any

from baoserver.providers.media.ytlite import YtliteError

READ_CHUNK = 64 * 1024  # 64 KiB fixed streaming read slice

MEDIA_MIME: dict[str, str] = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

_RANGE_RX = re.compile(r"bytes=(\d*)-(\d*)")


class MediaResponse:
    """Duck-typed HTTP response compatible with edge.http1 Handler without edge import."""

    def __init__(
        self,
        status: int = 200,
        body: Any = b"",
        ctype: str = "application/json; charset=utf-8",
        headers: dict[str, str] | None = None,
        stream: Iterator[bytes] | None = None,
        content_length: int | None = None,
        on_close: Callable[[], Any] | None = None,
    ) -> None:
        if stream is None:
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
        self.status = status
        self.body = body
        self.ctype = ctype
        self.headers = headers or {}
        self.stream = stream
        self.content_length = content_length
        self.on_close = on_close


def json_resp(obj: Any, status: int = 200, headers: dict[str, str] | None = None) -> MediaResponse:
    """Return a UTF-8 JSON MediaResponse."""
    return MediaResponse(status, obj, headers=headers)


class RangeUnsatisfiableError(YtliteError):
    """Raised when an HTTP Range header cannot be satisfied against resource size."""

    def __init__(self, total_size: int) -> None:
        self.total_size = max(0, int(total_size))
        super().__init__(
            "range_unsatisfiable",
            f"requested range not satisfiable for length {self.total_size}",
            http_status=416,
        )


def parse_byte_range(range_header: str | None, total_size: int) -> tuple[int, int] | None:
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
        suffix_len = int(end_s)
        if suffix_len <= 0:
            raise RangeUnsatisfiableError(total_size)
        start = max(0, total_size - suffix_len)
        return start, total_size - 1
    start = int(start_s)
    if start >= total_size:
        raise RangeUnsatisfiableError(total_size)
    if not end_s:
        return start, total_size - 1
    end = int(end_s)
    if end < start:
        raise RangeUnsatisfiableError(total_size)
    return start, min(end, total_size - 1)


def _header_get(headers: Any, key: str) -> str:
    if headers is None:
        return ""
    get_fn = getattr(headers, "get", None)
    if callable(get_fn) and (val := get_fn(key)) is not None:
        return str(val)
    lk = key.lower()
    for k, v in (headers.items() if callable(getattr(headers, "items", None)) else ()):
        if str(k).lower() == lk and v is not None:
            return str(v)
    return ""


def serve_file_range(
    req: Any,
    file_path: str,
    content_type: str | None = None,
    *,
    chunk_size: int = READ_CHUNK,
    extra_headers: dict[str, str] | None = None,
) -> MediaResponse:
    """Serve a local or NFS file with O(chunk_size) streaming and RFC 9110 200/206/416."""
    try:
        if not file_path or not os.path.isfile(file_path):
            return json_resp({"code": "404"}, 404)
        total_size = int(os.path.getsize(file_path))
    except OSError:
        return json_resp({"code": "404"}, 404)

    method = str(getattr(req, "method", "GET") or "GET").strip().upper()
    rng = _header_get(getattr(req, "headers", None), "Range").strip()
    note = getattr(req, "note", None)
    if isinstance(note, dict):
        note["range"] = rng or None

    ext = os.path.splitext(file_path)[1].lower()
    ct = content_type or MEDIA_MIME.get(ext, "application/octet-stream")
    base_headers = dict(extra_headers or {})
    base_headers["Accept-Ranges"] = "bytes"

    try:
        parsed = parse_byte_range(rng, total_size)
    except RangeUnsatisfiableError:
        err_headers = dict(base_headers)
        err_headers["Content-Range"] = f"bytes */{total_size}"
        return json_resp(
            {"code": "RANGE_NOT_SATISFIABLE", "desc": f"bytes */{total_size}"},
            416,
            headers=err_headers,
        )

    if total_size == 0:
        return MediaResponse(200, b"", ct, base_headers, stream=None, content_length=0)

    if parsed is not None:
        start, end = parsed
        status = 206
        base_headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
    else:
        start, end = 0, total_size - 1
        status = 200

    length = end - start + 1
    if method == "HEAD":
        return MediaResponse(status, b"", ct, base_headers, stream=None, content_length=length)

    slice_size = max(1024, int(chunk_size or READ_CHUNK))
    try:
        fh = open(file_path, "rb")
        if start > 0:
            fh.seek(start)
    except OSError:
        return json_resp({"code": "404"}, 404)

    closed = False

    def _close_fh() -> None:
        nonlocal closed
        if not closed:
            closed = True
            try:
                fh.close()
            except Exception:
                pass

    def _iter_chunks() -> Iterator[bytes]:
        remaining = length
        try:
            while remaining > 0:
                to_read = slice_size if remaining > slice_size else remaining
                chunk = fh.read(to_read)
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            _close_fh()

    return MediaResponse(
        status,
        b"",
        ct,
        base_headers,
        stream=_iter_chunks(),
        content_length=length,
        on_close=_close_fh,
    )


__all__ = [
    "MEDIA_MIME",
    "MediaResponse",
    "READ_CHUNK",
    "RangeUnsatisfiableError",
    "json_resp",
    "parse_byte_range",
    "serve_file_range",
]
