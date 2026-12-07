"""Shared track/ingest/preview/MQTT helpers extracted from playlist_routes.py."""
from __future__ import annotations

import inspect
import os
import re
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from baoserver.core.media_models import MediaTrack
from baoserver.edge.mqtt_broker import MqttBrokerError, build_inverse_control_push, push_audio_to_speaker
from baoserver.portal.db import PortalError, PortalForbiddenError, PortalValidationError
from baoserver.portal.mqtt_routes import _is_broker_push_ready, _resolve_alarm_public_base
from baoserver.portal.sessions import SessionContext
from baoserver.portal.vault_types import _is_blocked_metadata_host
from baoserver.portal.views_shell import PortalHttpResponse, _get_header
from baoserver.providers.media.file_range import RangeUnsatisfiableError, parse_byte_range
from baoserver.providers.media.playlist_ingest import PlaylistIngestor
from baoserver.providers.media.ytlite import YtliteError

_BARE_YT_PL_RX = re.compile(r"(?:PL|RD|UU|LL|OL)[A-Za-z0-9_-]{8,}")
_BARE_YT_VID_RX = re.compile(r"[A-Za-z0-9_-]{11}")


def _require_entitled(ctx: SessionContext) -> None:
    if not ctx.ytlite_entitled and (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("YTLITE_PERMISSION_DENIED", "您的帳號尚未開啟 YouTube 播放權限")


def _parse_track(raw: Any) -> MediaTrack:
    if isinstance(raw, MediaTrack):
        return raw
    if not isinstance(raw, Mapping):
        raise PortalValidationError("PORTAL_INVALID_INPUT", "track item must be an object")
    vid = str(raw.get("video_id") or raw.get("videoId") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,32}", vid):
        raise PortalValidationError("PORTAL_INVALID_INPUT", f"invalid video_id: {vid!r}")
    return MediaTrack(
        video_id=vid,
        title=str(raw.get("title") or vid).strip()[:240] or vid,
        author=str(raw.get("author") or raw.get("channel_title") or "").strip()[:120],
        author_id=str(raw.get("author_id") or raw.get("channel_id") or "").strip()[:64],
        length_seconds=max(0, int(raw.get("length_seconds") or raw.get("duration_sec") or 0)),
        thumbnail=str(raw.get("thumbnail") or raw.get("thumb_url") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").strip(),
    )


def _build_ingestor(router: Any) -> PlaylistIngestor:
    custom = getattr(router.runtime, "playlist_ingestor", None)
    if custom is not None:
        return custom
    return PlaylistIngestor(ytlite_bridge=getattr(router.runtime, "ytlite_bridge", None))


def _make_blocked_check(router: Any, user_id: str) -> Callable[[MediaTrack], bool]:
    from baoserver.portal.media_prefs import MediaPrefsStore

    blocks = (router.runtime.media_prefs.list_preferences(user_id) or {}).get("blocks") or []
    if not blocks:
        return lambda _tr: False

    def _is_blocked(tr: MediaTrack) -> bool:
        _, blocked_cnt = MediaPrefsStore.filter_tracks([tr], blocks)
        return blocked_cnt > 0

    return _is_blocked


def _run_ingest(router: Any, user_id: str, source: str, *, max_items: int | None = None) -> dict[str, Any]:
    ingestor = _build_ingestor(router)
    try:
        kwargs: dict[str, Any] = {"blocked_check": _make_blocked_check(router, user_id), "max_items": max_items}
        if "user_id" in inspect.signature(ingestor.ingest).parameters:
            kwargs["user_id"] = user_id
        res = ingestor.ingest(source, **kwargs)
    except YtliteError as exc:
        st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
        if st == 400:
            raise PortalValidationError("PORTAL_INVALID_INPUT", exc.message) from exc
        raise PortalError(f"YT_{exc.code.upper()}", exc.message, http_status=st) from exc
    return {
        "source_kind": res.source_kind,
        "title": res.title,
        "tracks": [t.to_dict() for t in res.tracks],
        "channel_playlists": list(res.channel_playlists or []),
        "skipped_blocked": int(res.skipped_blocked),
        "skipped_live": int(res.skipped_live),
        "skipped_duplicates": int(res.skipped_duplicates),
        "skipped_invalid": int(res.skipped_invalid),
        "truncated": bool(res.truncated),
    }


def _resolve_import_playlist_name(ing: Mapping[str, Any], raw_name: Any, source: str) -> str:
    """Default new playlist name to resolved YouTube title instead of hardcoded placeholder."""
    explicit = str(raw_name or "").strip()
    if explicit:
        return explicit[:120]
    src = str(source or "").strip()
    title = str(ing.get("title") or "").strip()
    if (
        title
        and title != src
        and not _BARE_YT_PL_RX.fullmatch(title)
        and not _BARE_YT_VID_RX.fullmatch(title)
    ):
        return title[:120]
    tracks = ing.get("tracks") or []
    if len(tracks) == 1 and isinstance(tracks[0], Mapping):
        track_title = str(tracks[0].get("title") or "").strip()
        if track_title and track_title != src and not _BARE_YT_VID_RX.fullmatch(track_title):
            return track_title[:120]
    return "匯入清單"


def _push_speaker_track(runtime: Any, *, devid: str, track: MediaTrack, has_next: bool) -> dict[str, Any]:
    broker = getattr(runtime, "mqtt_broker", None)
    mq = getattr(runtime, "media_queue", None)
    if not _is_broker_push_ready(broker, devid):
        return {"pushed": False, "reason": "MQTT_DEVICE_OFFLINE"}
    if mq is None:
        return {"pushed": False, "reason": "MEDIA_QUEUE_UNAVAILABLE"}
    tok = mq.issue_preview_token(track.video_id, ttl_s=float(getattr(mq, "ttl_s", 3600.0)))
    audio_url = f"{_resolve_alarm_public_base(runtime)}/ainirobot/yt/{tok}.m4a"
    actor = getattr(runtime, "playback_actor", None)
    epoch_id = actor.current_epoch_id(devid) if actor is not None else None
    try:
        return push_audio_to_speaker(broker, devid, audio_url, title=track.title, has_next=has_next, epoch_id=epoch_id)
    except MqttBrokerError as exc:
        return {"pushed": False, "reason": exc.code, "message": exc.message}


def _push_speaker_inv(runtime: Any, *, devid: str, command: str) -> dict[str, Any]:
    broker = getattr(runtime, "mqtt_broker", None)
    if not _is_broker_push_ready(broker, devid):
        return {"pushed": False, "reason": "MQTT_DEVICE_OFFLINE"}
    try:
        dom, intent, data = build_inverse_control_push(command)
        return {"pushed": True, **broker.publish_push_protocol(devid, domain=dom, intent=intent, data=data)}
    except MqttBrokerError as exc:
        return {"pushed": False, "reason": exc.code, "message": exc.message}


def _playback_snapshot(
    router: Any,
    *,
    user_id: str,
    devid: str,
    base_snap: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    router.runtime.db.assert_device_owner(devid, user_id)
    actor = getattr(router.runtime, "playback_actor", None)
    mq = getattr(router.runtime, "media_queue", None)
    if base_snap is not None:
        base = base_snap
    elif actor is not None:
        base = actor.get_snapshot(devid, hydrate=True)
    elif mq is not None:
        base = mq.snapshot(devid, hydrate=True)
    else:
        base = router.runtime.playlists.get_playback_state(devid, user_id=user_id) or {"devid": devid, "play_state": "stopped", "tracks": []}
    snap = dict(base)
    boot_id = getattr(router.runtime, "server_boot_id", "")
    if boot_id:
        snap["server_boot_id"] = boot_id
    broker = getattr(router.runtime, "voice_broker", None)
    lease = broker.get_active_lease(devid) if broker is not None else None
    snap["voice_agent_bound"] = lease is not None
    snap["voice_agent_name"] = str((lease or {}).get("display_name") or "")
    return snap


def _playback_envelope(
    router: Any,
    *,
    user_id: str,
    devid: str,
    base_snap: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    pb = _playback_snapshot(router, user_id=user_id, devid=devid, base_snap=base_snap)
    build_fn = getattr(router.runtime, "build_playback_envelope", None)
    if callable(build_fn):
        return build_fn(devid, snap=pb, user_id=user_id)
    return {
        "type": "snapshot",
        "devid": devid,
        "server_boot_id": pb.get("server_boot_id", ""),
        "state_seq": int(pb.get("state_seq") or 0),
        "epoch_id": int(pb.get("epoch_id") or 0),
        "playback": pb,
        "mqtt": {},
        "active_nags": [],
    }


_PREVIEW_MAX_BYTES = 2 * 1024 * 1024
_RANGE_SPEC_RX = re.compile(r"bytes\s*=\s*(\d+)-(\d*)", re.I)
_RANGE_SUFFIX_RX = re.compile(r"bytes\s*=\s*-(\d+)", re.I)
_CONTENT_RANGE_RX = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)


def _clamp_preview_range(raw_range: str | None, *, max_bytes: int = _PREVIEW_MAX_BYTES) -> str:
    """Clamp open-ended or oversized Range headers so upstream requests stay bounded."""
    default_hdr = f"bytes=0-{min(524287, max_bytes - 1)}"
    clean = str(raw_range or "").strip()
    if not clean:
        return default_hdr
    first = clean.split(",", 1)[0].strip()
    if m := _RANGE_SPEC_RX.fullmatch(first):
        start = int(m.group(1))
        if m.group(2):
            end = int(m.group(2))
            if end < start:
                return default_hdr
            return f"bytes={start}-{min(end, start + max_bytes - 1)}"
        return f"bytes={start}-{start + max_bytes - 1}"
    if m := _RANGE_SUFFIX_RX.fullmatch(first):
        return f"bytes=-{max(1, min(int(m.group(1)), max_bytes))}"
    return default_hdr


def _build_upstream_preview_response(
    *,
    status: int,
    content_type: str,
    raw_content_range: str | None,
    upstream_content_length: str | None,
    read_fn: Callable[[int], bytes] | None,
    method: str,
) -> PortalHttpResponse:
    """Normalize upstream preview status/Content-Range without emitting mismatched Content-Length."""
    norm_method = "HEAD" if method.upper() == "HEAD" else "GET"
    st = int(status or 200)
    ctype = str(content_type or "audio/mp4").split(";")[0].strip() or "audio/mp4"
    resp_hdrs: dict[str, str] = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
    parsed_cr = _CONTENT_RANGE_RX.fullmatch(str(raw_content_range or "").strip()) if raw_content_range else None

    if norm_method == "HEAD":
        if parsed_cr is not None:
            resp_hdrs["Content-Range"] = f"bytes {parsed_cr.group(1)}-{parsed_cr.group(2)}/{parsed_cr.group(3)}"
        return PortalHttpResponse(status=st, body=b"", content_type=ctype, headers=resp_hdrs)

    raw_chunk = read_fn(_PREVIEW_MAX_BYTES + 1) if callable(read_fn) else b""
    truncated = len(raw_chunk) > _PREVIEW_MAX_BYTES
    body = raw_chunk[:_PREVIEW_MAX_BYTES]
    if st in (200, 206) and not body:
        raise PortalError("YTLITE_EMPTY_STREAM", "音訊串流未回傳有效資料", http_status=502)
    if parsed_cr is not None and len(body) > 0:
        cr_start, cr_end, cr_total = int(parsed_cr.group(1)), int(parsed_cr.group(2)), parsed_cr.group(3)
        if (cr_end - cr_start + 1) == len(body):
            resp_hdrs["Content-Range"] = f"bytes {cr_start}-{cr_end}/{cr_total}"
        else:
            st = 206
            resp_hdrs["Content-Range"] = f"bytes {cr_start}-{cr_start + len(body) - 1}/{cr_total}"
    elif truncated and len(body) > 0 and st == 200:
        cl_s = str(upstream_content_length or "").strip()
        total_hint = cl_s if cl_s.isdigit() else "*"
        st = 206
        resp_hdrs["Content-Range"] = f"bytes 0-{len(body) - 1}/{total_hint}"
    return PortalHttpResponse(status=st, body=body, content_type=ctype, headers=resp_hdrs)


def _validate_preview_stream_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or _is_blocked_metadata_host(parsed.hostname or "")
    ):
        raise PortalError("YTLITE_STREAM_BLOCKED", "音訊串流來源網址不合法或受限", http_status=502)
    return url


class _SafePreviewRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        _validate_preview_stream_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_PREVIEW_OPENER = urllib.request.build_opener(_SafePreviewRedirectHandler())


def _proxy_bridge_audio_stream(
    bridge: Any, ctx: SessionContext, video_id: str, range_header: str, *, method: str = "GET"
) -> PortalHttpResponse:
    try:
        info = bridge.resolve_audio_stream(user_id=ctx.user_id, video_id=video_id)
    except YtliteError as exc:
        st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
        raise PortalError(f"YT_{exc.code.upper()}", exc.message, http_status=st) from exc
    if isinstance(info, Mapping):
        raw_url = info.get("url") or info.get("stream_url") or ""
        default_ctype = info.get("mime_type") or info.get("content_type") or "audio/mp4"
        extra_hdrs = info.get("http_headers") if isinstance(info.get("http_headers"), Mapping) else {}
    else:
        raw_url = getattr(info, "url", "") or getattr(info, "stream_url", "") or ""
        default_ctype = getattr(info, "mime_type", "") or getattr(info, "content_type", "") or "audio/mp4"
        extra_hdrs = getattr(info, "http_headers", None) or {}
    stream_url = _validate_preview_stream_url(str(raw_url))
    norm_method = "HEAD" if method.upper() == "HEAD" else "GET"
    req_hdrs = {
        str(k): str(v)
        for k, v in dict(extra_hdrs).items()
        if str(k).lower() not in ("host", "connection", "content-length", "range")
    }
    req_hdrs.setdefault("User-Agent", "baoserver-audio-preview/1.0")
    req_hdrs["Range"] = range_header
    req = urllib.request.Request(stream_url, headers=req_hdrs, method=norm_method)
    try:
        with _PREVIEW_OPENER.open(req, timeout=10.0) as resp:
            hdrs_map = getattr(resp, "headers", None)
            raw_ctype = (hdrs_map.get("Content-Type") if hdrs_map is not None else None) or str(default_ctype)
            return _build_upstream_preview_response(
                status=int(getattr(resp, "status", 200) or 200),
                content_type=str(raw_ctype),
                raw_content_range=(hdrs_map.get("Content-Range") if hdrs_map is not None else None),
                upstream_content_length=(hdrs_map.get("Content-Length") if hdrs_map is not None else None),
                read_fn=getattr(resp, "read", None),
                method=norm_method,
            )
    except urllib.error.HTTPError as exc:
        st = exc.code if isinstance(exc.code, int) and 400 <= exc.code < 600 else 502
        raise PortalError("YTLITE_UPSTREAM_HTTP", f"音訊串流來源回應錯誤（HTTP {st}）", http_status=st if st != 401 else 502) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PortalError("YTLITE_UPSTREAM_TIMEOUT", f"音訊串流代理連線失敗（{type(exc).__name__}）", http_status=502) from exc


def _preview_read_fn(stream: Any) -> Callable[[int], bytes] | None:
    """Return a bounded byte reader for UpstreamAudioStream (.resp.read) or StandaloneAudioStream (.iter_chunks)."""
    raw_resp = getattr(stream, "resp", None)
    resp_read = getattr(raw_resp, "read", None) if raw_resp is not None else getattr(stream, "read", None)
    if callable(resp_read):
        return resp_read
    iter_fn = getattr(stream, "iter_chunks", None)
    if not callable(iter_fn):
        return None

    def _read_iter(limit: int) -> bytes:
        buf = bytearray()
        want = max(0, int(limit))
        for chunk in iter_fn():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) >= want:
                break
        return bytes(buf[:want])

    return _read_iter


def _handle_preview_stream(
    router: Any, ctx: SessionContext, video_id: str, headers: Mapping[str, str], *, method: str = "GET"
) -> PortalHttpResponse:
    _require_entitled(ctx)
    norm_method = "HEAD" if str(method or "GET").upper() == "HEAD" else "GET"
    rng = _get_header(headers, "Range") or "bytes=0-524287"
    shared_store = getattr(router.runtime, "shared_media_store", None)
    if shared_store is not None and shared_store.is_mounted():
        try:
            ready = shared_store.get_ready_paths(video_id)
        except Exception:
            ready = None
        if ready is not None:
            ap = ready["audio_path"]
            total_size = int(os.path.getsize(ap))
            try:
                parsed = parse_byte_range(rng, total_size)
            except RangeUnsatisfiableError as exc:
                raise PortalError("RANGE_NOT_SATISFIABLE", str(exc), http_status=416) from exc
            start, end = parsed if parsed is not None else (0, min(total_size - 1, 524287))
            end = min(end, start + _PREVIEW_MAX_BYTES - 1)
            span_len = max(0, end - start + 1)
            if norm_method == "HEAD":
                body = b""
            else:
                with open(ap, "rb") as fh:
                    if start > 0:
                        fh.seek(start)
                    body = fh.read(span_len)
                shared_store.touch_lru(video_id)
            actual_len = span_len if norm_method == "HEAD" else len(body)
            resp_hdrs = {
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
                "Content-Range": f"bytes {start}-{max(start, start + actual_len - 1)}/{total_size}",
            }
            return PortalHttpResponse(
                status=206 if total_size > 0 else 200,
                body=body,
                content_type=str(ready["meta"].get("content_type") or "audio/mp4"),
                headers=resp_hdrs,
            )

    upstream_rng = _clamp_preview_range(rng) if norm_method == "GET" else rng
    yt_client = getattr(router.runtime, "ytlite_client", None)
    yt_err: PortalError | None = None
    if yt_client is not None and getattr(yt_client, "enabled", True) and hasattr(yt_client, "open_audio_stream"):
        try:
            stream = yt_client.open_audio_stream(video_id, method=norm_method, range_header=upstream_rng)
            try:
                return _build_upstream_preview_response(
                    status=int(getattr(stream, "status", 200) or 200),
                    content_type=str(getattr(stream, "content_type", "") or "audio/mp4"),
                    raw_content_range=getattr(stream, "content_range", None),
                    upstream_content_length=getattr(stream, "content_length", None),
                    read_fn=_preview_read_fn(stream),
                    method=norm_method,
                )
            finally:
                close_fn = getattr(stream, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
        except YtliteError as exc:
            st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
            yt_err = PortalError(f"YT_{exc.code.upper()}", exc.message, http_status=st)

    bridge = getattr(router.runtime, "ytlite_bridge", None)
    if bridge is not None and getattr(bridge, "enabled", True) and hasattr(bridge, "resolve_audio_stream"):
        return _proxy_bridge_audio_stream(bridge, ctx, video_id, upstream_rng, method=norm_method)
    if yt_err is not None:
        raise yt_err
    raise PortalError("YTLITE_UNAVAILABLE", "目前未啟用 YouTube 音訊串流服務", http_status=503)
