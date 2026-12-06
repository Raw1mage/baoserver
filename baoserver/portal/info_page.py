"""SSR HTML body builder for /portal/info (read-only devices telemetry & owner-only media ops monitor)."""
from __future__ import annotations

from typing import Any, Callable


def render_info_body_html(
    *,
    select_html: str,
    is_owner: bool,
    esc_fn: Callable[[Any], str],
    section: str = "devices",
) -> str:
    """Render consolidated read-only system info workspace (#devices vs owner-only #media)."""
    sec = "media" if (section or "devices").strip().lower() == "media" and is_owner else "devices"
    dev_cls = ' class="hidden" hidden' if sec == "media" else ""
    med_cls = "" if sec == "media" else ' class="hidden" hidden'
    page_heading = "媒體服務健康與佇列監控" if sec == "media" else "裝置連線與效能統計"

    tab_media = ""
    media_html = ""
    if is_owner:
        tab_media = (
            f'<button type="button" id="info-tab-media" class="portal-tab-btn" role="tab" data-info-tab="media" '
            f'aria-controls="media" aria-selected="{"true" if sec == "media" else "false"}">媒體服務健康</button>'
        )
        media_html = (
            f'<div id="media"{med_cls}>'
            '<section class="card ytlite-health-card">'
            '<div class="card-head"><div><h2>ytlite 引擎健康狀態（唯讀）</h2>'
            '<p class="muted">即時檢視 yt-dlp / Deno 版本、快取命中率與串流計數（僅管理員可見）。</p></div>'
            '<div class="actions">'
            '<button type="button" id="ytlite-refresh-status-btn" class="btn btn-sm">重新整理</button>'
            '<a class="btn btn-sm" href="/portal/admin#ytlite">前往媒體引擎設定 →</a>'
            "</div></div>"
            '<div id="ytlite-health-banner" class="ytlite-metrics-grid"></div>'
            "</section>"
            '<section class="card"><h2>共用 NFS 離線媒體庫狀態（唯讀）</h2>'
            '<div id="info-nfs-cache-status" class="ytlite-metrics-grid"></div>'
            "</section>"
            '<section class="card"><h2>yt-dlp / Deno / Atom RSS 與串流即時探測</h2>'
            '<form id="ytlite-probe-form" class="toolbar">'
            '<div class="field"><label for="yt-probe-query">測試搜尋關鍵字</label><input id="yt-probe-query" type="text" value="理財達人秀"></div>'
            '<div class="field"><label for="yt-probe-rss-cid">測試頻道 RSS ID（選填 UC...）</label><input id="yt-probe-rss-cid" type="text" placeholder="選填 UC... 頻道 ID"></div>'
            '<label class="toggle-pill"><input id="yt-probe-check-stream" type="checkbox" checked><span>同時驗證 itag 140 HEAD 串流</span></label>'
            '<button type="submit" id="yt-probe-btn" class="btn btn-primary">執行即時探測</button></form>'
            '<div id="ytlite-probe-result" class="section-gap-sm"></div></section>'
            '<section class="card"><div class="card-head"><h2>音箱播放佇列與即時監控</h2>'
            '<div class="actions"><button type="button" id="ytlite-clear-all-btn" class="btn btn-sm btn-danger">清除全部佇列</button></div></div>'
            '<div id="ytlite-queues-list" class="section-gap-sm"></div></section>'
            '<section class="card"><h2>管理操作稽核紀錄</h2><div id="ytlite-audit-list" class="section-gap-sm"></div></section>'
            "</div>"
        )

    return (
        '<main class="container">'
        f"<h1>{esc_fn(page_heading)}</h1>"
        '<div id="info-tabs" class="portal-tabs" role="tablist" aria-label="系統資訊分頁">'
        f'<button type="button" id="info-tab-devices" class="portal-tab-btn" role="tab" data-info-tab="devices" aria-controls="devices" aria-selected="{"true" if sec == "devices" else "false"}">裝置狀態與效能</button>'
        f"{tab_media}"
        "</div>"
        '<div id="info-status" class="status-banner hidden"></div>'
        f'<div id="devices"{dev_cls}>'
        '<section class="card card-compact">'
        '<div class="card-head"><div><h2>選擇檢視音箱</h2>'
        '<p class="muted">此頁僅呈現唯讀連線狀態、路由摘要與延遲統計；日常操作請用頂部播放列，修改設定請至「設定與系統」。</p></div>'
        '<button type="button" id="info-refresh-btn" class="btn btn-sm">重新整理</button></div>'
        f'<div class="field"><label for="device-select">音箱</label>{select_html}</div>'
        "</section>"
        '<section id="routing-card" class="card">'
        '<div class="card-head"><h2>目前路由與連線狀態（唯讀）</h2><div class="actions">'
        '<span id="routing-account-badge" class="badge badge-off">載入中</span>'
        '<span id="mqtt-online-badge" class="badge badge-off">尚未上線</span>'
        "</div></div>"
        '<div id="routing-summary" class="routing-grid">'
        '<div class="routing-box"><div class="routing-head"><strong>AI 智慧對話</strong>'
        '<span id="routing-llm-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-llm-source" class="muted">請選擇音箱以檢視狀態</div>'
        '<div id="routing-llm-model" class="routing-detail"></div></div>'
        '<div class="routing-box"><div class="routing-head"><strong>音箱說話聲音</strong>'
        '<span id="routing-tts-badge" class="badge badge-off">-</span></div>'
        '<div id="routing-tts-source" class="muted">請選擇音箱以檢視狀態</div>'
        '<div id="routing-tts-voice" class="routing-detail"></div></div>'
        "</div>"
        '<div class="section-gap-sm"><h3>MQTT 連線與憑證資訊</h3>'
        '<div id="mqtt-status-meta" class="muted">等待載入裝置連線狀態…</div></div>'
        "</section>"
        '<section id="info-telemetry-card" class="card">'
        "<h2>裝置效能與錯誤統計（唯讀）</h2>"
        '<dl id="info-telemetry-list" class="meta-list"></dl>'
        "</section>"
        "</div>"
        f"{media_html}"
        "</main>"
    )


__all__ = ["render_info_body_html"]
