"""User-scoped REST + SSE handlers for Playback Studio playlists and device playback (A61)."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.core.media_models import MediaTrack
from baoserver.core.playback_event_bus import format_sse_snapshot
from baoserver.portal.db import PortalError, PortalValidationError
from baoserver.portal.mqtt_routes import try_push_alarm
from baoserver.portal.playlist_helpers import (
    _handle_preview_stream,
    _parse_track,
    _playback_envelope,
    _playback_snapshot,
    _push_speaker_inv,
    _push_speaker_track,
    _require_entitled,
    _resolve_import_playlist_name,
    _run_ingest,
)
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_shell import PortalHttpResponse, _get_header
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
        raw_sel = p.get("selected_video_ids")
        if isinstance(raw_sel, list) and raw_sel:
            want = {str(x).strip() for x in raw_sel if str(x).strip()}
            ing["tracks"] = [t for t in ing["tracks"] if str(t.get("video_id") or "") in want]
        out: dict[str, Any] = {"ok": True, **ing}
        target_pid = str(p.get("playlist_id") or "").strip()
        if not target_pid and (ing["tracks"] or p.get("create_playlist_name") is not None):
            pl_name = _resolve_import_playlist_name(ing, p.get("create_playlist_name"), src)
            created = store.create_playlist(ctx.user_id, name=pl_name, source_url=src[:512])
            target_pid = created["playlist_id"]
        if target_pid and ing["tracks"]:
            add_res = store.add_items(ctx.user_id, target_pid, [MediaTrack.from_dict(t) for t in ing["tracks"]])
            out["playlist"] = store.get_playlist(ctx.user_id, target_pid)
            out["added_count"] = int(add_res["added_count"])
            out["skipped_duplicates"] = int(ing.get("skipped_duplicates") or 0) + int(add_res.get("skipped_duplicates") or 0)
        elif target_pid:
            out["playlist"] = store.get_playlist(ctx.user_id, target_pid)
            out["added_count"] = 0
            out["skipped_duplicates"] = int(ing.get("skipped_duplicates") or 0)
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

    if (m := _MEDIA_PREVIEW_RX.match(path)) and method in ("GET", "HEAD"):
        return _handle_preview_stream(router, ctx, m.group(1), headers, method=method)

    return None


def _handle_playback_routes(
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
    if m := _PLAYBACK_ROOT_RX.match(path):
        devid = urllib.parse.unquote(m.group(1))
        if method == "GET":
            env = _playback_envelope(router, user_id=ctx.user_id, devid=devid)
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "devid": devid,
                    "server_boot_id": env.get("server_boot_id", ""),
                    "state_seq": env.get("state_seq", 0),
                    "epoch_id": env.get("epoch_id", 0),
                    "playback": env["playback"],
                    "mqtt": env.get("mqtt", {}),
                    "active_nags": env.get("active_nags", []),
                },
            )

    m = _PLAYBACK_ACT_RX.match(path)
    if not m:
        return None
    devid, action = urllib.parse.unquote(m.group(1)), m.group(2)
    router.runtime.db.assert_device_owner(devid, ctx.user_id)
    actor = getattr(router.runtime, "playback_actor", None)
    bus = getattr(router.runtime, "playback_event_bus", None)
    mq = getattr(router.runtime, "media_queue", None)
    store = router.runtime.playlists

    if action == "events" and method == "GET":
        env = _playback_envelope(router, user_id=ctx.user_id, devid=devid)
        once = ((qparams.get("once") or [""])[0]).strip().lower() in ("1", "true", "yes")
        if once or bus is None:
            sse_body = b"retry: 3000\n" + format_sse_snapshot(env, event="snapshot")
            return PortalHttpResponse(
                status=200,
                body=sse_body,
                content_type="text/event-stream; charset=utf-8",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        last_eid = _get_header(headers, "Last-Event-ID") or (qparams.get("last_event_id") or [""])[0].strip() or None
        stream_iter = bus.subscribe(devid, last_event_id=last_eid, initial_snapshot=env)
        return PortalHttpResponse(
            status=200,
            body=b"",
            content_type="text/event-stream; charset=utf-8",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "close"},
            stream=stream_iter,
        )

    _require_entitled(ctx)
    if mq is None and actor is None:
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
            if actor is not None:
                res = actor.set_queue(devid, tracks, playlist_id=pid, playlist_title=pl["name"], play_mode=mode, current_index=idx, play_state="playing", source="portal_play")
                tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
            else:
                tr, _tok, has_next = mq.set_queue(devid, tracks, playlist_id=pid, playlist_title=pl["name"], play_mode=mode, current_index=idx, play_state="playing")
                raw_snap = None
        elif isinstance(p.get("tracks"), list) and p["tracks"]:
            tracks = [_parse_track(x) for x in p["tracks"]]
            if actor is not None:
                res = actor.set_queue(devid, tracks, playlist_title=str(p.get("playlist_title") or ""), play_mode=mode, current_index=idx, play_state="playing", source="portal_play")
                tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
            else:
                tr, _tok, has_next = mq.set_queue(devid, tracks, playlist_title=str(p.get("playlist_title") or ""), play_mode=mode, current_index=idx, play_state="playing")
                raw_snap = None
        elif p.get("video_id") or p.get("videoId"):
            one = [_parse_track(p)]
            if actor is not None:
                res = actor.set_queue(devid, one, play_mode=mode, current_index=0, play_state="playing", source="portal_play")
                tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
            else:
                tr, _tok, has_next = mq.set_queue(devid, one, play_mode=mode, current_index=0, play_state="playing")
                raw_snap = None
        else:
            if actor is not None:
                res = actor.play(devid, play_mode=mode, source="portal_play")
                if not res.committed or res.track is None:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "目前無播放佇列")
                tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
            else:
                cur = mq.current_track(devid)
                if cur is None:
                    raise PortalValidationError("PORTAL_INVALID_INPUT", "目前無播放佇列")
                tr, _tok, has_next = cur
                raw_snap = mq.set_play_state(devid, "playing")
        assert tr is not None
        src_kind = "browser" if target == "browser" else "speaker"
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source=src_kind)
        push_res = {"pushed": False, "reason": "browser_target"} if target == "browser" else _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "track": tr.to_dict(), "preview_url": f"/api/portal/media/preview/{tr.video_id}.m4a", "mqtt_push": push_res, "playback": snap})

    if action in ("next", "prev") and method == "POST":
        if actor is not None:
            res = actor.next_track(devid, source="portal_next") if action == "next" else actor.prev_track(devid, source="portal_prev")
            stepped = (res.track, res.token, res.has_next) if (res.committed and res.track is not None) else None
            raw_snap = res.snapshot if stepped is not None else None
        else:
            stepped = mq.next_track(devid) if action == "next" else mq.prev_track(devid)
            raw_snap = None
        if stepped is None:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "已是佇列底端或尚無播放佇列")
        tr, _tok, has_next = stepped
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
        push_res = _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "track": tr.to_dict(), "mqtt_push": push_res, "playback": snap})

    if action in ("pause", "resume", "stop") and method == "POST":
        if action == "resume":
            pre_snap = actor.get_snapshot(devid, hydrate=True) if actor is not None else mq.snapshot(devid, hydrate=True)
            if str(pre_snap.get("media_state") or "") in ("error", "stopped", "idle") and pre_snap.get("tracks"):
                idx = max(0, int(pre_snap.get("current_index") or 0))
                if actor is not None:
                    res = actor.jump_to(devid, idx, source="portal_resume_reissue")
                    tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
                else:
                    tr, _tok, has_next = mq.jump_to(devid, idx)
                    raw_snap = None
                if tr is not None:
                    store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
                    push_res = _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
                    snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
                    return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "track": tr.to_dict(), "mqtt_push": push_res, "playback": snap})
        if actor is not None:
            raw_snap = actor.pause(devid, source="portal_pause") if action == "pause" else (actor.resume(devid, source="portal_resume") if action == "resume" else actor.stop(devid, source="portal_stop"))
        else:
            st = "paused" if action == "pause" else ("playing" if action == "resume" else "stopped")
            raw_snap = mq.set_play_state(devid, st)
        push_res = _push_speaker_inv(router.runtime, devid=devid, command="play" if action == "resume" else "pause")
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "mqtt_push": push_res, "playback": snap})

    if action == "jump" and method == "POST":
        p = parse_json_fn(body, headers, required=True)
        try:
            idx = int(p.get("index"))
            if actor is not None:
                res = actor.jump_to(devid, idx, source="portal_jump")
                if not res.committed or res.track is None:
                    raise ValueError(res.reason or "invalid jump index")
                tr, has_next, raw_snap = res.track, res.has_next, res.snapshot
            else:
                tr, _tok, has_next = mq.jump_to(devid, idx)
                raw_snap = None
        except (TypeError, ValueError, IndexError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        store.record_history(ctx.user_id, video_id=tr.video_id, title=tr.title, devid=devid, channel_title=tr.author, duration_sec=tr.length_seconds, source="speaker")
        push_res = _push_speaker_track(router.runtime, devid=devid, track=tr, has_next=has_next)
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "track": tr.to_dict(), "mqtt_push": push_res, "playback": snap})

    if action == "mode" and method in ("POST", "PATCH"):
        p = parse_json_fn(body, headers, required=True)
        try:
            raw_snap = router.runtime.set_device_play_mode(devid, str(p.get("play_mode") or ""))
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        return json_resp_fn(200, {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "playback": snap})

    if action == "queue" and method == "POST":
        p = parse_json_fn(body, headers, required=True)
        op = str(p.get("action") or "").strip().lower()
        push_res: dict[str, Any] | None = None
        try:
            if op == "insert_next":
                tracks = [_parse_track(x) for x in (p.get("tracks") or [p])]
                raw_snap = actor.insert_next(devid, tracks, source="portal_queue") if actor is not None else mq.insert_next(devid, tracks)
            elif op == "append":
                tracks = [_parse_track(x) for x in (p.get("tracks") or [p])]
                raw_snap = actor.append(devid, tracks, source="portal_queue") if actor is not None else mq.append(devid, tracks)
            elif op == "reorder":
                fi, ti = int(p["from_index"]), int(p["to_index"])
                raw_snap = actor.reorder(devid, fi, ti, source="portal_queue") if actor is not None else mq.reorder(devid, fi, ti)
            elif op == "remove":
                ri = int(p["index"])
                raw_snap = actor.remove(devid, ri, source="portal_queue") if actor is not None else mq.remove(devid, ri)
            elif op == "clear":
                pre_snap = actor.get_snapshot(devid, hydrate=True) if actor is not None else mq.snapshot(devid, hydrate=True)
                was_active = str(pre_snap.get("media_state") or pre_snap.get("play_state") or "") in ("playing", "interrupted")
                if actor is not None:
                    raw_snap = actor.clear_queue(devid, source="portal_queue")
                else:
                    mq.clear_device(devid)
                    raw_snap = mq.snapshot(devid, hydrate=False)
                if was_active:
                    push_res = _push_speaker_inv(router.runtime, devid=devid, command="pause")
            else:
                raise PortalValidationError("PORTAL_INVALID_INPUT", f"unsupported queue action {op!r}")
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", str(exc)) from exc
        snap = _playback_snapshot(router, user_id=ctx.user_id, devid=devid, base_snap=raw_snap)
        out: dict[str, Any] = {"ok": True, "devid": devid, "server_boot_id": snap.get("server_boot_id", ""), "playback": snap}
        if push_res is not None:
            out["mqtt_push"] = push_res
        return json_resp_fn(200, out)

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
            router, ctx, method, path, qparams, body, headers,
            parse_json_fn=parse_json_fn, json_resp_fn=json_resp_fn,
        )
    return None
