"""Portal SSR page, owner admin APIs, and entitled user discovery APIs for ytlite (A1, A3)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalError, PortalForbiddenError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs import CHANNEL_ID_RX
from baoserver.portal.playlist_helpers import _handle_preview_stream
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_pages import render_ytlite_body_html
from baoserver.providers.media.ytlite import YtliteError
from baoserver.providers.media.ytlite_dedup import dedup_playlists, dedup_tracks

_YTLITE_QUEUE_CLEAR_RX = re.compile(r"^/api/portal/admin/ytlite/queues/([^/]+)/clear$")
_YTLITE_CHANNEL_RX = re.compile(r"^/api/portal/ytlite/channel/([^/]+)$")
_YTLITE_PLAYLIST_RX = re.compile(r"^/api/portal/ytlite/playlist/([^/]+)$")
_YTLITE_PREVIEW_RX = re.compile(r"^/api/portal/ytlite/preview/([^/]+?)(?:\.m4a)?$")
_PREVIEW_VID_RX = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def require_owner(ctx: SessionContext) -> None:
    """Enforce owner-only RBAC before touching configuration, encrypted keys, or upstream probes."""
    if (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for ytlite admin")


def require_ytlite_entitled(ctx: SessionContext) -> None:
    """Allow owners and entitled family members; deny disabled/non-entitled accounts fail-closed."""
    if not ctx.ytlite_entitled and (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("YTLITE_PERMISSION_DENIED", "您的帳號尚未開啟 YouTube 播放權限")


def _translate_ytlite_err(exc: YtliteError) -> PortalError:
    raw_st = getattr(exc, "http_status", None)
    st = raw_st if isinstance(raw_st, int) and 400 <= raw_st < 600 else 502
    code = f"YT_{exc.code.upper()}" if not exc.code.upper().startswith("YT") else exc.code.upper()
    if exc.code == "invalid_input" or st == 400:
        return PortalValidationError("PORTAL_INVALID_INPUT", exc.message)
    return PortalError(code, exc.message, http_status=st)


def _playlist_video_ids(router: Any, user_id: str, playlist_id: str) -> set[str]:
    pid = (playlist_id or "").strip()
    if not pid:
        return set()
    pl = router.runtime.playlists.get_playlist(user_id, pid)
    return {str(it.get("video_id") or "").strip() for it in (pl.get("items") or []) if it.get("video_id")}


def _annotate_tracks(tracks: list[Any], existing_ids: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tr in tracks or []:
        d = tr.to_dict() if hasattr(tr, "to_dict") else dict(tr)
        d["length_seconds"] = int(d.get("length_seconds") or 0)
        d["already_in_playlist"] = str(d.get("video_id") or "") in existing_ids
        out.append(d)
    return out


def _require_bridge(router: Any) -> Any:
    bridge = getattr(router.runtime, "ytlite_bridge", None)
    if bridge is None:
        raise PortalError("YTLITE_CORE_UNAVAILABLE", "ytlite_core bridge is not initialized", http_status=503)
    return bridge


def _handle_discovery_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[[int, dict[str, Any]], Any],
) -> Any | None:
    require_ytlite_entitled(ctx)
    if (m := _YTLITE_PREVIEW_RX.match(path)) and method in ("GET", "HEAD"):
        vid = urllib.parse.unquote(m.group(1)).strip()
        if not _PREVIEW_VID_RX.fullmatch(vid):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "video_id 格式不正確，無法串流試聽")
        return _handle_preview_stream(router, ctx, vid, headers, method=method)

    bridge = _require_bridge(router)
    limiter = getattr(router, "media_resolve_limiter", None)

    if path == "/api/portal/ytlite/search" and method == "GET":
        q = str((qparams.get("q") or [""])[0] or "").strip()
        if not q or len(q) > 120:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "搜尋關鍵字需介於 1 到 120 字元之間")
        include_pls = str((qparams.get("include_playlists") or [""])[0] or "").strip().lower() in ("1", "true", "yes")
        try:
            page = max(1, int((qparams.get("page") or ["1"])[0]))
            limit = max(1, min(30, int((qparams.get("limit") or ["20"])[0])))
            pl_limit = max(0, min(12, int((qparams.get("playlist_limit") or ["6"])[0])))
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "page, limit, and playlist_limit must be integers") from exc
        if limiter is not None:
            limiter.consume(f"ytlite-disc:{ctx.user_id}")
        target_pid = str((qparams.get("playlist_id") or [""])[0] or "").strip()
        existing = _playlist_video_ids(router, ctx.user_id, target_pid)
        try:
            if include_pls:
                res = bridge.search_catalog(
                    user_id=ctx.user_id, query=q, page=page, limit=limit, playlist_limit=pl_limit,
                )
            else:
                res = bridge.search_videos(user_id=ctx.user_id, query=q, page=page, limit=limit)
        except YtliteError as exc:
            raise _translate_ytlite_err(exc) from exc
        return json_resp_fn(200, {
            "ok": True,
            "query": res["query"],
            "page": res["page"],
            "has_more": bool(res["has_more"]),
            "tracks": dedup_tracks(_annotate_tracks(res["tracks"], existing)),
            "playlists": dedup_playlists(list(res.get("playlists") or [])) if include_pls else [],
            "source": res.get("source", "ytlite_core"),
        })

    if path == "/api/portal/ytlite/resolve" and method == "POST":
        if limiter is not None:
            limiter.consume(f"ytlite-disc:{ctx.user_id}")
        payload = parse_json_fn(body, headers, required=True)
        url = str(payload.get("url") or payload.get("source") or "").strip()
        if not url:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "url is required")
        target_pid = str(payload.get("playlist_id") or "").strip()
        existing = _playlist_video_ids(router, ctx.user_id, target_pid)
        try:
            res = bridge.resolve_url(user_id=ctx.user_id, url=url)
        except YtliteError as exc:
            raise _translate_ytlite_err(exc) from exc
        return json_resp_fn(200, {
            "ok": True, "kind": res["kind"], "source_id": res["source_id"], "title": res["title"],
            "tracks": _annotate_tracks(res.get("tracks") or [], existing),
            "playlists": list(res.get("playlists") or []),
            "source": res.get("source", "ytlite_core"),
        })

    if (m_ch := _YTLITE_CHANNEL_RX.match(path)) and method == "GET":
        if limiter is not None:
            limiter.consume(f"ytlite-disc:{ctx.user_id}")
        cid = urllib.parse.unquote(m_ch.group(1)).strip()
        target_pid = str((qparams.get("playlist_id") or [""])[0] or "").strip()
        existing = _playlist_video_ids(router, ctx.user_id, target_pid)
        try:
            det = bridge.get_channel_details(user_id=ctx.user_id, channel_id_or_handle=cid)
            pls = bridge.get_channel_playlists(user_id=ctx.user_id, channel_id_or_handle=cid)
        except YtliteError as exc:
            raise _translate_ytlite_err(exc) from exc
        return json_resp_fn(200, {
            "ok": True, "channel_id": det["channel_id"], "title": det["title"],
            "handle": det.get("handle"), "avatar": det.get("avatar", ""),
            "tracks": _annotate_tracks(det.get("tracks") or [], existing), "playlists": pls,
        })

    if (m_pl := _YTLITE_PLAYLIST_RX.match(path)) and method == "GET":
        if limiter is not None:
            limiter.consume(f"ytlite-disc:{ctx.user_id}")
        pid = urllib.parse.unquote(m_pl.group(1)).strip()
        target_pid = str((qparams.get("target_playlist_id") or qparams.get("playlist_id") or [""])[0] or "").strip()
        try:
            page = max(1, int((qparams.get("page") or ["1"])[0]))
            raw_cap = (qparams.get("max_tracks") or [None])[0]
            max_tracks = max(1, min(200, int(raw_cap))) if raw_cap not in (None, "") else None
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "page and max_tracks must be integers") from exc
        existing = _playlist_video_ids(router, ctx.user_id, target_pid)
        try:
            det = bridge.get_playlist_details(
                user_id=ctx.user_id, playlist_id=pid, page=page, max_tracks=max_tracks,
            )
        except YtliteError as exc:
            raise _translate_ytlite_err(exc) from exc
        seen_vids: set[str] = set()
        deduped_raw = []
        for tr in det.get("tracks") or []:
            vid = str((tr.get("video_id") if isinstance(tr, dict) else getattr(tr, "video_id", "")) or "").strip()
            if vid and vid in seen_vids:
                continue
            if vid:
                seen_vids.add(vid)
            deduped_raw.append(tr)
        tracks = _annotate_tracks(deduped_raw, existing)
        return json_resp_fn(200, {
            "ok": True,
            "playlist_id": det["playlist_id"],
            "title": det["title"],
            "author": det.get("author", ""),
            "video_count": int(det.get("video_count") or len(tracks)),
            "page": int(det.get("page") or page),
            "tracks": tracks,
        })

    raise PortalNotFoundError("PORTAL_NOT_FOUND", "ytlite discovery endpoint not found")


def handle_ytlite_page(
    _router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[[int, str], Any],
) -> Any:
    """Serve /portal/ytlite SSR admin page strictly for owner accounts."""
    require_owner(ctx)
    return html_resp_fn(
        200,
        render_shell_fn(
            title="媒體引擎參數與金鑰 · 小豹音箱管理",
            page="ytlite",
            body_html=render_ytlite_body_html(),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="ytlite",
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        ),
    )


def handle_ytlite_api(
    router: Any,
    ctx: SessionContext,
    method: str,
    path: str,
    qparams: dict[str, list[str]],
    body: bytes,
    headers: Mapping[str, str],
    *,
    parse_json_fn: Callable[..., dict[str, Any]],
    json_resp_fn: Callable[[int, dict[str, Any]], Any],
) -> Any | None:
    """Handle /api/portal/ytlite/* discovery routes and owner-only /api/portal/admin/ytlite/*."""
    if path.startswith("/api/portal/ytlite/"):
        return _handle_discovery_api(
            router, ctx, method, path, qparams, body, headers,
            parse_json_fn=parse_json_fn, json_resp_fn=json_resp_fn,
        )
    if not path.startswith("/api/portal/admin/ytlite"):
        return None
    require_owner(ctx)
    coord, store = router.runtime.ytlite_coordinator, router.runtime.ytlite_store

    if path == "/api/portal/admin/ytlite/config":
        if method == "GET":
            return json_resp_fn(200, {"ok": True, "config": store.resolve().to_dict(), "baseline": store.baseline_dict(), "token_status": store.get_token_status()})
        if method in ("PUT", "PATCH"):
            eff = coord.update_and_reload(actor_user_id=ctx.user_id, payload=parse_json_fn(body, headers, required=True))
            return json_resp_fn(200, {"ok": True, "config": eff.to_dict(), "baseline": store.baseline_dict(), "token_status": store.get_token_status()})
        if method == "DELETE":
            eff = coord.reset_and_reload(actor_user_id=ctx.user_id)
            return json_resp_fn(200, {"ok": True, "reset": True, "config": eff.to_dict(), "baseline": store.baseline_dict(), "token_status": store.get_token_status()})

    if path in ("/api/portal/admin/ytlite/test", "/api/portal/admin/ytlite/probe") and method == "POST":
        payload = parse_json_fn(body, headers, required=False)
        query = str(payload.get("query") or "理財達人秀")
        rss_cid = str(payload.get("rss_channel_id") or "").strip()
        if rss_cid and not CHANNEL_ID_RX.fullmatch(rss_cid):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "rss_channel_id must match UC[A-Za-z0-9_-]{22}")
        res = coord.run_probe(actor_user_id=ctx.user_id, query=query, check_stream=bool(payload.get("check_stream", True)), rss_channel_id=rss_cid)
        return json_resp_fn(200, {**res, "probe": res})

    if path in ("/api/portal/admin/ytlite/status", "/api/portal/admin/ytlite/queues") and method == "GET":
        return json_resp_fn(200, {"ok": True, **coord.get_status()})

    if path == "/api/portal/admin/ytlite/queues/clear" and method == "POST":
        return json_resp_fn(200, {"ok": True, **coord.clear_all_queues(actor_user_id=ctx.user_id)})

    if (m := _YTLITE_QUEUE_CLEAR_RX.match(path)) and method == "POST":
        if not (devid := urllib.parse.unquote(m.group(1)).strip()):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devid must not be empty")
        return json_resp_fn(200, {"ok": True, **coord.clear_device_queue(actor_user_id=ctx.user_id, devid=devid)})

    if path == "/api/portal/admin/ytlite/audit" and method == "GET":
        try:
            limit = int((qparams.get("limit") or ["30"])[0])
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer") from exc
        return json_resp_fn(200, {"ok": True, "items": store.list_audit(limit=limit)})

    raise PortalNotFoundError("PORTAL_NOT_FOUND", "ytlite admin endpoint not found")


__all__ = ["handle_ytlite_api", "handle_ytlite_page", "require_owner", "require_ytlite_entitled"]
