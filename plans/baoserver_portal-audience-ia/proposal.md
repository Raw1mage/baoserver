# Proposal: XiaoBao Portal v2 全域頂部播放列與 2 群組 7 頁受眾架構

## Why
已部署的 `?v=32` 3 群組架構（`b9b4068`）雖已分離出 `/portal/remote` 與 `/portal/info`，但仍有兩項核心體驗問題：
1. **播放介面重複且佔位**：底部 `#playback-mini-player`、`/portal/remote` 的 `#box-mqtt-remote-card` + `#box-playback-deck` 分散重複，讓使用者在不同頁面間找不到單一穩定的音箱播放／音量／廣播入口。
2. **側邊欄過細碎**：3 群組展開後共 14 頁，其中「播放清單／探索／頻道／紀錄」與「音箱設定／AI 設定／代理」、「家庭成員／媒體引擎」各自佔用獨立側欄連結，增加手機切換成本。

使用者已拍板修訂為：**單一全域頂部黏性播放列（`#global-playback-dock`）+ 精簡 2 群組（`日常使用` / `設定與系統`，管理員上限 7 項）+ 頁內分頁整合**。

## What Changes
1. **全域頂部黏性播放列 `#global-playback-dock`（`A1`）**：
   - 固定於所有已登入頁面頂部 `.portal-topbar` 正下方，取代底部 `#playback-mini-player`，並移除 `/portal/remote` 的 `#box-mqtt-remote-card` 播放／音量／廣播及 `#box-playback-deck`；任何子頁皆不內嵌獨立播放／佇列面板。
   - **預設收摺（精簡單列）**：符合 Mobile Chrome Budget（`headerH <= 64px`、`topChromeH <= 140px`、`overflowX === 0`、觸控目標 `>= 44px`），包含音箱選擇器、目前曲目／狀態、播放/暫停/上一首/下一首、音量/靜音與展開按鈕。
   - **展開面板（重整預設關閉）**：顯示完整音箱播放佇列（點選跳播、移除、清除）、歌單快選一鍵投放，以及「快速文字廣播（TTS）」輸入送出；其中 YouTube 歌單／佇列與投放功能僅對 `ytlite_entitled or owner` 開放，而裝置綁定控制（音量、靜音、MQTT 播放控制、文字廣播）對所有擁有綁定音箱的登入者開放。
2. **精簡 2 群組側邊欄（管理員上限 7 項，`A1`–`A3`）**：
   - **群組 1：`日常使用`**（預設展開）：
     1. **我的音箱**（`/portal/`）
     2. **鬧鐘與排程**（`/portal/alarms`，`/portal/remote` 保留 302 相容轉址；僅含本機鬧鐘、倒數計時器與勿擾時段，零播放／廣播 UI）
     3. **音樂與歌單**（`/portal/media`，僅 `ytlite_entitled or owner` 可見；以頁內 4 分頁整合 `歌單 #playlists` / `探索 #discover` / `頻道過濾 #prefs` / `紀錄 #play-history`）
     4. **對話紀錄**（`/portal/history`）
   - **群組 2：`設定與系統`**（可摺疊 `<details>`）：
     5. **音箱與 AI 設定**（`/portal/settings`；以頁內 3 分頁整合 `音箱能力與語音 ?section=box|#box` / `AI 模型與金鑰 ?section=ai|#ai` / `AI 代理 (MCP) ?section=agents|#agents`，`/portal/agents` 保留相容轉址）
     6. **系統管理**（`/portal/admin`，僅 `owner` 可見與存取，`403 PORTAL_OWNER_REQUIRED`；以頁內 2 分頁整合 `家庭成員 #users` / `媒體引擎設定 #ytlite`，`/portal/users` 與 `/portal/ytlite` 保留 `require_owner` + `302` 相容轉址）
     7. **系統資訊**（`/portal/info`；`裝置狀態與效能 #devices` 嚴格限登入者自身音箱，`媒體服務健康 #media` 僅 `owner` 可見與存取）
3. **技術衛生、權限與測試鎖更新（`A4`）**：
   - 嚴格 CSP（零 `innerHTML`、零行內 `style=`）、分頁切換 `0px` 版面位移、事件驅動／SSE 更新（無失控輪詢）、靜態資源版本統一推進至 `?v=33`。
   - 列出並更新所有受影響測試鎖（`test_portal_playlist_routes_and_flat_ia.py`、`test_portal_audience_ia.py`、`test_v11_agents_onboarding.py`、`test_portal_playback_studio_js_e2e.py`、`test_portal_onboarding_mqtt_ux.py`、`test_v7_mqtt_broker.py`、`test_portal_ytlite_control.py`、`test_v7_box_ui_api.py`、`test_v6_users_media_prefs.py`、`test_personalized_voice_media.py`）並新增 Playwright 手機／桌面實機 CDP 驗證。

## Capabilities
- 全站統一單一頂部播放列，隨時切換音箱、看佇列、投歌單或發送文字廣播，且不重複佔用任何子頁版面。
- 側欄精簡至 2 群組最多 7 項，常用功能一眼直達，進階設定與系統管理以頁內分頁集中管理。
- 維持嚴格多租戶與管理員隔離，非授權成員無法存取 YouTube 佇列投放或系統管理頁。

## Impact
- **新增模組**：`alarms_page.py`、`admin_page.py`、`global_playback_dock.js`、`alarms_ctrl.js`、`admin_ctrl.js`。
- **更新模組**：`views_shell.py`、`web_app.py`、`settings_page.py`、`views_pages.py`、`info_page.py`、`sidebar_nav.js`、`app.js`、`settings_ctrl.js`、`media_prefs.js`、`style_base.css`、`style_studio.css`（全部 `<= 450` LOC）。
- **淘汰／相容**：`#playback-mini-player`（由 `#global-playback-dock` 取代）、`remote_page.py` / `remote_ctrl.js`（由 `alarms_page.py` / `alarms_ctrl.js` 取代）、`box_playback_deck.js` 與 `playback_player.js`（整併入 `global_playback_dock.js`）。
