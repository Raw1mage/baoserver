# 小豹音箱再生計畫（BAOBAO）

小豹AI音箱原本要靠原廠雲端才能聽懂話、回答問題，原廠雲端停擺後，它就成了一台沒人管的「無主」音箱。本案把這台音箱接回我們自己架設的伺服器 baoserver，讓它改用我們自己選的語音辨識、語言模型與語音合成。換句話說，硬體還是那顆小豹，背後的腦袋換成自己的；從此要加什麼智慧家庭功能，由家裡的人決定，不必等廠商。

## 怎麼做到的

1. 音箱端改道與韌體修補。基礎模式只改音箱的系統 hosts 檔與自簽系統憑證，將原廠網域指向本地伺服器，不更動原廠 App（程序與回復步驟記在 [docs/device-access.md](docs/device-access.md)，最早的仿製伺服器在 `server/replica/`）。若要解決原廠 App 的語音喚醒與麥克風缺陷，則可進一步啟用下方的 Path B 實機線上刷寫管線。
2. 入口分流。`baoserver/edge/mux.py` 在單一連接埠上依 TLS 的 SNI 與 ALPN 分流，語音上行交給 `baoserver/edge/h2asr.py`，語音下行交給 `baoserver/edge/h2tts.py`，意圖請求交給 `baoserver/edge/nlu.py`。
3. 聽懂與回答。語音辨識走 `baoserver/providers/speech.py`（本地）或 `baoserver/providers/stt/openai_whisper.py`；固定指令（音量、時間、睡眠計時）由 `baoserver/core/rules.py` 與 `baoserver/core/zero_ai_extra.py` 直接處理，不經語言模型；其餘對話交給 `baoserver/agent/llm_direct.py` 呼叫使用者自己的模型金鑰。
4. 說出來。語音合成走本地的 `baoserver/providers/tts/sherpa_vits.py` 或雲端引擎，再由 `h2tts.py` 編成音箱能播的格式。
5. 主動推播。`baoserver/edge/mqtt_server.py` 扮演原廠的推播服務，伺服器可以主動叫音箱播音樂、說話、設鬧鐘。
6. 管理後台。`baoserver/portal/web_app.py` 提供網頁後台，家人登入後各自管理自己的音箱、金鑰、歌單與鬧鐘，資料彼此隔離。

## 實機線上刷寫 APK 的重大技術突破（Path B 防磚管線）

原廠 `xiaobaoTWSpeaker.apk` 在推播鬧鐘或語音提示結束後自動開麥（`open_mic`）時，存在三項原生缺陷：`main` 與 `:asr` 雙行程狀態分裂導致重複開麥與語音辨識崩潰、提示音尚未播完便提前啟動 VAD 造成截斷、以及靜音未說話時誤報「語速太慢」錯誤提示。過去不改原廠 APK 只能單向播報，無法實現真正的免喚醒詞多輪語音回覆。

本案現已打通從反編譯、Smali 修補、模擬器驗證到實機防磚熱刷的完整工具鏈，並在實體小豹音箱上驗證成功：

1. 反編譯與確定性簽章。`scripts/apk/decompile.sh` 驗證原廠 APK 的 SHA-256 並解包為可修補的 Smali 樹；套用版本化補丁序列（`patches/0001-fix-asr-openasr-split-brain.patch`、`patches/0002-fix-blades-chime-vad-delay.patch`、`patches/0003-suppress-empty-decoder-slow-down-prompt.patch`）後，由 `scripts/apk/build.sh` 執行確定性打包、對齊與簽章，並寫出受檢核的 build manifest。
2. 離線模擬器回歸閘門。`scripts/emu/regression.sh` 在無網路的 ARM32 Android 模擬器中安裝候選 APK 並觀測運行（可設 `--observe 60` 進行 60 秒壓測），確認無 fatal crash、ANR 或原生函式庫載入異常後，才核發與 APK 雜湊綁定的通過憑證（receipt）。
3. 實機線上刷寫與資料保留。`scripts/device/failover-deploy.sh --reboot` 針對 Android 5.1.1 強化實作，部署前先檢查雙重憑證與 `/data` 剩餘空間，自動備份原廠 APK 與 `/data/data` 內的裝置綁定資料、喚醒詞模型，原子替換系統 App 並於重開機後自動還原重要資料。
4. 獨立開機自動回滾（DD-5）。`scripts/device/boot-failover-hook.sh` 掛載於系統啟動鉤子（`install-recovery.sh`），完全獨立於目標 APK 運作。若新版 APK 開機後未能在時限內寫入健康標記，重開機達兩次即自動將原廠 APK 與備份資料還原回 `/system`，確保實機零變磚風險。

