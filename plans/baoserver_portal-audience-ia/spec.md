# Specification: XiaoBao Portal 三層受眾導向資訊架構重構

## Purpose
將 XiaoBao Portal 側邊欄與頁面重構為「使用者功能」、「系統設定」與「系統資訊」三層受眾導向架構，將日常遙控與鬧鐘移入 `/portal/remote`，將唯讀診斷與健康監控集中至 `/portal/info`，移除操作頁重複搜尋與快取維護元件，並維持嚴格多租戶與管理員權限隔離。

## Requirements

### Requirement: 三層受眾導向側邊欄與路由（IDEF0 A1）
- `views_shell.py` MUST render three explicit sidebar sections in order: **使用者功能** (expanded by default), **系統設定** (collapsible `<details>`), and **系統資訊** (collapsible `<details>`), gating `ytlite_entitled` and `owner`-only items fail-closed.
- `web_app.py` MUST serve `/portal/remote` and `/portal/info` for authenticated sessions and bump all static asset `?v=` query parameters uniformly (e.g. `?v=32`).

#### Scenario: 管理員與一般成員檢視三層側邊欄
- WHEN `owner` 登入 Portal
- THEN 側邊欄依序顯示「使用者功能」（7 項）、「系統設定」（5 項）、「系統資訊」（2 項），且非當前所在進階分區預設收摺。
- WHEN 一般 `member`（無 `ytlite_entitled`）登入 Portal
- THEN 「系統設定」僅顯示裝置／AI／代理項目，「系統資訊」僅顯示「裝置連線與效能統計」，不出現任何 `owner`-only 或媒體管理項目。

### Requirement: 日常操作與重複元件拆解（IDEF0 A2）
- `remote_page.py` and `remote_ctrl.js` MUST host remote control, TTS broadcast, playback deck, local alarms, timers, and DND at `/portal/remote`.
- `settings_page.py` and `settings_ctrl.js` MUST keep `/portal/settings` focused on `Zero-AI` / `TTS` / unpair, and `?section=ai` clearly separating device AI prompt (`#panel-llm`) from account-level BYOK (`#byok-card`).
- `playback_studio.js` MUST remove `#studio-omni-mount` and shared media cache pin button (`📌`) from `/portal/media#playlists`; `views_pages.py` (`render_ytlite_body_html`) MUST remove `#ytlite-curation-card`.

#### Scenario: 操作頁無頁首唯讀卡片與重複搜尋框
- WHEN 使用者開啟 `/portal/`、`/portal/remote`、`/portal/media#playlists` 或 `/portal/settings`
- THEN 頁面頂部不出現 `#routing-card`、`#mqtt-status-meta` 或 P50/P95 延遲 `<details>`，且 `/portal/media#playlists` 不含 `#studio-omni-mount` 或 `📌` 快取按鈕。

### Requirement: 唯讀系統資訊集中化與權限對齊（IDEF0 A3, A4）
- `info_page.py` and `info_ctrl.js` MUST consolidate device connectivity/routing/latency into `/portal/info#devices` (scoped strictly to `ctx.user_id` devices) and `ytlite`/NFS cache health/queues/probe/audit into `/portal/info#media` (`owner`-only, `403` for members).
- `media_prefs_routes.py` MUST enforce `require_ytlite_entitled(ctx)` on live YouTube upstream endpoints (`/api/portal/media/channels/search`, `/resolve`, `/{id}/preview`), matching `ytlite_routes.py`.

#### Scenario: 成員存取管理員資訊頁與未授權頻道搜尋遭拒
- WHEN 非 `owner` 成員請求 `/portal/info?section=media` 或未開通成員呼叫 `POST /api/portal/media/channels/search`
- THEN 伺服器 fail-closed 回傳 HTTP `403`（`PORTAL_OWNER_REQUIRED` / `YTLITE_PERMISSION_DENIED`）。

## Acceptance Checks
1. All modified/new Python, JS, and CSS files obey `<= 800` LOC (and zero `innerHTML`, zero inline `style=`).
2. Updated test locks (`test_v11_agents_onboarding.py`, `test_v7_box_ui_api.py`, `test_portal_voices_byok_ux.py`, `test_v11_ytlite_submodule.py`, `test_portal_onboarding_mqtt_ux.py`) and new `test_portal_audience_ia.py` pass under `python3 -m unittest`.
3. Playwright mobile (`390x844`) & desktop (`1280x800`) verification confirms `overflowX === 0`, `headerH <= 64`, working mobile drawer and desktop pinned sidebar across all three audience sections.
