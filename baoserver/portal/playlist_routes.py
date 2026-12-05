"""User-scoped REST + SSE handlers for Playback Studio playlists and device playback (A61)."""
from __future__ import annotations

import inspect
import json
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.core.media_models import MediaTrack
from baoserver.edge.mqtt_broker import MqttBrokerError, build_inverse_control_push, push_audio_to_speaker
from baoserver.portal.db import PortalError, PortalForbiddenError, PortalValidationError
from baoserver.portal.mqtt_routes import _is_broker_push_ready, _resolve_alarm_public_base, try_push_alarm
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_shell import PortalHttpResponse, _get_header
from baoserver.providers.media.file_range import RangeUnsatisfiableError, parse_byte_range
from baoserver.providers.media.playlist_ingest import PlaylistIngestor
from baoserver.providers.media.shared_store import SharedStoreError
from baoserver.providers.media.ytlite import YtliteError

_PLAYLIST_ITEM_RX = re.compile(r"^/api/portal/playlists/([^/]+)$")
_PLAYLIST_ITEMS_RX = re.compile(r"^/api/portal/playlists/([^/]+)/items$")
_PLAYLIST_REORDER_RX = re.compile(r"^/api/portal/playlists/([^/]+)/items/reorder$")
_PLAYLIST_ITEM_DEL_RX = re.compile(r"^/api/portal/playlists/([^/]+)/items/([^/]+)$")
_PLAYLIST_IMPORT_RX = re.compile(r"^/api/portal/playlists/([^/]+)/import$")
_MEDIA_PREVIEW_RX = re.compile(r"^/api/portal/media/preview/([A-Za-z0-9_-]{6,32})(?:\.m4a)?$")
_PLAYBACK_ROOT_RX = re.compile(r"^/api/portal/devices/([^/]+)/playback$")
_PLAYBACK_ACT_RX = re.compile(
    r"^/api/portal/devices/([^/]+)/playback/(events|play|next|prev|pause|resume|stop|jump|mode|queue|set-alarm)$"
)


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
    base = mq.snapshot(devid, hydrate=True) if mq is not None else (router.runtime.playlists.get_playback_state(devid, user_id=user_id) or {"devid": devid, "play_state": "stopped", "tracks": []})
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
            import os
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