## 情境功能

### 現在已可用

下列每一項都有已落地的程式碼，或對應計畫的狀態為 implementing、verified 或 living。

| 情境 | 依據 | 狀態 |
| --- | --- | --- |
| 音箱改連自家伺服器，原廠雲端不必存在 | `plans/cloud_server-replica`、`baoserver/edge/mux.py` | implementing |
| 用語音問時間、調音量、設睡眠計時，不經雲端模型即時回應 | `baoserver/core/rules.py`、`baoserver/core/zero_ai_extra.py` | 程式碼已落地 |
| 和音箱自由對話，由自己的模型金鑰回答 | `baoserver/agent/llm_direct.py`、`plans/baoserver_multi-tenant-layering` | implementing |
| 問天氣預報 | `baoserver/agent/tools/weather.py` | 程式碼已落地 |
| 網頁後台登入、綁定音箱、查對話紀錄 | `plans/baoserver_web-portal`、`baoserver/portal/pairing.py`、`baoserver/portal/history.py` | implementing |
| 每位家人的金鑰加密分開保存，互不外流 | `plans/baoserver_multi-tenant-layering`、`baoserver/portal/crypto.py` | implementing |
| 以 Google 帳號授權連結自己的雲端模型，並於授權後選擇 Vertex OAuth 對應的 GCP 專案 | `plans/baoserver_ai-vault-oauth-ux`、`baoserver/portal/oauth_routes.py`、`baoserver/portal/oauth_projects.py` | implementing |
| 原生 Gemini TTS 雲端語音合成與尾音靜音裁剪 | `baoserver/providers/tts/vertex_gemini.py`、`baoserver/providers/tts/pcm_postprocess.py`、`baoserver/edge/tts_silence.py` | 程式碼已落地 |
| 網頁後台與音箱雙向即時同步統一音量（0 到 10 刻度，寫入資料庫並支援 SSE 與語音同步） | `baoserver/portal/mqtt_store.py`、`baoserver/portal/mqtt_routes.py`、`baoserver/edge/nlu_dispatch.py` | 程式碼已落地 |
| 用說的點 YouTube 音樂，建立與匯入歌單 | `plans/baoserver_ytlite-core-submodule`、`plans/baoserver_playlist-ytlite-reuse`、`baoserver/providers/media/playlist_ingest.py` | verified |
| 管理 YouTube 播放引擎的開關與參數，不必重啟服務 | `plans/baoserver_ytlite-control` | verified |
| 家用網路儲存的共用音樂庫 | `plans/baoserver_shared-nfs-media-library` | verified |
| 單一服務即可對外提供後台與媒體 | `plans/baoserver_standalone-media` | verified |
| 從網頁讓音箱說出一段話 | `baoserver/portal/mqtt_routes.py` | 程式碼已落地 |
| 鬧鐘可選預設鈴聲、YouTube 音樂或語音播報 | `baoserver/portal/box_controls.py` | 程式碼已落地 |
| 催促型鬧鐘，沒回應就再叫一次 | `baoserver/portal/alarm_scheduler.py` | 程式碼已落地 |
| 免喚醒詞定時語音提醒，播報後自動開麥，說「知道了／關閉提醒」即停止 | `baoserver/portal/alarm_scheduler.py`、`baoserver/edge/zero_ai_dispatch.py`、`baoserver/edge/nlu_dispatch.py`、`patches/0001..0003` | 實機已驗證 |
| 實機線上刷寫 APK 與開機自動回滾防磚管線（Path B） | `plans/firmware_apk-mod-pipeline`、`scripts/apk/`、`scripts/emu/regression.sh`、`scripts/device/failover-deploy.sh`、`scripts/device/boot-failover-hook.sh` | 實機已驗證 |
| 讓自己慣用的 AI 助理透過 MCP 操作音箱、歌單與鬧鐘 | `plans/baoserver_mcp-agent-onboarding`、`baoserver/portal/mcp_tools.py` | verified |

