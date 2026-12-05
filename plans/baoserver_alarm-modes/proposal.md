# Proposal: 雙模式鬧鐘（報時型 announce vs 催促型 nag）

## Why
目前 `baoserver` 的本機鬧鐘（`box_alarms`）僅支援單一裝置端 `BizSchedule/setBigMaster` 觸發模式，音箱在排程時間播完一次即結束，且伺服器無法得知使用者是否已應聲起床。針對容易拖延的使用者，需要新增「催促型（`nag`）」鬧鐘模式：在排程時間開始反覆推送語音或鈴聲提醒，直到使用者開口應聲回應（喚醒或說話）或從入口網站手動停止為止；同時保留原本「報時型（`announce`）」播一次即止的行為。

## What Changes
1. **SQLite v12 雙模式與催促狀態持久化（`A1`）**：
   - 註：`migrations.py` 目前已實作至 `v11`（MCP Agent Onboarding），因此本計畫採用 **`v12`**（`apply_v12_migration`）。
   - 在 `box_alarms` 新增 `alarm_mode`（`'announce'|'nag'`，預設 `'announce'`）、`nag_interval_s`（預設 `60`，範圍 `15..300`）、`nag_max_attempts`（預設 `10`，範圍 `1..30`）、`override_dnd`（預設 `0`）。
   - 新增 `alarm_nag_state` 資料表持久化 `last_fired_minute`、`started_at`、`next_nag_at`、`attempt_count`、`acked_at`、`ack_reason`、`stop_reason`，確保重啟不重響同一分鐘、不遺失已應聲狀態。
   - `alarm_mode == 'nag'` 時不推送 `BizSchedule/setBigMaster`，若從 `announce` 切換為 `nag` 則補發 `cancelBigMaster` + `delete_alarm` 清理音箱端舊槽位。
2. **伺服器催促排程與勿擾守門（`A2`）**：
   - 新增 `baoserver/portal/alarm_scheduler.py`（`<= 350` LOC）並掛載於 `PortalRuntime` 生命週期（`runtime.py`）。
   - 以 `Asia/Taipei` 本地時間比對 `HH:MM` 與 `repeat_mask`，在首響與每次重播前檢查 `settings.dnd_config`（預設於勿擾時段靜音擋下，除非 `override_dnd=True`），並於達到 `nag_max_attempts` 時自動結束。
3. **開麥催促推播與雙軌語音應聲停止（`A3`）**：
   - 透過 `push_audio_to_speaker(..., open_mic=True)` 與 `h2tts.py` `/text-asr/v1` 回應 `IntentProtocol` 帶入 `is_middle_result = 1` 與 `is_timeout = 1`（並嚴格確保催促語音文字不含 `"确认"`），讓音箱播完催促音訊後自動開麥約 10 秒等待使用者直接開口應聲。
   - 雙軌應聲停止（免配額、Zero-AI 優先）：`h2asr.py` 收到 `ptc == "200"` 喚醒包，或 `nlu_dispatch.py` / `zero_ai_dispatch.py` 收到任何非靜音、非 ghost filler 之真實語音，皆立即結束該 `devid` 所有未應聲之催促會話；純應聲詞（如「知道了／好／停／收到／我起來了」）直接回覆簡潔確認語音，一般指令則靜默應聲後照常執行原指令。
4. **入口網站手動停止與設定控制（`A4`）**：
   - 新增 `POST /api/portal/devices/{devid}/alarms/{alarm_id}/ack` 並於鬧鐘列表回傳 `active_nags`。
   - 抽出 `baoserver/portal/static/box_alarms_nag_ui.js`（`<= 200` LOC），維持 `box_alarms.js <= 500` LOC，提供模式切換、間隔／次數／無視勿擾設定與進行中催促橫幅及停止按鈕。

## Capabilities
- `announce` 報時型鬧鐘維持裝置端 `setBigMaster` 單次觸發，離線仍可靠。
- `nag` 催促型鬧鐘由伺服器排程透過 `action=13` 反覆提醒，預設每 `60` 秒一次、上限 `10` 次。
- 支援音箱自動開麥、雙軌語音應聲停止（喚醒或任一非填充詞語音）及 Portal 手動停止。
- 勿擾時段自動保護，並支援個別鬧鐘設定 `override_dnd = True` 強制催促。

## Impact
- **資料庫**：新增 `apply_v12_migration`（`box_alarms` 擴充欄位與 `alarm_nag_state` 資料表）。
- **後端模組**：新增 `alarm_scheduler.py`（`<= 350` LOC）；調整 `migrations.py`、`box_controls.py`、`box_controls_routes.py`、`mqtt_routes.py`、`runtime.py`、`mqtt_push.py`、`h2tts.py`、`h2asr.py`、`nlu_dispatch.py`、`zero_ai_dispatch.py`（全部嚴格 `<= 800` LOC）。
- **前端模組**：新增 `box_alarms_nag_ui.js`（`<= 200` LOC），`box_alarms.js` 保持 `<= 500` LOC，零 `innerHTML` 與零行內 `style=`。
- **跨租戶安全**：所有排程與手動停止均依 `user_id` / `devid` 隔離；語音應聲僅清除該 `devid` 自身之未應聲催促。
