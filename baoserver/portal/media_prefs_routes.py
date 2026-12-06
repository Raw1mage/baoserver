"""User-scoped SSR page and REST endpoints for /portal/media & /api/portal/media/* (A2)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs import CHANNEL_ID_RX, validate_uc_channel_id
from baoserver.portal.sessions import SessionContext
from baoserver.portal.views_pages import device_select_html, render_media_body_html
from baoserver.portal.views_shell import _esc
from baoserver.portal.ytlite_routes import require_ytlite_entitled
from baoserver.providers.media.ytlite import YtliteError

_CH_ITEM_RX = re.compile(r"^/api/portal/media/channels/([^/]+)$")
_CH_PREVIEW_RX = re.compile(r"^/api/portal/media/channels/([^/]+)/preview$")
_TOPIC_ITEM_RX = re.compile(r"^/api/portal/media/topics/([^/]+)$")
_BLOCK_ITEM_RX = re.compile(r"^/api/portal/media/blocks/([^/]+)$")


def handle_media_page(
    router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[..., Any],
    query_params: dict[str, list[str]] | None = None,
) -> Any:
    """Render authenticated user's /portal/media SSR page."""
    devices = [d.to_dict() for d in router.runtime.telemetry.list_devices_dashboard(user_id=ctx.user_id)]
    requested_devid = ((query_params or {}).get("devid") or [""])[0].strip()
    selected = requested_devid if any(d["devid"] == requested_devid for d in devices) else (
        devices[0]["devid"] if devices else ""
    )
    select_html = device_select_html(
        select_id="studio-device-select",
        devices=devices,
        selected_devid=selected,
    )
    raw_sec = ((query_params or {}).get("section") or ["playlists"])[0].strip().lower()
    active_section = raw_sec if raw_sec in ("playlists", "discover", "play-history", "prefs") else "playlists"
    nav_map = {
        "playlists": "media",
        "discover": "media_discover",
        "play-history": "media_history",
        "prefs": "media_prefs",
    }
    return html_resp_fn(
        200,
        render_shell_fn(
            title="Playback Studio · 小豹音箱管理",
            page="media",
            body_html=render_media_body_html(ctx, select_html=select_html, active_section=active_section),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav=nav_map[active_section],
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        ),
    )


def _track_to_dict(tr: Any) -> dict[str, Any]:
    return {
        "video_id": tr.video_id,
        "title": tr.title,
        "author": tr.author,
        "author_id": tr.author_id,
        "length_seconds": tr.length_seconds,
        "thumbnail": tr.thumbnail,
    }


