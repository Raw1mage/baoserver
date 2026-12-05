# Design: 雙模式鬧鐘（報時型 announce vs 催促型 nag）

## Context
目前 `baoserver` 的 `box_alarms`（`baoserver/portal/box_controls.py`，`474` LOC）支援 `default`、`youtube`、`tts` 三種鈴聲類型，皆透過 `BizSchedule/setBigMaster` 寫入小豹音箱本機槽位。由於 `baoserver/edge/mqtt_server.py` 沒有來自音箱的響鈴或關閉上報事件，單靠 `setBigMaster` 無法實現「未應聲前持續催促、應聲即停」的行為。

本設計將鬧鐘行為拆分為 `announce`（報時型・播一次）與 `nag`（催促型・持續打擾直到應聲回應），並以 IDEF0 `A1`–`A4` 嚴格分層：
- **L1 Store (`A1`)**：`migrations.py` (`v12`)、`box_controls.py`、`mqtt_routes.py`、`mqtt_push.py`
- **L2 Scheduler (`A2`)**：`alarm_scheduler.py`、`runtime.py`、`settings.py`
- **L3 Voice Edge (`A3`)**：`h2tts.py`、`h2asr.py`、`nlu_dispatch.py`、`zero_ai_dispatch.py`
- **L4 Portal UI (`A4`)**：`box_controls_routes.py`、`box_alarms.js`、`box_alarms_nag_ui.js`

![IDEF0 A0](idef0.A0.svg)
![IDEF0 A2](idef0.A2.svg)
![GRAFCET](grafcet.svg)

## Goals / Non-Goals
### Goals
- 支援 `alarm_mode`（`announce` | `nag`），`announce` 維持本機 `setBigMaster` 單次播放；`nag` 由伺服器排程反覆推送 `action=13` 音訊。
- 預設催促間隔 `nag_interval_s = 60`（允許 `15..300`）、最大次數 `nag_max_attempts = 10`（允許 `1..30`），達上限即乾淨收斂停止。
- 勿擾時段（`settings.dnd_config`，台北時間）預設擋下催促，除非鬧鐘明確設定 `override_dnd = True`。
- 催促提示回覆附帶 `is_middle_result = 1` + `is_timeout = 1` 自動開麥（確保文字不含 `"确认"`），並支援喚醒包 `ptc == "200"` 與非填充詞 ASR 語音雙軌即時停止催促，且免 LLM 配額。
- 提供 Portal 手動 `ack` API 與 UI 進行中催促橫幅。

### Non-Goals
- 不實作音箱硬體端離線催促（`nag` 模式依賴伺服器與音箱 MQTT 連線）。
- 不修改或新增小豹音箱 APK 韌體。

## Decisions

### DD-1: SQLite `v12` Schema Migration（非 `v11`）與 `alarm_nag_state` 持久化（`A1`）
- **Choice**: `baoserver/portal/migrations.py` 目前已存在 `apply_v11_migration`（MCP Agent Onboarding），因此本計畫新增冪等 **`apply_v12_migration`**：
  - `box_alarms` 新增欄位：`alarm_mode TEXT NOT NULL DEFAULT 'announce'`、`nag_interval_s INTEGER NOT NULL DEFAULT 60`、`nag_max_attempts INTEGER NOT NULL DEFAULT 10`、`override_dnd INTEGER NOT NULL DEFAULT 0`。
  - 新增 `alarm_nag_state` 資料表（`alarm_id TEXT PRIMARY KEY REFERENCES box_alarms(alarm_id) ON DELETE CASCADE`, `devid`, `user_id`, `status` (`idle|nagging|acked|capped|suppressed_dnd`), `last_fired_minute`, `started_at`, `next_nag_at`, `attempt_count`, `acked_at`, `ack_reason`, `updated_at`）。
- **Why**: 避免與現有 `v11` 衝突；將 `last_fired_minute` 與 `acked_at` 持久化於 SQLite，確保 `baoserver` 重啟後不會在同一分鐘重複響鈴，也不會因重啟遺失已應聲狀態。

### DD-2: 純伺服器端 `nag` 排程，禁止雙寫 `setBigMaster`（`A1`, `A2`）
- **Choice**: 當 `alarm_mode == "nag"` 時，`mqtt_push.build_alarm_push_sequence()` 不會送出 `setBigMaster`；若鬧鐘從 `announce` 更新為 `nag`（或停用／刪除），則發送 `cancelBigMaster` + `delete_alarm` 清除裝置本機槽位。
- **Why**: 避免第 1 聲同時由本機 `setBigMaster` 與伺服器 `action=13` 疊音重播。`AlarmNagScheduler`（`baoserver/portal/alarm_scheduler.py`，`<= 350` LOC）以 `PortalRuntime` 守護執行緒（每 `2s` tick）檢查 `Asia/Taipei` `HH:MM` 與 `repeat_mask`，並呼叫 `push_audio_to_speaker(..., open_mic=True)` 推播 `/ainirobot/alarm/{alarm_id}.m4a`（若 `ringtone_type == "default"` 則推播預設提醒語音或靜態鈴聲 URL）。