### 未來可實現

以下皆為構想，尚未實作。每一項都標出它會沿用的現有元件。

| 構想 | 沿用的現有元件 |
| --- | --- |
| 長輩關懷問安，每天固定時間問一句「今天好嗎」，沒回應就通知家人 | 催促排程、對話紀錄 `history.py`、推播服務 `mqtt_server.py` |
| 小孩作息助理，起床、刷牙、出門的分段播報與音樂 | 鬧鐘、歌單 `playlists.py` |
| 家中廣播，從手機打一段字讓每台音箱同時說出 | 文字廣播 `mqtt_routes.py`、多音箱所有權 `devices.py` |
| 用語音控制燈、冷氣、電動窗簾 | 外部 AI 助理透過 MCP 工具 `mcp_tools.py` 接手語音回合 |
| 早晨簡報，天氣、行事曆與新聞摘要一次說完 | 天氣工具 `weather.py`、語言模型直連 `llm_direct.py` |
| 床邊故事，由語言模型即興編故事並用合成語音朗讀 | `llm_direct.py`、語音合成 `sherpa_vits.py` |
| 每位家人各自的語音與偏好 | 每人金鑰分層 `crypto.py`、媒體偏好 `media_prefs.py` |
| 斷網時仍可用的本地模式，報時、鬧鐘與音量照常運作 | 零 AI 規則 `rules.py`、本地語音辨識與合成 |

## 架構圖

全系統的功能分解（IDEF0 A0）。

![baoserver 系統架構總圖](docs/diagrams/baoserver-architecture-zh/idef0.A0.svg)

重構與驗證的流程（GRAFCET 主圖）。

![baoserver 重構流程](docs/diagrams/baoserver-architecture-zh/grafcet.svg)

| 圖 | 內容 |
| --- | --- |
| [A1](docs/diagrams/baoserver-architecture-zh/idef0.A1.svg) | 核心組態、網域模型與啟動入口 |
| [A2](docs/diagrams/baoserver-architecture-zh/idef0.A2.svg) | 音箱連線入口、語意分派與推播服務 |
| [A3](docs/diagrams/baoserver-architecture-zh/idef0.A3.svg) | 語音辨識、語音合成與 YouTube 串流 |
| [A4](docs/diagrams/baoserver-architecture-zh/idef0.A4.svg) | 智能代理、語言模型與語音工具 |
| [A5](docs/diagrams/baoserver-architecture-zh/idef0.A5.svg) | 多租戶資料庫、認證與媒體存放 |
| [A6](docs/diagrams/baoserver-architecture-zh/idef0.A6.svg) | 網頁後台與播放室 |
| [G6](docs/diagrams/baoserver-architecture-zh/grafcet.S6.svg) | 驗證子流程，冒煙測試、單元測試與差異紀錄 |

圖的原始描述檔是同目錄的 `idef0.zh.json` 與 `grafcet.zh.json`，英文規格原件在 `plans/baoserver_architecture/`。

## 部署與開發

- 部署到容器主機的步驟見 [deploy/lxc/README.md](deploy/lxc/README.md)。
- 音箱、網路路徑與伺服器模組的技術說明見 [docs/architecture.md](docs/architecture.md)。
- 各項功能的設計與任務在 `plans/`，每個子目錄的 `.state.json` 記錄目前階段。
- 早期的英文硬體偵察筆記移到 [docs/recon-notes.en.md](docs/recon-notes.en.md)。
