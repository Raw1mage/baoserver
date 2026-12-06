# Design: XiaoBao Portal 三層受眾導向資訊架構重構

## Context
目前 `baoserver/portal/views_shell.py`（`269` LOC）使用單一扁平側邊欄（`nav_items`），`settings_page.py`（`214` LOC）把日常遙控、鬧鐘、勿擾與唯讀 `#routing-card`、`Zero-AI`、`TTS` 全部混在同一頁，`playback_studio.js`（`384` LOC）與 `views_pages.py`（`325` LOC）分別在播放清單頁與工程維護頁重複掛載了搜尋建單元件（`#studio-omni-mount`、`#ytlite-curation-card`）。

本設計依 IDEF0 `A1`–`A4` 進行受眾分層重構：
- **A1 (`L1-ShellNav`)**：`views_shell.py`、`sidebar_nav.js`、`app.js`、`style_base.css`、`web_app.py`
- **A2 (`L2-PagesSplit`)**：`remote_page.py`、`remote_ctrl.js`、`settings_page.py`、`settings_ctrl.js`、`playback_studio.js`、`views_pages.py`
- **A3 (`L3-InfoViews`)**：`info_page.py`、`info_ctrl.js`、`dashboard.js`、`ytlite.js`
- **A4 (`L4-SecurityAndTests`)**：`media_prefs_routes.py`、`ytlite_routes.py`、`web_app.py`、`views_pages.py`

![IDEF0 A0](idef0.A0.svg)
![GRAFCET](grafcet.svg)

## Goals / Non-Goals
### Goals
- 側邊欄清楚切分為 **使用者功能**（最上層預設展開）、**系統設定**（可摺疊 `<details>`）、**系統資訊**（最深唯讀 `<details>`）。
- 操作頁（`/portal/`、`/portal/remote`、`/portal/media`）完全移除頁首 `#routing-card`、`#mqtt-status-meta` 與 P50/P95/錯誤遙測 `<details>` 佔位。
- `/portal/media#playlists` 移除 `#studio-omni-mount` 與 `📌` 共用快取按鈕；`/portal/ytlite` 移除 `#ytlite-curation-card`。
- 嚴格保持 CSP（零 `innerHTML`、零行內 `style=`）、所有模組 `<= 440` LOC、`overflowX=0`、`headerH <= 64`。

### Non-Goals
- 不改動底層語音管線（`h2asr`、`h2tts`、`nlu`）或資料庫 schema 版本。
- 不開放 `member` 帳號存取任何 `owner`-only 設定、BYOK 共享資源或 NFS 快取控制。

## Decisions

### DD-1: 三層受眾側邊欄與路由映射表（`A1`）
| 受眾分區 | 側欄項目 (`data-nav-key`) | 目標路由 | 角色與權限 | 原來源位置 |
| --- | --- | --- | --- | --- |
| **使用者功能** (預設展開) | 我的音箱總覽 (`dashboard`) | `/portal/` | 已登入使用者 | 原僅 `.brand` 連結 |
| **使用者功能** | 遙控與鬧鐘 (`remote`) | `/portal/remote` | 已登入使用者 | 拆出自 `/portal/settings` |
| **使用者功能** | 播放清單 (`media`) | `/portal/media#playlists` | `ytlite_entitled` 或 `owner` | 保留（移除 `#studio-omni-mount` 與 `📌`） |
| **使用者功能** | 音樂與節目探索 (`media_discover`) | `/portal/media#discover` | `ytlite_entitled` 或 `owner` | 保留為唯一找歌／貼歌單入口 |
| **使用者功能** | 常聽頻道與過濾 (`media_prefs`) | `/portal/media#prefs` | `ytlite_entitled` 或 `owner` | 保留 |
| **使用者功能** | 播放紀錄 (`media_history`) | `/portal/media#play-history` | `ytlite_entitled` 或 `owner` | 保留 |
| **使用者功能** | 對話紀錄 (`history`) | `/portal/history` | 已登入使用者 | 保留 |
| **系統設定** (`<details>` 收摺) | 音箱能力與語音引擎 (`settings`) | `/portal/settings` | 已登入使用者 | `Zero-AI`、`TTS`、重新配對與解綁 |
| **系統設定** | AI 人設與金鑰連線 (`settings_ai`) | `/portal/settings?section=ai` | 已登入使用者 | 裝置 AI 人設 (`#panel-llm`) vs 帳號 BYOK (`#byok-card`) |
| **系統設定** | AI 代理連線 (`agents`) | `/portal/agents` | 已登入使用者 | 保留 |
| **系統設定** | 家庭成員與權限 (`users`) | `/portal/users` | `owner`-only (`403` on member) | 保留 |
| **系統設定** | 媒體引擎參數與金鑰 (`ytlite`) | `/portal/ytlite#config` | `owner`-only (`403` on member) | 參數、Bearer Token 與共用快取策略 |
| **系統資訊** (最深 `<details>` 收摺) | 裝置連線與效能統計 (`info_devices`) | `/portal/info#devices` | 已登入使用者（僅自己綁定裝置） | `#routing-card`、`#mqtt-status-meta`、P50/P95/錯誤數 |
| **系統資訊** | 媒體服務健康與佇列監控 (`info_media`) | `/portal/info#media` | `owner`-only (`403` on member) | `yt-dlp`/`deno` 健康、探測、佇列、NFS 快取與稽核 |

- 若當前所在路由屬於「系統設定」或「系統資訊」，`sidebar_nav.js` 自動將該分區的 `<details>` 展開（`open = true`），確保使用者清楚知道目前所在層級；其餘時間進階分區預設收摺。

### DD-2: `/portal/remote` 獨立化與 `/portal/settings` 職責純化（`A2`）
- **Choice**: 新增 `baoserver/portal/remote_page.py`（`<= 140` LOC）與 `baoserver/portal/static/remote_ctrl.js`（`<= 160` LOC）承接 `#box-mqtt-remote-card`、`#box-playback-deck`、`#box-alarms-timers-card`、`#dnd_enabled`；`/portal/settings` 僅保留音箱選擇、暱稱、`#panel-zero-ai`、`#panel-tts` 及重新配對／解綁；`/portal/settings?section=ai` 清楚標示「裝置層級說話人設（`#panel-llm`）」與「帳號層級金鑰保管庫（`#byok-card`）」。
- **Compatibility**: 若外部舊連結（如書籤或測試）造訪 `/portal/settings#box-mqtt-remote-card` 或 `#panel-mqtt`，`settings_ctrl.js` 可在前端自動導向 `/portal/remote`（或由 `web_app.py` 提供清楚引導）。

### DD-3: 媒體探索單一入口與 `/portal/info` 唯讀集中化（`A2`, `A3`）
- `/portal/media#playlists` 移除 `#studio-omni-mount` 與 `📌` 共用快取按鈕，並加上「前往音樂與節目探索 →」導向 `#discover`。
- `/portal/ytlite` 移除 `#ytlite-curation-card` 與唯讀健康／佇列／稽核卡片，僅保留媒體引擎設定與 Service Bearer Token 管理（`#config`）。
- `/portal/info` 由 `info_page.py`（`<= 160` LOC）與 `info_ctrl.js`（`<= 260` LOC）驅動：
  - `#devices` 分頁僅查詢登入者自己的 `GET /api/portal/devices` 與 `GET /api/portal/devices/{devid}/status`（含 `routing`、`mqtt_status`、P50/P95、錯誤計數）。
  - `#media` 分頁僅在 `role == "owner"` 時輸出於 DOM 並開放呼叫 `/api/portal/admin/ytlite/status`、探測與共用 NFS 快取狀態端點；`member` 直接存取 `/portal/info?section=media` 必須 fail-closed 回傳 `403`。

### DD-4: `media_prefs_routes.py` 權限對齊與向後相容取捨（`A4`）
- **Entitlement Parity**: 審計發現 `media_prefs_routes.py` 的 `/api/portal/media/channels/search`、`/api/portal/media/channels/resolve` 與 `/api/portal/media/channels/{id}/preview` 呼叫 `ytlite_client` 卻未檢查 `require_ytlite_entitled(ctx)`（與 `ytlite_routes.py` L29-32 不一致）。實作時須補上 `require_ytlite_entitled(ctx)`（非授權 `member` 回傳 `403 YTLITE_PERMISSION_DENIED`），同時保留已儲存頻道／主題／封鎖字 CRUD 讓未開通成員可預先整理規則。
- **Compatibility Tradeoffs (Test Locks to Update)**:
  1. `test_v11_agents_onboarding.py`（L377, L407）目前斷言 `assertNotIn("nav-group-title", dash_html)` 與 `.nav-group-title` 不在 `style_base.css`，必須更新為驗證三層受眾分組（`使用者功能` / `系統設定` / `系統資訊`）。
  2. `test_v7_box_ui_api.py`（L197）與 `test_portal_voices_byok_ux.py`（L315）目前檢查 `/portal/settings` 含有 `#routing-card`、`#box-mqtt-remote-card`、`#box-alarms-timers-card`，必須拆分改為驗證 `/portal/remote`、`/portal/settings` 與 `/portal/info#devices`。
  3. `test_v11_ytlite_submodule.py`（L413-507）包含 `#ytlite-curation-root` 與 `#studio-omni-query` 的 mock 測試，須同步改為僅驗證 `/portal/media#discover`（單一探索入口）。
  4. `test_portal_onboarding_mqtt_ux.py`（L319）引用 `#mqtt-status-meta`，須對應調整至 `/portal/info#devices` 或更新 mock 目標。

## Risks / Trade-offs
- **既有測試鎖覆蓋面廣**：拆頁與移除重複元件會直接觸發上述 4 組舊測試斷言失敗，因此在 `tasks.md` 中將測試鎖更新與新端對端測試列為明確里程碑，與前後端重構同步交付。
- **靜態資源快取**：所有 HTML `<link>` / `<script>` 與 `app.js` 動態 `import()` 必須同步遞增 `?v=32`（由 `?v=31` 升級），避免瀏覽器快取舊版 `sidebar_nav.js` 或 `settings_ctrl.js`。

## Critical Files
- `baoserver/portal/views_shell.py` (`render_shell` 3-audience sidebar, `_ALLOWED_STATIC`, `?v=32`)
- `baoserver/portal/static/sidebar_nav.js` & `baoserver/portal/static/app.js`
- `baoserver/portal/static/style_base.css`
- `baoserver/portal/web_app.py` (`/portal/remote`, `/portal/info`, role guards)
- `baoserver/portal/remote_page.py` (new) & `baoserver/portal/static/remote_ctrl.js` (new)
- `baoserver/portal/info_page.py` (new) & `baoserver/portal/static/info_ctrl.js` (new)
- `baoserver/portal/settings_page.py` & `baoserver/portal/static/settings_ctrl.js`
- `baoserver/portal/views_pages.py` & `baoserver/portal/static/dashboard.js` & `baoserver/portal/static/playback_studio.js` & `baoserver/portal/static/ytlite.js`
- `baoserver/portal/media_prefs_routes.py` & `baoserver/portal/ytlite_routes.py`