def _resolve_and_optionally_preview(router: Any, raw_input: str, *, with_preview: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    client = router.runtime.ytlite_client
    clean_raw = str(raw_input or "").strip()
    if not clean_raw:
        raise PortalValidationError("PORTAL_INVALID_INPUT", "channel input is required")

    resolved_ch: dict[str, Any]
    if client is not None and hasattr(client, "resolve_channel"):
        try:
            rc = client.resolve_channel(clean_raw)
            resolved_ch = {
                "channel_id": rc.channel_id,
                "channel_handle": rc.channel_handle,
                "title": rc.title,
            }
        except YtliteError as exc:
            http_st = exc.http_status or 502
            if http_st == 400:
                raise PortalValidationError("PORTAL_INVALID_INPUT", exc.message) from exc
            raise PortalValidationError(f"RSS_{exc.code.upper()}", exc.message) from exc
    else:
        cid = validate_uc_channel_id(clean_raw)
        resolved_ch = {"channel_id": cid, "channel_handle": "", "title": cid}

    videos: list[dict[str, Any]] = []
    if with_preview and client is not None and hasattr(client, "fetch_channel_videos"):
        try:
            tracks = client.fetch_channel_videos(resolved_ch["channel_id"], limit=15)
            videos = [_track_to_dict(t) for t in tracks]
        except YtliteError:
            videos = []
    return resolved_ch, videos


def handle_media_api(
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
    """Handle /api/portal/media/* tenant-isolated API routes."""
    del qparams
    if not (path == "/api/portal/media" or path.startswith("/api/portal/media/")):
        return None

    store = router.runtime.media_prefs

    if path == "/api/portal/media/preferences" and method == "GET":
        prefs = store.list_preferences(ctx.user_id)
        return json_resp_fn(200, {"ok": True, **prefs})

    if path == "/api/portal/media/channels/search" and method == "POST":
        require_ytlite_entitled(ctx)
        router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
        payload = parse_json_fn(body, headers, required=True)
        raw_query = payload.get("query")
        clean_q = str(raw_query if raw_query is not None else "").strip()
        if not clean_q or len(clean_q) > 100:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "搜尋關鍵字需介於 1 到 100 字元之間")
        raw_limit = payload.get("limit", 6)
        if isinstance(raw_limit, bool):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer")
        try:
            eff_limit = max(1, min(10, int(raw_limit)))
        except (TypeError, ValueError) as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer") from exc

        client = router.runtime.ytlite_client
        if client is None or not hasattr(client, "search_channels"):
            raise PortalError("RSS_SEARCH_UNAVAILABLE", "目前未啟用 YouTube 頻道搜尋服務", http_status=503)
        try:
            hits = client.search_channels(clean_q, limit=eff_limit)
        except YtliteError as exc:
            http_st = exc.http_status or 502
            if http_st == 400:
                raise PortalValidationError("PORTAL_INVALID_INPUT", exc.message) from exc
            raise PortalError(f"RSS_{exc.code.upper()}", exc.message, http_status=http_st) from exc
        return json_resp_fn(
            200,
            {
                "ok": True,
                "query": clean_q,
                "results": [item.to_dict() if hasattr(item, "to_dict") else dict(item) for item in hits],
            },
        )

    if path == "/api/portal/media/channels/resolve" and method == "POST":
        require_ytlite_entitled(ctx)
        router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
        payload = parse_json_fn(body, headers, required=True)
        raw_input = str(payload.get("input") or payload.get("channel_id") or "").strip()
        with_preview = bool(payload.get("preview", True))
        resolved_ch, videos = _resolve_and_optionally_preview(router, raw_input, with_preview=with_preview)
        saved_item = None
        if bool(payload.get("save", False)):
            saved_item = store.add_channel(
                ctx.user_id,
                channel_id=resolved_ch["channel_id"],
                channel_handle=resolved_ch.get("channel_handle") or "",
                title=str(payload.get("title") or resolved_ch["title"]),
                alias=str(payload.get("alias") or ""),
                pinned=bool(payload.get("pinned", False)),
            )
        return json_resp_fn(
            201 if saved_item is not None else 200,
            {
                "ok": True,
                "channel": saved_item or resolved_ch,
                "videos": videos,
            },
        )

    if path == "/api/portal/media/channels" and method == "POST":
        payload = parse_json_fn(body, headers, required=True)
        cid_raw = str(payload.get("channel_id") or "").strip()
        title_raw = str(payload.get("title") or "").strip()
        handle_raw = str(payload.get("channel_handle") or "").strip()
        if not cid_raw or not CHANNEL_ID_RX.fullmatch(cid_raw):
            raw_in = str(payload.get("input") or "").strip()
            if cid_raw and not raw_in:
                validate_uc_channel_id(cid_raw)
            if not raw_in:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "channel_id or input required")
            router.media_resolve_limiter.consume(f"media-resolve:{ctx.user_id}")
            resolved_ch, _ = _resolve_and_optionally_preview(router, raw_in, with_preview=False)
            cid_raw = resolved_ch["channel_id"]
            if not title_raw:
                title_raw = resolved_ch["title"]
            if not handle_raw:
                handle_raw = resolved_ch.get("channel_handle") or ""
        saved = store.add_channel(
            ctx.user_id,
            channel_id=cid_raw,
            channel_handle=handle_raw,
            title=title_raw or cid_raw,
            alias=str(payload.get("alias") or ""),
            pinned=bool(payload.get("pinned", False)),
        )
        return json_resp_fn(201, {"ok": True, "channel": saved})

    m_prev = _CH_PREVIEW_RX.match(path)
    if m_prev and method == "GET":
        require_ytlite_entitled(ctx)
        row_id = urllib.parse.unquote(m_prev.group(1))
        ch = store.get_channel(ctx.user_id, row_id)
        client = router.runtime.ytlite_client
        videos: list[dict[str, Any]] = []
        if client is not None and hasattr(client, "fetch_channel_videos"):
            try:
                videos = [_track_to_dict(t) for t in client.fetch_channel_videos(ch["channel_id"], limit=15)]
            except YtliteError as exc:
                raise PortalValidationError(f"RSS_{exc.code.upper()}", exc.message) from exc
        return json_resp_fn(200, {"ok": True, "channel": ch, "videos": videos})

    m_ch = _CH_ITEM_RX.match(path)
    if m_ch:
        row_id = urllib.parse.unquote(m_ch.group(1))
        if method == "PATCH":
            payload = parse_json_fn(body, headers, required=True)
            if "pinned" not in payload:
                raise PortalValidationError("PORTAL_INVALID_INPUT", "pinned flag required")
            updated = store.set_channel_pinned(ctx.user_id, row_id, pinned=payload["pinned"])
            return json_resp_fn(200, {"ok": True, "channel": updated})
        if method == "DELETE":
            store.delete_channel(ctx.user_id, row_id)
            return json_resp_fn(200, {"ok": True, "deleted": True, "id": row_id})

    if path == "/api/portal/media/topics" and method == "POST":
        payload = parse_json_fn(body, headers, required=True)
        saved = store.add_topic(
            ctx.user_id,
            topic_name=payload.get("topic_name", ""),
            query_text=payload.get("query_text", ""),
            skip_live=payload.get("skip_live", True),
            min_duration_s=payload.get("min_duration_s", 0),
            max_duration_s=payload.get("max_duration_s", 0),
            pinned=payload.get("pinned", False),
        )
        return json_resp_fn(201, {"ok": True, "topic": saved})

    m_tp = _TOPIC_ITEM_RX.match(path)
    if m_tp:
        row_id = urllib.parse.unquote(m_tp.group(1))
        if method == "PATCH":
            payload = parse_json_fn(body, headers, required=True)
            allowed_keys = {"topic_name", "query_text", "skip_live", "min_duration_s", "max_duration_s", "pinned"}
            if not any(k in payload for k in allowed_keys):
                raise PortalValidationError("PORTAL_INVALID_INPUT", "at least one topic field must be provided")
            patch_kwargs: dict[str, Any] = {}
            for k in allowed_keys:
                if k in payload:
                    if payload[k] is None:
                        raise PortalValidationError("PORTAL_INVALID_INPUT", f"{k} cannot be null")
                    patch_kwargs[k] = payload[k]
            updated = store.update_topic(ctx.user_id, row_id, **patch_kwargs)
            return json_resp_fn(200, {"ok": True, "topic": updated})
        if method == "DELETE":
            store.delete_topic(ctx.user_id, row_id)
            return json_resp_fn(200, {"ok": True, "deleted": True, "id": row_id})

    if path == "/api/portal/media/blocks" and method == "POST":
        payload = parse_json_fn(body, headers, required=True)
        saved = store.add_block(
            ctx.user_id,
            block_type=payload.get("block_type", ""),
            pattern=payload.get("pattern", ""),
            label=payload.get("label", ""),
        )
        return json_resp_fn(201, {"ok": True, "block": saved})

    m_bl = _BLOCK_ITEM_RX.match(path)
    if m_bl and method == "DELETE":
        row_id = urllib.parse.unquote(m_bl.group(1))
        store.delete_block(ctx.user_id, row_id)
        return json_resp_fn(200, {"ok": True, "deleted": True, "id": row_id})

    raise PortalNotFoundError("PORTAL_NOT_FOUND", "endpoint not found")
