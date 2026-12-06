# Design: XiaoBao Portal v2 全域頂部播放列與 2 群組 7 頁受眾架構

## Context
在已部署的 `?v=32`（`b9b4068`）架構中，Portal 側邊欄為 3 群組 14 頁，且同時存在底部 `#playback-mini-player`（`playback_player.js`，`204` LOC）與 `/portal/remote` 中的 `#box-mqtt-remote-card` + `#box-playback-deck`（`box_playback_deck.js` `197` LOC、`box_controls.js` `466` LOC）。

本修訂版依 IDEF0 `A1`–`A4` 落實使用者裁定：
- **A1 (`GlobalTopDockAnd2GroupShell`)**：`views_shell.py`、`global_playback_dock.js`、`sidebar_nav.js`、`app.js`、`style_base.css`
- **A2 (`DailyPagesPurified`)**：`alarms_page.py`、`alarms_ctrl.js`、`views_pages.py`、`media_prefs.js`
- **A3 (`TabbedSettingsAdminInfo`)**：`settings_page.py`、`settings_ctrl.js`、`admin_page.py`、`admin_ctrl.js`、`info_page.py`
- **A4 (`SecurityCompatAndTests`)**：`web_app.py`、`media_prefs_routes.py`、`ytlite_routes.py`

![IDEF0 A0](idef0.A0.svg)
![GRAFCET](grafcet.svg)

## Goals / Non-Goals
### Goals
- 在所有已登入頁面的 `.portal-topbar` 正下方提供單一全域頂部黏性播放列 `#global-playback-dock`（預設收摺單列、展開後提供佇列管理／歌單快選投放／快速 TTS 廣播）。
- 嚴格零重複：移除底部 `#playback-mini-player`、移除 `/portal/remote` 改為純粹的 `/portal/alarms`（僅鬧鐘／倒數／勿擾），所有子頁不得自帶播放或佇列控制台。
- 側邊欄精簡為 2 群組（`日常使用` / `設定與系統`）上限 7 項（管理員 7 項、非管理員或無 YouTube 權限者依權限遞減）。
- 遵守 Mobile Chrome Budget：`headerH <= 64px`、`topChromeH <= 140px`（`390x844` 與 `375x667`）、`overflowX === 0`、觸控目標 `>= 44px`、CSP 零 `innerHTML` / 零行內 `style=`、`0px` 分頁位移、`?v=33`。

### Non-Goals
- 不改動後端 REST API 商業語意或 SQLite schema（保留既有 `/api/portal/*` 端點與權限契約）。
- 不移除舊書籤／測試相容轉址的安全性（`/portal/users`、`/portal/ytlite` 必須先驗證 `require_owner` 才 302 導向 `/portal/admin`）。

## Decisions

### DD-1: 全域頂部黏性播放列 `#global-playback-dock`（單一播放 UI 來源，`A1`）
- **Placement & Chrome Budget**:
  - `views_shell.py` 在 `.portal-topbar`（`height: 44px`）正下方渲染 `<section id="global-playback-dock" class="global-playback-dock" data-ytlite-entitled="1|0" aria-label="全域播放控制">`（取代原頁尾 `#playback-mini-player`）。
  - **收摺預設狀態（精簡單列，`height <= 52px`）**：`.portal-topbar` (`44px`) + `#global-playback-dock` (`<= 52px`) = `topChromeH <= 96px`（遠低於 `140px` 上限）。單列包含：目標音箱選擇器（`#dock-device-select`）、目前曲目／狀態摘要、播放/暫停/上一首/下一首、音量滑桿／靜音鈕（觸控目標皆 `>= 44px`）與「展開」切換鈕（`aria-expanded="false"`）。
  - **展開面板（重整預設關閉，`hidden`）**：平滑展開於精簡列下方，包含：
    1. **完整播放清單與佇列管理**（僅 `data-ytlite-entitled="1"` 可見與啟用）：目標音箱即時佇列（點選跳播、移除、清除）、播放模式切換（順序／全循環／單曲／隨機）、快速選擇歌單一鍵投放。
    2. **快速文字廣播（`文字廣播`）**（所有有綁定裝置的登入者皆可用）：快速 TTS 輸入框 + 送出至目標音箱。
