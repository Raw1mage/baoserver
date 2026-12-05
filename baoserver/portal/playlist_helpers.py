"""Shared track/ingest/preview/MQTT helpers extracted from playlist_routes.py."""
from __future__ import annotations

import inspect
import os
import re
from typing import Any, Callable, Mapping

from baoserver.core.media_models import MediaTrack
from baoserver.edge.mqtt_broker import MqttBrokerError, build_inverse_control_push, push_audio_to_speaker
from baoserver.portal.db import PortalError, PortalForbiddenError, PortalValidationError
from baoserver.portal.mqtt_routes import _is_broker_push_ready, _resolve_alarm_public_base
from baoserver.portal.sessions import SessionContext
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
    try:
        return push_audio_to_speaker(broker, devid, audio_url, title=track.title, has_next=has_next)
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


def _playback_snapshot(router: Any, *, user_id: str, devid: str) -> dict[str, Any]:
    router.runtime.db.assert_device_owner(devid, user_id)
    mq = getattr(router.runtime, "media_queue", None)
    base = (
        mq.snapshot(devid, hydrate=True)
        if mq is not None
        else (router.runtime.playlists.get_playback_state(devid, user_id=user_id) or {"devid": devid, "play_state": "stopped", "tracks": []})
    )
    snap = dict(base)
    broker = getattr(router.runtime, "voice_broker", None)
    lease = broker.get_active_lease(devid) if broker is not None else None
    snap["voice_agent_bound"] = lease is not None
    snap["voice_agent_name"] = str((lease or {}).get("display_name") or "")
    return snap


def _handle_preview_stream(router: Any, ctx: SessionContext, video_id: str, headers: Mapping[str, str]) -> PortalHttpResponse:
    _require_entitled(ctx)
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
            end = min(end, start + 2 * 1024 * 1024 - 1)
            with open(ap, "rb") as fh:
                if start > 0:
                    fh.seek(start)
                body = fh.read(end - start + 1)
            shared_store.touch_lru(video_id)
            resp_hdrs = {
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
                "Content-Range": f"bytes {start}-{start + len(body) - 1}/{total_size}",
            }
            return PortalHttpResponse(
                status=206 if total_size > 0 else 200,
                body=body,
                content_type=str(ready["meta"].get("content_type") or "audio/mp4"),
                headers=resp_hdrs,
            )

    yt_client = getattr(router.runtime, "ytlite_client", None)
    if yt_client is None or not getattr(yt_client, "enabled", True) or not hasattr(yt_client, "open_audio_stream"):
        raise PortalError("YTLITE_UNAVAILABLE", "目前未啟用 YouTube 音訊串流服務", http_status=503)
    try:
        stream = yt_client.open_audio_stream(video_id, method="GET", range_header=rng)
    except YtliteError as exc:
        st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
        raise PortalError(f"YT_{exc.code.upper()}", exc.message, http_status=st) from exc
    try:
        st = int(getattr(stream, "status", 200) or 200)
        ctype = str(getattr(stream, "content_type", "") or "audio/mp4")
        raw_resp = getattr(stream, "resp", stream)
        body = raw_resp.read(2 * 1024 * 1024) if hasattr(raw_resp, "read") else b""
        resp_hdrs = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        if cr := getattr(stream, "content_range", None):
            resp_hdrs["Content-Range"] = str(cr)
        return PortalHttpResponse(status=st, body=body, content_type=ctype, headers=resp_hdrs)
    finally:
        close_fn = getattr(stream, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass
