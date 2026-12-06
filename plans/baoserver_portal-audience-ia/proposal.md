# Proposal: XiaoBao Portal 三層受眾導向資訊架構重構

## Why
目前 XiaoBao Portal 的側邊導覽與頁面結構將「日常使用功能」、「進階系統微調」與「唯讀系統資訊」混置於同一層級：
1. `/portal/settings` 同時塞入日常遠端遙控／廣播／播放遙控台／鬧鐘／倒數／勿擾與頁首 `#routing-card` 狀態卡、Zero-AI 與 TTS 引擎微調。
2. `/portal/media#playlists` 內含重複的 `#studio-omni-mount` 搜尋器與僅管理員應看到的共用媒體快取固定按鈕（`📌`），而 `/portal/ytlite` 也混入了面向使用者的 `#ytlite-curation-card` 搜尋建單區塊。
3. 唯讀系統資訊（`#routing-card`、`#mqtt-status-meta`、Dashboard 延遲／錯誤 `<details>`、`ytlite` 健康檢查與佇列／稽核紀錄）佔據了日常操作頁首與版面。

使用者明確裁定將 Portal 側邊欄與頁面全面重構為三個受眾導向分區：**使用者功能**（最上層優先展開）、**系統設定**（較深／可摺疊）、**系統資訊**（最深／唯讀且不佔頁首版面）。

## What Changes
1. **三層受眾側邊欄與新路由（`A1`）**：
   - `views_shell.py`、`sidebar_nav.js`、`style_base.css`、`app.js`、`web_app.py` 將扁平側欄拆分為三區：
     - **使用者功能**（預設展開）：我的音箱總覽（`/portal/`）、遙控與鬧鐘（`/portal/remote`）、播放清單（`/portal/media#playlists`）、音樂與節目探索（`/portal/media#discover`）、常聽頻道與過濾（`/portal/media#prefs`）、播放紀錄（`/portal/media#play-history`）、對話紀錄（`/portal/history`）。
     - **系統設定**（可摺疊 `<details>`）：音箱能力與語音引擎（`/portal/settings`）、AI 人設與金鑰連線（`/portal/settings?section=ai`）、AI 代理連線（`/portal/agents`）、家庭成員與權限（`/portal/users`，僅 `owner`）、媒體引擎參數與金鑰（`/portal/ytlite#config`，僅 `owner`）。
     - **系統資訊**（最深、可摺疊唯讀區）：裝置連線與效能統計（`/portal/info#devices`）、媒體服務健康與佇列監控（`/portal/info#media`，僅 `owner`）。
2. **日常操作頁拆分與重複元件移除（`A2`）**：
   - 新增 `remote_page.py` + `remote_ctrl.js`，將日常遙控、文字廣播、播放遙控台、本機鬧鐘、倒數計時器與勿擾時段移至 `/portal/remote`。
   - `/portal/settings` 專注於 `Zero-AI`／`TTS`／重新配對與解綁；`?section=ai` 清楚區分裝置層級 AI 人設（`#panel-llm`）與帳號層級 BYOK／cURL／Relay／Vertex（`#byok-card`）。
   - `/portal/media#playlists` 移除 `#studio-omni-mount` 與 `📌` 共用快取按鈕；`/portal/ytlite` 移除 `#ytlite-curation-card`。
3. **唯讀系統資訊集中化（`A3`）**：
   - 新增 `info_page.py` + `info_ctrl.js`，集中顯示 `#routing-card`、MQTT 連線、P50/P95 延遲、錯誤統計（`#devices`）及 `yt-dlp`/`deno` 健康、探測、佇列、NFS 快取狀態與稽核（`#media`，僅 `owner`），並自 Dashboard 與 `/portal/settings` 頁首移除佔版面的唯讀資訊。
4. **權限對齊與測試鎖更新（`A4`）**：
   - 保持 `require_owner`（403）於所有僅限管理員之路由與 `/portal/info#media`；補齊 `media_prefs_routes.py` 即時 YouTube 頻道搜尋／解析／預覽端點的 `require_ytlite_entitled(ctx)` 權限一致性。
   - 更新舊扁平側欄與 DOM 順序測試鎖（`test_v11_agents_onboarding.py`、`test_v7_box_ui_api.py`、`test_v11_ytlite_submodule.py`、`test_portal_voices_byok_ux.py` 等），並新增 `test_portal_audience_ia.py` 與 Playwright 手機／桌面 CDP 檢查。

## Capabilities
- 使用者登入後優先看到日常操作與媒體功能，不受系統參數與遙測資訊干擾。
- 進階微調與唯讀系統診斷分層收摺，降低誤觸風險並釋放操作頁首版面。
- 嚴格執行多租戶與角色隔離（`member` 看不到 `owner`-only 設定與共用 NFS 快取維護）。

## Impact
- **後端新增／調整**：新增 `remote_page.py`（`<= 140` LOC）、`info_page.py`（`<= 160` LOC）；調整 `views_shell.py`、`views_pages.py`、`settings_page.py`、`web_app.py`、`media_prefs_routes.py`、`ytlite_routes.py`（全數 `<= 440` LOC）。
- **前端新增／調整**：新增 `remote_ctrl.js`（`<= 160` LOC）、`info_ctrl.js`（`<= 260` LOC）；調整 `sidebar_nav.js`、`app.js`、`playback_studio.js`、`ytlite.js`、`settings_ctrl.js`、`dashboard.js`、`style_base.css`（全數 `<= 420` LOC，嚴格零 `innerHTML` 與零行內 `style=`，`?v=` 版本遞增）。
- **測試與向後相容**：更新既有扁平側欄／頁面順序測試鎖，保留 `/portal/settings#box-mqtt-remote-card` 等舊錨點導向或相容提示，並驗證 Playwright `overflowX=0` 與 `headerH <= 64`。