- **Event-Driven Updates**: 透過 SSE（`/api/portal/devices/{devid}/playback/events`）與頁內自訂事件（如 `/portal/media` 點擊播放或投放時觸發）更新狀態，禁止高頻輪詢風暴。
- **Entitlement Parity**: 即使前端對無 `ytlite_entitled` 成員隱藏 YouTube 佇列／歌單投放面板，後端 `/api/portal/playlists/*`、`/api/portal/ytlite/*` 與 `/api/portal/media/channels/{search,resolve,preview}` 仍維持 `require_ytlite_entitled(ctx)` fail-closed `403`。

### DD-2: 2 群組 7 項側邊欄與路由／分頁映射表（`A1`–`A4`）
| 側欄群組 | 項目 (`data-nav-key`) | 規範路由 | 頁內分頁 (`tabs`) | 角色／權限 | 舊路由相容 |
| --- | --- | --- | --- | --- | --- |
| **日常使用** (展開) | 我的音箱 (`dashboard`) | `/portal/` | 無 | 已登入 | — |
| **日常使用** | 鬧鐘與排程 (`alarms`) | `/portal/alarms` | 鬧鐘 / 倒數 / 勿擾 | 已登入 | `/portal/remote` -> `302 /portal/alarms` |
| **日常使用** | 音樂與歌單 (`media`) | `/portal/media` | `歌單 #playlists` / `探索 #discover` / `頻道過濾 #prefs` / `紀錄 #play-history` | `ytlite_entitled \| owner` | 舊 `#discover` 等 hash 與 `?section=` 皆相容 |
| **日常使用** | 對話紀錄 (`history`) | `/portal/history` | 無 | 已登入 | — |
| **設定與系統** (摺疊) | 音箱與 AI 設定 (`settings`) | `/portal/settings` | `音箱能力與語音 #box` / `AI 模型與金鑰 #ai` / `AI 代理 (MCP) #agents` | 已登入 | `/portal/agents` -> `302 /portal/settings?section=agents` |
| **設定與系統** | 系統管理 (`admin`) | `/portal/admin` | `家庭成員 #users` / `媒體引擎設定 #ytlite` | **`owner`-only** (`403`) | `/portal/users` -> `403` 或 `302 /portal/admin#users`；`/portal/ytlite` -> `403` 或 `302 /portal/admin#ytlite` |
| **設定與系統** | 系統資訊 (`info`) | `/portal/info` | `裝置狀態與效能 #devices` / `媒體服務健康 #media` (`owner`-only) | 已登入（`#media` 限 `owner` `403`） | — |

### DD-3: 模組整合與檔案精簡計畫（嚴格 `<= 450` LOC）
- `global_playback_dock.js`（新增 `<= 320` LOC）：取代 `playback_player.js` 與 `box_playback_deck.js`，統一封裝頂部播放列、佇列抽屜與快速 TTS 廣播。
- `alarms_page.py`（新增 `<= 100` LOC）+ `alarms_ctrl.js`（新增 `<= 130` LOC）：取代 `remote_page.py`（可保留 thin re-export 或於測試切換後淘汰）與 `remote_ctrl.js`，僅保留鬧鐘、倒數計時與勿擾時段。
- `admin_page.py`（新增 `<= 160` LOC）+ `admin_ctrl.js`（新增 `<= 80` LOC）：將 `users.js` 與 `ytlite.js` 整合於 `/portal/admin` 雙分頁。
- `settings_page.py`（`<= 240` LOC）+ `settings_ctrl.js`（`<= 430` LOC）：新增 3 分頁切換並於切換至 `#agents` 分頁時懶載入 `agents.js`。
- 所有靜態資源路徑與 `app.js` 動態 `import()` 同步更新為 `?v=33`。

