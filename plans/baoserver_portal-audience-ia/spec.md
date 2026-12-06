# Specification: XiaoBao Portal v2 全域頂部播放列與 2 群組 7 頁受眾架構

## Purpose
將 XiaoBao Portal 升級為單一全域頂部黏性播放列（`#global-playback-dock`）與精簡 2 群組（`日常使用` / `設定與系統`，管理員上限 7 項）架構，消除所有子頁重複播放控制面板，並確保手機 Chrome 高度預算與嚴格角色隔離。

## Requirements

### Requirement: 全域頂部黏性播放列與零重複原則（IDEF0 A1, A2）
- `views_shell.py` and `global_playback_dock.js` MUST render `#global-playback-dock` directly below `.portal-topbar` on all authenticated pages and remove `#playback-mini-player` and `#box-playback-deck`.
- Collapsed by default: MUST fit in a single compact row (`headerH <= 64px`, `topChromeH <= 140px` at `390x844` and `375x667`, `overflowX === 0`, touch targets `>= 44px`).
- Expanded panel (closed by default on reload): MUST provide speaker queue/playlist cast (gated to `ytlite_entitled or owner`) and quick TTS broadcast (`文字廣播`, available to all authenticated users with bound devices).
- No sub-page (`/portal/`, `/portal/alarms`, `/portal/media`, `/portal/history`, `/portal/settings`, `/portal/admin`, `/portal/info`) may embed its own playback/queue control panel.

#### Scenario: 精簡預設頂部列與展開佇列／廣播面板
- WHEN 已登入使用者開啟任一 Portal 頁面
- THEN 頂部僅出現收摺狀態的 `#global-playback-dock`（`topChromeH <= 140px`、`overflowX === 0`）；點擊展開後顯示「音箱佇列與歌單投放」（若具 YouTube 權限）與「快速文字廣播」，子頁內無任何重複播放器。

### Requirement: 精簡 2 群組 7 項側邊欄與頁內分頁（IDEF0 A1, A2, A3）
- Sidebar MUST contain exactly 2 groups (**日常使用** expanded at top; **設定與系統** collapsible `<details>`) with at most 7 items for `owner`: `/portal/`, `/portal/alarms`, `/portal/media` (if `ytlite_entitled or owner`), `/portal/history`, `/portal/settings` (3 tabs: `box`/`ai`/`agents`), `/portal/admin` (`owner`-only, 2 tabs: `users`/`ytlite`), `/portal/info` (2 tabs: `devices` + `owner`-only `media`).
- Tab switches MUST cause `0px` horizontal layout shift (`overflowX === 0`), and all static assets MUST bump uniformly to `?v=33`.

#### Scenario: 成員與管理員的側欄項目數與分頁隔離
- WHEN `owner` 登入時側欄共有 7 項（`日常使用` 4 項、`設定與系統` 3 項）；WHEN 無 YouTube 權限的 `member` 登入時隱藏 `音樂與歌單` 與 `系統管理`，且 `/portal/info` 不顯示 `媒體服務健康` 分頁。

### Requirement: 向後相容轉址與 Fail-Closed 權限守門（IDEF0 A4）
- `web_app.py` MUST keep `/portal/remote` (`302 -> /portal/alarms`), `/portal/agents` (`302 -> /portal/settings?section=agents`), and `/portal/users` / `/portal/ytlite` (`require_owner` `403` on non-owner; `302 -> /portal/admin#users|#ytlite` for owner).
- `media_prefs_routes.py` MUST enforce `require_ytlite_entitled(ctx)` on live YouTube channel search/resolve/preview endpoints.

#### Scenario: 舊路由權限優先於重導向
- WHEN 一般 `member` 請求 `GET /portal/admin`、`GET /portal/users`、`GET /portal/ytlite` 或 `GET /portal/info?section=media`
- THEN 伺服器皆 fail-closed 回傳 HTTP `403 PORTAL_OWNER_REQUIRED`。

## Acceptance Checks
1. Every Python/JS/CSS module remains `<= 800` LOC (strict CSP: zero `innerHTML`, zero inline `style=`, `?v=33`).
2. All updated existing test locks + new `test_portal_audience_ia.py` pass under `python3 -m unittest`.
3. Playwright real-phone CDP checks (`390x844`, `375x667`, `1280x800`) verify `headerH <= 64`, `topChromeH <= 140`, `overflowX === 0`, collapsed/expanded `#global-playback-dock`, and zero duplicate playback UI across all routes.
