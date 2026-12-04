"""User-scoped SSR page and REST endpoints for /portal/media & /api/portal/media/* (A2)."""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs import CHANNEL_ID_RX, validate_uc_channel_id
from baoserver.portal.sessions import SessionContext
from baoserver.providers.media.ytlite import YtliteError

_CH_ITEM_RX = re.compile(r"^/api/portal/media/channels/([^/]+)$")
_CH_PREVIEW_RX = re.compile(r"^/api/portal/media/channels/([^/]+)/preview$")
_TOPIC_ITEM_RX = re.compile(r"^/api/portal/media/topics/([^/]+)$")
_BLOCK_ITEM_RX = re.compile(r"^/api/portal/media/blocks/([^/]+)$")


def _render_media_body_html(ctx: SessionContext) -> str:
    warn_html = ""
    if not ctx.ytlite_entitled and (ctx.role or "").strip().lower() != "owner":
        warn_html = (
            '<div class="status-banner err">'
            "您的帳號目前尚未開啟 YouTube 語音播放權限，您仍可先編輯喜好清單；若需啟用請聯繫家庭管理員開啟「可使用 YouTube 播放」。"
            "</div>"
        )
    return (
        '<main class="container">'
        f"{warn_html}"
        '<div id="media-status" class="status-banner hidden"></div>'
        '<div class="media-page-head">'
        '<h1>YouTube 與媒體喜好</h1>'
        '<p class="muted">設定常聽頻道、個人喜好主題與略過規則，語音點播時會優先套用。</p>'
        '</div>'
        '<section class="card card-compact">'
        '<div class="device-grid-head">'
        '<h2>常聽 YouTube 頻道</h2>'
        '<div class="actions">'
        '<span class="muted media-head-hint">貼上網址／@名稱，或點右側搜尋</span>'
        '<button type="button" id="mc-open-search-btn" class="btn btn-sm btn-primary">搜尋 YouTube 頻道</button>'
        '</div>'
        '</div>'
        '<form id="media-channel-form" class="media-inline-bar section-gap-sm">'
        '<input id="mc-input" type="text" placeholder="頻道網址或 @名稱（例：@taiwanbar）" aria-label="YouTube 頻道網址或名稱" required>'
        '<input id="mc-alias" class="media-alias-inp" type="text" placeholder="呼叫別名（可選，例：台灣吧）" aria-label="呼叫別名">'
        '<label class="media-inline-check"><input id="mc-pinned" type="checkbox"> 最愛</label>'
        '<button type="button" id="mc-preview-btn" class="btn btn-sm">檢查頻道</button>'
        '<button type="submit" id="mc-add-btn" class="btn btn-sm btn-primary">加入常聽頻道</button>'
        '</form>'
        '<div id="mc-inline-status" class="status-banner hidden section-gap-sm" role="status" aria-live="polite"></div>'
        '<div id="media-channels-list" class="section-gap-sm"></div>'
        '<div id="media-preview-box" class="section-gap-sm hidden"></div>'
        '</section>'
        '<section class="card card-compact">'
        '<div class="device-grid-head">'
        '<h2>個人喜好主題</h2>'
        '<span class="muted alarm-sheet-hint">直接在儲存格修改並離開或按 Enter 即自動儲存；最長秒數 0 代表不限</span>'
        '</div>'
        '<form id="media-topic-form" class="alarm-create-form"></form>'
        '<div id="media-topics-list" class="alarm-sheet-wrap excel-sheet-wrap section-gap-sm">'
        '<table class="alarm-sheet excel-sheet topic-sheet">'
        '<thead><tr>'
        '<th class="col-pin">常用</th>'
        '<th class="col-tname">主題名稱</th>'
        '<th class="col-tquery">搜尋關鍵字</th>'
        '<th class="col-tdur">最短(秒)</th>'
        '<th class="col-tdur">最長(秒)</th>'
        '<th class="col-skip">略過直播</th>'
        '<th class="col-act">操作</th>'
        '</tr></thead>'
        '<tbody id="media-topics-tbody"></tbody>'
        '<tfoot><tr class="alarm-add-row">'
        '<td class="col-pin"><input id="mt-pinned" form="media-topic-form" class="alarm-cell-check" type="checkbox" aria-label="設為常用主題"></td>'
        '<td class="col-tname"><input id="mt-name" form="media-topic-form" class="alarm-cell-input" type="text" maxlength="60" placeholder="主題名稱（例：財經新聞）" aria-label="新增主題名稱" required></td>'
        '<td class="col-tquery"><input id="mt-query" form="media-topic-form" class="alarm-cell-input" type="text" maxlength="120" placeholder="搜尋關鍵字（例：台股 盤後）" aria-label="新增搜尋關鍵字" required></td>'
        '<td class="col-tdur"><input id="mt-min-dur" form="media-topic-form" class="alarm-cell-input alarm-cell-num" type="number" min="0" max="86400" value="0" aria-label="最短秒數"></td>'
        '<td class="col-tdur"><input id="mt-max-dur" form="media-topic-form" class="alarm-cell-input alarm-cell-num" type="number" min="0" max="86400" value="0" aria-label="最長秒數"></td>'
        '<td class="col-skip"><input id="mt-skip-live" form="media-topic-form" class="alarm-cell-check" type="checkbox" checked aria-label="略過直播影片"></td>'
        '<td class="col-act"><div class="alarm-cell-actions"><button id="mt-add-btn" form="media-topic-form" type="submit" class="btn btn-primary btn-sm">+ 新增</button></div></td>'
        '</tr></tfoot>'
        '</table>'
        '</div>'
        '</section>'
        '<section class="card card-compact">'
        '<div class="device-grid-head"><h2>不想聽到的關鍵字或頻道</h2></div>'
        '<form id="media-block-form" class="media-inline-bar section-gap-sm">'
        '<select id="mb-type" aria-label="過濾方式"><option value="keyword">關鍵字（標題或頻道名）</option><option value="channel">頻道識別碼（UC…）</option></select>'
        '<input id="mb-pattern" type="text" placeholder="略過關鍵字或頻道 UC… ID" aria-label="想略過的關鍵字或頻道" required>'
        '<input id="mb-label" class="media-alias-inp" type="text" placeholder="備註（可選）" aria-label="備註">'
        '<button type="submit" class="btn btn-sm btn-primary">新增過濾規則</button>'
        '</form>'
        '<div id="media-blocks-list" class="section-gap-sm"></div>'
        '</section>'
        '</main>'
    )


def handle_media_page(
    router: Any,
    ctx: SessionContext,
    *,
    render_shell_fn: Callable[..., str],
    html_resp_fn: Callable[..., Any],
) -> Any:
    """Render authenticated user's /portal/media SSR page."""
    del router
    return html_resp_fn(
        200,
        render_shell_fn(
            title="YouTube 與媒體 · 小豹音箱管理",
            page="media",
            body_html=_render_media_body_html(ctx),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="media",
            role=ctx.role,
            ytlite_entitled=ctx.ytlite_entitled,
        )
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