### DD-4: 既有測試鎖影響清單與安全取捨
1. **受影響既有測試檔案**：
   - `baoserver/tests/test_portal_playlist_routes_and_flat_ia.py`（L102, 107, 114-115）：原檢查 `#playback-mini-player` 與 `/portal/remote` `#box-playback-deck`，須改為檢查 `#global-playback-dock`、`/portal/alarms`（無播放器）與 `/portal/remote` `302` 轉址。
   - `baoserver/tests/test_portal_audience_ia.py`（全檔）：由 3 群組 14 頁與 `/portal/remote` 更新為 2 群組 7 頁、`#global-playback-dock`、`/portal/alarms`、3 分頁 `/portal/settings`、2 分頁 `/portal/admin`、2 分頁 `/portal/info` 及 Playwright 手機／桌面 layout 斷言。
   - `baoserver/tests/test_v11_agents_onboarding.py`（L229-234, 377, 398, 407）：`/portal/agents` 改為 `302 -> /portal/settings?section=agents`（或測試追蹤導向後取得 `200`）；`nav-group-title` 斷言已於前版調整，須確認符合 2 群組 `nav-audience-group`。
   - `baoserver/tests/test_portal_playback_studio_js_e2e.py`（L184-259, 355-383）：JS mock harness 中的 `#playback-mini-player` 與 `#box-playback-deck` 須切換至測試 `global_playback_dock.js`（`#global-playback-dock`）。
   - `baoserver/tests/test_portal_onboarding_mqtt_ux.py`（L320, 648-649）：原 `#box-playback-deck` / `#mqtt-remote-panel` 統一控制測試須對齊 `global_playback_dock.js`。
   - `baoserver/tests/test_v7_mqtt_broker.py`（L410-413）、`test_v7_box_ui_api.py`（L193-200, 385-388）、`test_portal_ytlite_control.py`（L268-281）、`test_personalized_voice_media.py`（L414-421）、`test_v6_users_media_prefs.py`（L98-99）：檢查 `/portal/remote`、`/portal/users`、`/portal/ytlite` 的測試須改為驗證 `302` 轉址（且非 `owner` 對 `/portal/users`、`/portal/ytlite`、`/portal/admin` 仍直接回 `403`）與新規範頁面 DOM。
2. **安全取捨**：
   - `/portal/users` 與 `/portal/ytlite` 對非 `owner` 必須**先**執行 `require_owner(ctx)` 回傳 `403`，**僅對 `owner`** 執行 `302` 導向 `/portal/admin#users` / `/portal/admin#ytlite`，避免未授權使用者透過重導向探測管理頁面結構。

## Risks / Trade-offs
- **頂部 Chrome 高度預算**：手機窄螢幕（`375x667`、`390x844`）若頂部列換行容易超過 `topChromeH <= 140px`。必須在 `style_base.css` 使用單列 flex + `text-overflow: ellipsis` + 精簡按鈕配置，並於 Playwright 實機尺寸實測把關。

## Critical Files
- `baoserver/portal/views_shell.py`, `baoserver/portal/web_app.py`
- `baoserver/portal/alarms_page.py` (new), `baoserver/portal/settings_page.py`, `baoserver/portal/admin_page.py` (new), `baoserver/portal/views_pages.py`, `baoserver/portal/info_page.py`
- `baoserver/portal/static/global_playback_dock.js` (new), `baoserver/portal/static/alarms_ctrl.js` (new), `baoserver/portal/static/admin_ctrl.js` (new)
- `baoserver/portal/static/sidebar_nav.js`, `baoserver/portal/static/app.js`, `baoserver/portal/static/settings_ctrl.js`, `baoserver/portal/static/media_prefs.js`, `baoserver/portal/static/info_ctrl.js`, `baoserver/portal/static/style_base.css`
