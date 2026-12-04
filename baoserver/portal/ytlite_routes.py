"""Owner-only SSR page and admin JSON APIs for /portal/ytlite & /api/portal/admin/ytlite/* (A1)."""
from __future__ import annotations

import html
import re
from typing import Any, Callable, Mapping
import urllib.parse

from baoserver.portal.db import PortalForbiddenError, PortalNotFoundError, PortalValidationError
from baoserver.portal.media_prefs import CHANNEL_ID_RX
from baoserver.portal.sessions import SessionContext

_YTLITE_QUEUE_CLEAR_RX = re.compile(r"^/api/portal/admin/ytlite/queues/([^/]+)/clear$")


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""), quote=True)


def require_owner(ctx: SessionContext) -> None:
    """Enforce owner-only RBAC before touching configuration, encrypted keys, or upstream probes."""
    if (ctx.role or "").strip().lower() != "owner":
        raise PortalForbiddenError("PORTAL_OWNER_REQUIRED", "owner role required for ytlite admin")


def _render_ytlite_body_html() -> str:
    return (
        '<main class="container">'
        '<div id="ytlite-admin-warning" class="status-banner warn" role="alert">'
        '<strong>進階系統維護：</strong>此頁供機房部署與工程偵錯使用，一般家庭成員不需調整。'
        '</div>'
        '<div id="ytlite-status" class="status-banner hidden"></div>'
        '<section class="card ytlite-health-card">'
        '<div class="card-head">'
        '<div><h1>媒體服務維護（ytlite 引擎）</h1>'
        '<p class="muted">系統層級 LAN 音訊服務、即時熱重載開關、金鑰管理與播放佇列監控（僅管理員可見）。</p></div>'
        '<div class="ytlite-quick-actions">'
        '<label class="toggle-pill"><input id="ytlite-enabled" type="checkbox"><span>啟用 ytlite 媒體</span></label>'
        '<button type="button" id="ytlite-save-btn" class="btn btn-primary">儲存並套用</button>'
        '<button type="button" id="ytlite-reset-btn" class="btn btn-warn">還原 TOML 預設</button>'
        "</div></div>"
        '<div id="ytlite-health-banner" class="ytlite-metrics-grid"></div>'
        "</section>"
        '<section class="card"><h2>連線、過濾與成員權限設定</h2>'
        '<form id="ytlite-config-form">'
        '<div class="grid-2">'
        '<div class="field"><label for="yt-engine-mode">媒體引擎模式 (engine_mode)</label>'
        '<select id="yt-engine-mode">'
        '<option value="standalone">standalone · 本機純 Python 核心 (yt-dlp + deno + Atom RSS，預設)</option>'
        '<option value="hybrid">hybrid · Standalone 優先，失敗備援 Invidious / CT 105</option>'
        '<option value="external_ytlite">external_ytlite · 轉發至 CT 105 ytlite 服務</option>'
        "</select></div>"
        '<div class="field"><label for="yt-member-access">成員存取權限 (member_access)</label>'
        '<select id="yt-member-access">'
        '<option value="owner_only">owner_only · 僅限管理員帳號裝置（預設嚴格隔離）</option>'
        '<option value="unified_membership">unified_membership · 統一會員資格與帳號停用檢查</option>'
        '<option value="all_users">all_users · 允許所有已註冊家庭成員使用</option>'
        "</select></div>"
        '<div class="field"><label for="yt-base-url">CT 105 ytlite 備援位址 (base_url)</label>'
        '<input id="yt-base-url" type="url" placeholder="http://192.168.50.41:1214"></div>'
        '<div class="field"><label for="yt-invidious-api-url">Invidious 備援 API 位址 (invidious_api_url，選填)</label>'
        '<input id="yt-invidious-api-url" type="url" placeholder="http://192.168.50.41:3000"></div>'
        '<div class="field"><label for="yt-public-base-url">對音箱公開串流位址 (public_base_url)</label>'
        '<input id="yt-public-base-url" type="url" placeholder="http://192.168.50.12" required></div>'
        '<div class="field"><label for="yt-deno-bin">Deno 執行檔路徑 (deno_bin)</label>'
        '<input id="yt-deno-bin" type="text" placeholder="/usr/local/bin/deno"></div>'
        '<div class="field"><label for="yt-ytdlp-cache-ttl-s">yt-dlp 解析快取 TTL (秒, 60–86400)</label>'
        '<input id="yt-ytdlp-cache-ttl-s" type="number" min="60" max="86400"></div>'
        '<div class="field"><label for="yt-rss-cache-ttl-s">Atom RSS 快取 TTL (秒, 30–86400)</label>'
        '<input id="yt-rss-cache-ttl-s" type="number" min="30" max="86400"></div>'
        '<div class="field"><label for="yt-rss-timeout-s">Atom RSS 請求逾時 (秒, 1–30)</label>'
        '<input id="yt-rss-timeout-s" type="number" step="0.5" min="1" max="30"></div>'
        '<div class="field"><label for="yt-timeout-s">串流請求逾時秒數 (timeout_s, 2–30)</label>'
        '<input id="yt-timeout-s" type="number" step="0.5" min="2" max="30"></div>'
        '<div class="field"><label for="yt-search-limit">搜尋上限筆數 (search_limit, 1–20)</label>'
        '<input id="yt-search-limit" type="number" min="1" max="20"></div>'
        '<div class="field"><label for="yt-queue-ttl-s">佇列與串流 Token 有效期 (秒, 300–86400)</label>'
        '<input id="yt-queue-ttl-s" type="number" min="300" max="86400"></div>'
        '<div class="field"><label for="yt-min-duration-s">最短曲目秒數 (0=不限)</label>'
        '<input id="yt-min-duration-s" type="number" min="0" max="86400"></div>'
        '<div class="field"><label for="yt-max-duration-s">最長曲目秒數 (0=不限)</label>'
        '<input id="yt-max-duration-s" type="number" min="0" max="86400"></div>'
        '<div class="field"><label for="yt-probe-rpm">探測速率上限 (次/分鐘, 1–60)</label>'
        '<input id="yt-probe-rpm" type="number" min="1" max="60"></div>'
        '<div class="field"><label for="yt-max-devices">佇列快取上限裝置數 (8–1024)</label>'
        '<input id="yt-max-devices" type="number" min="8" max="1024"></div>'
        '<div class="field"><label for="yt-max-tokens">佇列 Token 上限數 (64–16384)</label>'
        '<input id="yt-max-tokens" type="number" min="64" max="16384"></div>'
        "</div>"
        '<div class="checkbox-grid">'
        '<label><input id="yt-skip-live" type="checkbox"> 略過直播項目 (skip_live)</label>'
        '<label><input id="yt-auto-next-enabled" type="checkbox"> 啟用自動連播下一首 (auto_next)</label>'
        '<label><input id="yt-announce-track-title" type="checkbox"> 播放前播報曲名（預設關閉：靜默直接播放；勾選才簡短播報）</label>'
        "</div>"
        '<p id="ytlite-override-note" class="muted section-gap-sm"></p>'
        "</form></section>"
        '<section class="card"><h2>Service Bearer Token 安全管理（hybrid / external_ytlite 備援用）</h2>'
        '<div id="yt-token-status-box" class="token-status-box"></div>'
        '<div class="toolbar section-gap-sm">'
        '<div class="field"><label for="yt-token-input">設定新 Portal 加密覆寫金鑰（AES-256-GCM 儲存，不回傳明文）</label>'
        '<input id="yt-token-input" type="password" autocomplete="off" placeholder="輸入 CT 105 ytlite Bearer Token"></div>'
        '<button type="button" id="yt-token-save-btn" class="btn btn-primary">加密儲存金鑰</button>'
        '<button type="button" id="yt-token-revert-btn" class="btn">切回本機檔案模式</button>'
        "</div></section>"
        '<section class="card"><h2>yt-dlp / Deno / Atom RSS 與串流即時探測</h2>'
        '<form id="ytlite-probe-form" class="toolbar">'
        '<div class="field"><label for="yt-probe-query">測試搜尋關鍵字</label>'
        '<input id="yt-probe-query" type="text" value="理財達人秀"></div>'
        '<div class="field"><label for="yt-probe-rss-cid">測試頻道 RSS ID（選填 UC...）</label>'
        '<input id="yt-probe-rss-cid" type="text" placeholder="選填 UC... 頻道 ID"></div>'
        '<label class="toggle-pill"><input id="yt-probe-check-stream" type="checkbox" checked><span>同時驗證 itag 140 HEAD 串流</span></label>'
        '<button type="submit" id="yt-probe-btn" class="btn btn-primary">執行即時探測</button>'
        "</form>"
        '<div id="ytlite-probe-result" class="section-gap-sm"></div>'
        "</section>"
        '<section class="card">'
        '<div class="card-head"><h2>音箱播放佇列與即時監控</h2>'
        '<div class="actions">'
        '<button type="button" id="ytlite-refresh-status-btn" class="btn btn-sm">重新整理</button>'
        '<button type="button" id="ytlite-clear-all-btn" class="btn btn-sm btn-danger">清除全部佇列</button>'
        "</div></div>"
        '<div id="ytlite-queues-list" class="section-gap-sm"></div>'
        "</section>"
        '<section class="card"><h2>管理操作稽核紀錄</h2>'
        '<div id="ytlite-audit-list" class="section-gap-sm"></div>'
        "</section></main>"
    )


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
            title="ytlite 媒體控制 - 小豹音箱管理後臺",
            page="ytlite",
            body_html=_render_ytlite_body_html(),
            csrf_token=ctx.csrf_token,
            username=ctx.username,
            active_nav="ytlite",
            role=ctx.role,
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
    """Handle owner-only /api/portal/admin/ytlite/* endpoints, returning None if route doesn't match."""
    if not path.startswith("/api/portal/admin/ytlite"):
        return None
    require_owner(ctx)
    coord = router.runtime.ytlite_coordinator
    store = router.runtime.ytlite_store

    if path == "/api/portal/admin/ytlite/config":
        if method == "GET":
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "config": store.resolve().to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )
        if method in ("PUT", "PATCH"):
            payload = parse_json_fn(body, headers, required=True)
            eff = coord.update_and_reload(actor_user_id=ctx.user_id, payload=payload)
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "config": eff.to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )
        if method == "DELETE":
            eff = coord.reset_and_reload(actor_user_id=ctx.user_id)
            return json_resp_fn(
                200,
                {
                    "ok": True,
                    "reset": True,
                    "config": eff.to_dict(),
                    "baseline": store.baseline_dict(),
                    "token_status": store.get_token_status(),
                },
            )

    if path in ("/api/portal/admin/ytlite/test", "/api/portal/admin/ytlite/probe") and method == "POST":
        payload = parse_json_fn(body, headers, required=False)
        query = str(payload.get("query") or "理財達人秀")
        check_stream = bool(payload.get("check_stream", True))
        rss_cid = str(payload.get("rss_channel_id") or "").strip()
        if rss_cid and not CHANNEL_ID_RX.fullmatch(rss_cid):
            raise PortalValidationError("PORTAL_INVALID_INPUT", "rss_channel_id must match UC[A-Za-z0-9_-]{22}")
        res = coord.run_probe(
            actor_user_id=ctx.user_id,
            query=query,
            check_stream=check_stream,
            rss_channel_id=rss_cid,
        )
        return json_resp_fn(200, {**res, "probe": res})

    if path in ("/api/portal/admin/ytlite/status", "/api/portal/admin/ytlite/queues") and method == "GET":
        return json_resp_fn(200, {"ok": True, **coord.get_status()})

    if path == "/api/portal/admin/ytlite/queues/clear" and method == "POST":
        return json_resp_fn(200, {"ok": True, **coord.clear_all_queues(actor_user_id=ctx.user_id)})

    m = _YTLITE_QUEUE_CLEAR_RX.match(path)
    if m and method == "POST":
        devid = urllib.parse.unquote(m.group(1)).strip()
        if not devid:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "devid must not be empty")
        return json_resp_fn(200, {"ok": True, **coord.clear_device_queue(actor_user_id=ctx.user_id, devid=devid)})

    if path == "/api/portal/admin/ytlite/audit" and method == "GET":
        try:
            limit = int((qparams.get("limit") or ["30"])[0])
        except ValueError as exc:
            raise PortalValidationError("PORTAL_INVALID_INPUT", "limit must be an integer") from exc
        return json_resp_fn(200, {"ok": True, "items": store.list_audit(limit=limit)})

    raise PortalNotFoundError("PORTAL_NOT_FOUND", "ytlite admin endpoint not found")


__all__ = ["handle_ytlite_api", "handle_ytlite_page", "require_owner"]