### DD-3: 勿擾檢查與次數上限守門（`A2`）
- **Choice**: 每次首響啟動與重播前，呼叫 `settings.get_device_settings()` 讀取該 `devid` 之 `dnd_config`（`enabled`, `start_hhmm`, `end_hhmm`，支援跨午夜區間如 `23:00..07:00`）。若落於勿擾時段且 `override_dnd == False`，標記 `status = 'suppressed_dnd'` 並記錄日誌；若 `attempt_count >= nag_max_attempts`，標記 `status = 'capped'` 並停止。若音箱暫時離線（`not _is_broker_push_ready(broker, devid)`），略過本次推播但不崩潰，仍計入嘗試或等待下次 tick 至上限。

### DD-4: 開麥催促推播（`is_middle_result=1`, `is_timeout=1`）與雙軌 Zero-AI 應聲停止（`A3`）
- **Choice**:
  - `mqtt_push.push_audio_to_speaker(..., open_mic: bool = False)` 將 `open_mic` 傳入 `h2tts.register_pending_yt_preview()`；`/text-asr/v1` 回應組裝 `IntentProtocol` 時若 `open_mic=True`，強制設定 `ip["is_middle_result"] = 1` 與 `ip["is_timeout"] = 1`，並確認提示語文字不包含 `"确认"`，讓小豹音箱播完後自動開麥約 10 秒。
  - **雙軌應聲停止**：
    1. `h2asr.py` 收到 `ptc == "200"`（`wakeup_ack`）時，若 `nlu.PORTAL` 存在且有 `alarm_scheduler`，立即呼叫 `ack_active_nags_for_device(devid, reason="wake_ptc_200")`。
    2. `nlu_dispatch.py` 在 `resolve_llm_execution()` 配額檢查**之前**，先檢查該 `devid` 是否有未應聲之催促會話；對任何通過 `h2asr.py` 非靜音與非 `is_post_wakeup_ghost_filler` 門檻的真實語音，皆立即呼叫 `ack_active_nags_for_device(devid, reason="asr_speech")`。
    3. 若該語音符合 `zero_ai_dispatch.py` 純應聲詞（`知道了`、`收到`、`好`、`好了`、`停`、`停止提醒`、`閉嘴`、`我起來了`），直接回傳簡潔 Zero-AI 語音確認（如「好的，已停止提醒。」）並結束；若為其他正常指令（如問天氣），則靜默完成應聲後繼續執行原指令流程。
  - **Post-Deploy Live Check**: 實作完成部署至 CT 510 後，需於實機 `000000000000001` 進行 1 輪實測，驗證 `is_middle_result=1` + `is_timeout=1` 確實觸發音箱自動開麥收音。

### DD-5: Portal 手動停止 API 與前端模組拆分（`A4`）
- **Choice**: `box_controls_routes.py` 新增 `POST /api/portal/devices/{devid}/alarms/{alarm_id}/ack` 並於 `GET /alarms` 附帶 `active_nags`；前端將模式欄位與進行中催促橫幅抽出至 `baoserver/portal/static/box_alarms_nag_ui.js`（`<= 200` LOC），使 `box_alarms.js` 保持在 `<= 500` LOC 內。

## Risks / Trade-offs
- **音箱開麥旗標實機相容性**: `/text-asr/v1` 附帶 `is_middle_result=1`、`is_timeout=1` 係依 APK 逆向發現之 `QuerySession` 路徑設計，需於實作部署 CT 510 後進行 1 輪實機驗證；即使實機未自動開麥，使用者仍可透過 `小豹小豹`（`ptc=200`）或 Portal 按鈕停止催促，具完整降級備援。
- **伺服器重啟與離線視窗**: 若音箱在整個催促視窗皆離線，排程器將在達 `nag_max_attempts` 後乾淨結束，不會阻塞執行緒或累積無限重試。

## Critical Files
- `baoserver/portal/migrations.py` (`apply_v12_migration`)
- `baoserver/portal/box_controls.py` (`alarm_mode`, `nag_interval_s`, `nag_max_attempts`, `override_dnd`)
- `baoserver/portal/alarm_scheduler.py` (new, `AlarmNagScheduler`)
- `baoserver/portal/runtime.py` (wire `alarm_scheduler`)
- `baoserver/portal/mqtt_routes.py` (`try_push_alarm` mode cleanup)
- `baoserver/portal/box_controls_routes.py` (`POST .../ack` & `active_nags`)
- `baoserver/edge/mqtt_push.py` (`open_mic`, nag mode guard)
- `baoserver/edge/h2tts.py` (`is_middle_result=1`, `is_timeout=1`)
- `baoserver/edge/h2asr.py` (`ptc == "200"` ack hook)
- `baoserver/edge/nlu_dispatch.py` & `baoserver/edge/zero_ai_dispatch.py` (pre-LLM dual-track voice ack)
- `baoserver/portal/static/box_alarms.js` & `baoserver/portal/static/box_alarms_nag_ui.js`