def _handle_playlist_routes(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    store = router.runtime.playlists

    if path == "/api/portal/playlists":
        if method == "GET":
            return json_resp_fn(200, {"ok": True, "playlists": store.list_playlists(ctx.user_id)})
        if method == "POST":
            p = parse_json_fn(body, headers, required=True)
            pl = store.create_playlist(
                ctx.user_id,
                name=str(p.get("name") or ""),
                alias=str(p.get("alias") or ""),
                description=str(p.get("description") or ""),
                source_url=str(p.get("source_url") or ""),
                pinned=bool(p.get("pinned", False)),
            )
            if isinstance(p.get("items"), list) and p["items"]:
                add_res = store.add_items(ctx.user_id, pl["playlist_id"], [_parse_track(x) for x in p["items"]])
                pl = store.get_playlist(ctx.user_id, pl["playlist_id"])
                return json_resp_fn(201, {"ok": True, "playlist": pl, "added_count": add_res["added_count"]})
            return json_resp_fn(201, {"ok": True, "playlist": pl})

    if m := _PLAYLIST_REORDER_RX.match(path):
        pid = urllib.parse.unquote(m.group(1))
        if method in ("POST", "PATCH", "PUT"):
            p = parse_json_fn(body, headers, required=True)
            raw_ids = p.get("ordered_item_ids")
            if not isinstance(raw_ids, list):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "ordered_item_ids must be an array")
            items = store.reorder_items(ctx.user_id, pid, raw_ids)
            return json_resp_fn(200, {"ok": True, "playlist_id": pid, "items": items})

    if m := _PLAYLIST_IMPORT_RX.match(path):
        pid = urllib.parse.unquote(m.group(1))
        if method == "POST":
            _require_entitled(ctx)
            router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
            p = parse_json_fn(body, headers, required=True)
            src = str(p.get("source") or p.get("url") or p.get("text") or "").strip()
            ing = _run_ingest(router, ctx.user_id, src, max_items=p.get("max_items"))
            tracks = [MediaTrack.from_dict(t) for t in ing["tracks"]]
            added = store.add_items(ctx.user_id, pid, tracks) if tracks else {"playlist_id": pid, "added_count": 0, "skipped_duplicates": 0, "items": store.get_playlist(ctx.user_id, pid)["items"]}
            return json_resp_fn(200, {"ok": True, "import": ing, **added})

    if m := _PLAYLIST_ITEMS_RX.match(path):
        pid = urllib.parse.unquote(m.group(1))
        if method == "POST":
            p = parse_json_fn(body, headers, required=True)
            if isinstance(p.get("items"), list):
                tracks = [_parse_track(x) for x in p["items"]]
            elif p.get("source"):
                _require_entitled(ctx)
                ing = _run_ingest(router, ctx.user_id, str(p["source"]))
                tracks = [MediaTrack.from_dict(t) for t in ing["tracks"]]
            elif p.get("video_id") or p.get("videoId"):
                tracks = [_parse_track(p)]
            else:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "items, source, or video_id required")
            res = store.add_items(ctx.user_id, pid, tracks, deduplicate=bool(p.get("deduplicate", True)))
            res["existing_video_ids"] = list(dict.fromkeys(str(it.get("video_id") or "") for it in (res.get("items") or []) if it.get("video_id")))
            return json_resp_fn(201, {"ok": True, **res})

    if m := _PLAYLIST_ITEM_DEL_RX.match(path):
        pid, iid = urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2))
        if method == "DELETE":
            items = store.remove_item(ctx.user_id, pid, iid)
            return json_resp_fn(200, {"ok": True, "playlist_id": pid, "items": items})

    if m := _PLAYLIST_ITEM_RX.match(path):
        pid = urllib.parse.unquote(m.group(1))
        if method == "GET":
            pl = dict(store.get_playlist(ctx.user_id, pid))
            pl["existing_video_ids"] = list(dict.fromkeys(str(it.get("video_id") or "") for it in (pl.get("items") or []) if it.get("video_id")))
            return json_resp_fn(200, {"ok": True, "playlist": pl})
        if method in ("PATCH", "PUT"):
            p = parse_json_fn(body, headers, required=True)
            pl = store.update_playlist(
                ctx.user_id,
                pid,
                name=p.get("name"),
                alias=p.get("alias"),
                description=p.get("description"),
                source_url=p.get("source_url"),
                pinned=p.get("pinned"),
            )
            return json_resp_fn(200, {"ok": True, "playlist": pl})
        if method == "DELETE":
            store.delete_playlist(ctx.user_id, pid)
            return json_resp_fn(200, {"ok": True, "deleted": True, "playlist_id": pid})

    if path == "/api/portal/media/import" and method == "POST":
        _require_entitled(ctx)
        router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
        p = parse_json_fn(body, headers, required=True)
        src = str(p.get("source") or p.get("url") or p.get("text") or "").strip()
        ing = _run_ingest(router, ctx.user_id, src, max_items=p.get("max_items"))
        out: dict[str, Any] = {"ok": True, **ing}
        target_pid = str(p.get("playlist_id") or "").strip()
        if not target_pid and p.get("create_playlist_name"):
            created = store.create_playlist(ctx.user_id, name=str(p["create_playlist_name"]), source_url=src[:512])
            target_pid = created["playlist_id"]
        if target_pid and ing["tracks"]:
            add_res = store.add_items(ctx.user_id, target_pid, [MediaTrack.from_dict(t) for t in ing["tracks"]])
            out["playlist"] = store.get_playlist(ctx.user_id, target_pid)
            out["added_count"] = add_res["added_count"]
        return json_resp_fn(200, out)

    if path == "/api/portal/media/search" and method == "POST":
        _require_entitled(ctx)
        router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
        p = parse_json_fn(body, headers, required=True)
        clean_q = str(p.get("query") or "").strip()
        if not clean_q or len(clean_q) > 100:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "搜尋關鍵字需介於 1 到 100 字元之間")
        yt_client = getattr(router.runtime, "ytlite_client", None)
        if yt_client is None or not hasattr(yt_client, "search"):
            raise PortalError("YTLITE_UNAVAILABLE", "目前未啟用 YouTube 搜尋服務", http_status=503)
        try:
            lim = max(1, min(20, int(p.get("limit") or 10)))
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer") from exc
        try:
            hits = yt_client.search(clean_q, limit=lim)
        except YtliteError as exc:
            st = exc.http_status if isinstance(getattr(exc, "http_status", None), int) and 400 <= exc.http_status < 600 else 502
            raise PortalError(f"YT_{exc.code.upper()}", exc.message, http_status=st) from exc
        return json_resp_fn(200, {"ok": True, "query": clean_q, "results": [h.to_dict() if hasattr(h, "to_dict") else dict(h) for h in hits]})

    if path == "/api/portal/media/history" and method == "GET":
        try:
            lim = int((qparams.get("limit") or ["50"])[0])
            off = int((qparams.get("offset") or ["0"])[0])
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit and offset must be integers") from exc
        return json_resp_fn(200, {"ok": True, "items": store.list_history(ctx.user_id, limit=lim, offset=off)})

    if path == "/api/portal/media/cache/status" and method == "GET":
        return json_resp_fn(200, router.runtime.get_media_cache_status())

    if path == "/api/portal/media/cache/pin" and method == "POST":
        _require_entitled(ctx)
        p = parse_json_fn(body, headers, required=True)
        raw_dur = p.get("duration_sec")
        try:
            dur = int(raw_dur) if raw_dur is not None else None
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "duration_sec must be an integer") from exc
        try:
            res = router.runtime.pin_media_cache_item(
                str(p.get("video_id") or p.get("videoId") or ""),
                title=str(p["title"]).strip() if p.get("title") is not None else None,
                channel_title=str(p["channel_title"]).strip() if p.get("channel_title") is not None else None,
                duration_sec=dur,
            )
        except SharedStoreError as exc:
            raise PortalValidationError(exc.code, exc.message) from exc
        return json_resp_fn(200, res)

    if (m := _MEDIA_PREVIEW_RX.match(path)) and method == "GET":
        return _handle_preview_stream(router, ctx, m.group(1), headers)

    return None


def _handle_playback_routes(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    if m := _PLAYBACK_ROOT_RX.match(path):
        devid = urllib.parse.unquote(m.group(1))
        if method == "GET":
            return json_resp_fn(200, {"ok": True, "devid": devid, "playback": _playback_snapshot(router, user_id=ctx.user_id, devid=devid)})

    m = _PLAYBACK_ACT_RX.match(path)
    if not m:
        return None
    devid, action = urllib.parse.unquote(m.group(1)), m.group(2)
    router.runtime.db.assert_device_owner(devid, ctx.user_id)
    mq = getattr(router.runtime, "media_queue", None)
    store = router.runtime.playlists

    if action == "events" and method == "GET":
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid)
        payload = json.dumps({"type": "snapshot", "devid": devid, "playback": snap}, ensure_ascii=False)
        sse_body = f"retry: 3000\nevent: snapshot\ndata: {payload}\n\n".encode("utf-8")
        return PortalHttpResponse(
            status=200,
            body=sse_body,
            content_type="text/event-stream; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    _require_entitled(ctx)
    if mq is None:
        raise PortalError("MEDIA_QUEUE_UNAVAILABLE", "播放佇列服務尚未啟用", http_status=503)

    if action == "play" and method == "POST":
        p = parse_json_fn(body, headers, required=False)
        target = str(p.get("target") or "speaker").strip().lower()
        mode = p.get("play_mode")
        idx = int(p.get("index") or 0)
        if pid := str(p.get("playlist_id") or "").strip():
            pl = store.get_playlist(ctx.user_id, pid)
            tracks = [MediaTrack.from_dict({"video_id": it["video_id"], "title": it["title"], "author": it.get("channel_title") or "", "length_seconds": it.get("duration_sec") or 0, "thumbnail": it.get("thumb_url") or ""}) for it in pl["items"]]
            if not tracks:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "播放清單內尚無歌曲")
            tr, _tok, has_next = mq.set_queue(devid, tracks, playlist_id=pid, playlist_title=pl["name"], play_mode=mode, current_index=idx, play_state="playing")
        elif isinstance(p.get("tracks"), list) and p["tracks"]:
            tracks = [_parse_track(x) for x in p["tracks"]]
            tr, _tok, has_next = mq.set_queue(devid, tracks, playlist_title=str(p.get("playlist_title") or ""), play_mode=mode, current_index=idx, play_state="playing")
        elif p.get("video_id") or p.get("videoId"):
            tr, _tok, has_next = mq.set_queue(devid, [_parse_track(p)], play_mode=mode, current_index=0, play_state="playing")
        else:
            cur = mq.current_track(devid)
            if cur is None:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "目前無播放佇列")
            tr, _tok, has_next = cur
            mq.set_play_state(devid, "playing")
        src_kind = "browser" if target == "browser" else "speaker"
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source=src_kind)
        push_res = {"pushed": False, "reason": "browser_target"} if target == "browser" else _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        return json_resp_fn(200, {"ok": True, "devid": devid, "track": tr.to_dict(), "preview_url": f"/api/portal/media/preview/{tr.video_id}.m4a", "mqtt_push": push_res, "playback": mq.snapshot(devid, hydrate=False)})

    if action in ("next", "prev") and method == "POST":
        stepped = mq.next_track(devid) if action == "next" else mq.prev_track(devid)
        if stepped is None:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "已是佇列底端或尚無播放佇列")
        tr, _tok, has_next = stepped
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
        push_res = _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        return json_resp_fn(200, {"ok": True, "devid": devid, "track": tr.to_dict(), "mqtt_push": push_res, "playback": mq.snapshot(devid, hydrate=False)})

    if action in ("pause", "resume", "stop") and method == "POST":
        st = "paused" if action == "pause" else ("playing" if action == "resume" else "stopped")
        snap = mq.set_play_state(devid, st)
        push_res = _push_speaker_inv(router.runtime, devid=devid, command="play" if action == "resume" else "pause")
        return json_resp_fn(200, {"ok": True, "devid": devid, "mqtt_push": push_res, "playback": snap})

    if action == "jump" and method == "POST":
        p = parse_json_fn(body, headers, required=True)
        try:
            tr, _tok, has_next = mq.jump_to(devid, int(p.get("index")))
        except (TypeError, ValueError, IndexError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
        push_res = _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        return json_resp_fn(200, {"ok": True, "devid": devid, "track": tr.to_dict(), "mqtt_push": push_res, "playback": mq.snapshot(devid, hydrate=False)})

    if action == "mode" and method in ("POST", "PATCH"):
        p = parse_json_fn(body, headers, required=True)
        try:
            snap = router.runtime.set_device_play_mode(devid, str(p.get("play_mode") or ""))
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        return json_resp_fn(200, {"ok": True, "devid": devid, "playback": snap})

    if action == "queue" and method == "POST":
        p = parse_json_fn(body, headers, required=True)
        op = str(p.get("action") or "").strip().lower()
        try:
            if op == "insert_next":
                snap = mq.insert_next(devid, [_parse_track(x) for x in (p.get("tracks") or [p])])
            elif op == "append":
                snap = mq.append(devid, [_parse_track(x) for x in (p.get("tracks") or [p])])
            elif op == "reorder":
                snap = mq.reorder(devid, int(p["from_index"]), int(p["to_index"]))
            elif op == "remove":
                snap = mq.remove(devid, int(p["index"]))
            else:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported queue action {op!r}")
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        return json_resp_fn(200, {"ok": True, "devid": devid, "playback": snap})

    if action == "set-alarm" and method == "POST":
        p = parse_json_fn(body, headers, required=True)
        alarm = router.runtime.box_controls.set_alarm_ringtone_from_track(ctx.user_id, devid, p)
        push_res = try_push_alarm(router.runtime, user_id=ctx.user_id, devid=devid, op="modify_alarm" if p.get("alarm_id") else "set_alarm", alarm=alarm)
        return json_resp_fn(200, {"ok": True, "devid": devid, "alarm": alarm, "mqtt_push": push_res})

    return None


def handle_playlist_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[..., Any],
) -> Any | None:
    """Dispatch /api/portal/playlists/*, /api/portal/media/(import|search|history|preview), and /playback/*."""
    if path == "/api/portal/playlists" or path.startswith("/api/portal/playlists/") or path in (
        "/api/portal/media/import",
        "/api/portal/media/search",
        "/api/portal/media/history",
        "/api/portal/media/cache/status",
        "/api/portal/media/cache/pin",
    ) or path.startswith("/api/portal/media/preview/"):
        return _handle_playlist_routes(
            router, ctx, method, path, qparams, body, headers,
            parse_json_fn=parse_json_fn, json_resp_fn=json_resp_fn,
        )
    if path.startswith("/api/portal/devices/") and "/playback" in path:
        return _handle_playback_routes(
            router, ctx, method, path, body, headers,
            parse_json_fn=parse_json_fn, json_resp_fn=json_resp_fn,
        )
    return None
