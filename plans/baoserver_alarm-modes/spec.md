# Specification: 雙模式鬧鐘（報時型 announce vs 催促型 nag）

## Purpose
將 `baoserver` 的 `box_alarms` 擴展為「報時型（`announce`・播一次）」與「催促型（`nag`・持續打擾直到應聲回應）」雙模式，並以 SQLite `v12` 持久化排程狀態、台北時間勿擾守門、自動開麥推播與雙軌 Zero-AI 語音應聲停止，確保可控且不耗盡 LLM 配額。

## Requirements

### Requirement: 雙模式鬧鐘資料模型與 v12 遷移（IDEF0 A1）
- `migrations.py` MUST provide idempotent `apply_v12_migration(db)` adding `alarm_mode`, `nag_interval_s`, `nag_max_attempts`, and `override_dnd` to `box_alarms`, plus creating `alarm_nag_state`.
- `box_controls.py` MUST validate `alarm_mode in {"announce", "nag"}`, `15 <= nag_interval_s <= 300` (default `60`), `1 <= nag_max_attempts <= 30` (default `10`), and `override_dnd` as bool (default `False`).
- `mqtt_push.build_alarm_push_sequence()` MUST emit no `setBigMaster` when `alarm_mode == "nag"`, and MUST emit `cancelBigMaster` + `delete_alarm` when transitioning from `announce` to `nag` or disabling/deleting.

#### Scenario: 切換報時型為催促型並驗證邊界
- WHEN 使用者將既有的 `announce` 鬧鐘更新為 `alarm_mode="nag"`、`nag_interval_s=60`、`nag_max_attempts=10`
- THEN `box_controls.py` 寫入 `v12` 欄位並清理既有 `setBigMaster`（發送 `cancelBigMaster` + `delete_alarm`），且不再推送新的 `setBigMaster`。

### Requirement: 伺服器催促排程與勿擾守門（IDEF0 A2）
- `AlarmNagScheduler` in `baoserver/portal/alarm_scheduler.py` MUST match enabled `nag` alarms against `Asia/Taipei` `HH:MM` and `repeat_mask`, deduplicating within the same minute via `alarm_nag_state.last_fired_minute`.
- Before starting or repeating a nag, `AlarmNagScheduler` MUST evaluate `settings.dnd_config` in `Asia/Taipei`; if inside DND and `override_dnd` is False, it MUST suppress firing (`status = "suppressed_dnd"`).
- `AlarmNagScheduler` MUST stop automatically once `attempt_count >= nag_max_attempts` (`status = "capped"`).

#### Scenario: 勿擾時段阻擋與次數上限收斂
- WHEN 台北時間位於裝置 `dnd_config` 區間且 `override_dnd=False`
- THEN 排程器將該次催促標記為 `suppressed_dnd` 且不推送音訊；若 `override_dnd=True` 則持續推播至最多 `nag_max_attempts` 次後標記為 `capped`。

### Requirement: 自動開麥推播與雙軌語音應聲（IDEF0 A3）
- `h2tts.py` `/text-asr/v1` MUST emit `is_middle_result = 1` and `is_timeout = 1` on `IntentProtocol` when `open_mic=True`, and nag prompt text MUST NOT contain `"确认"`.
- During an active unacked nag for `devid`, `h2asr.py` (`ptc == "200"`) AND `nlu_dispatch.py` (any non-silent, non-ghost-filler ASR utterance before LLM quota check) MUST immediately acknowledge and stop all active unacked nags for `devid`.
- `zero_ai_dispatch.py` MUST recognize explicit ack phrases (`知道了`, `收到`, `好`, `好了`, `停`, `停止提醒`, `閉嘴`, `我起來了`) with a concise confirmation reply; unrelated user commands MUST ack the nag silently and proceed normally.

#### Scenario: 喚醒或開口說話立即停止催促
- WHEN 音箱正處於催促狀態，使用者觸發 `ptc == "200"` 喚醒或於開麥後說出「知道了」或「今天天氣如何」
- THEN `AlarmNagScheduler` 立即將該裝置所有未應聲催促設為 `acked`；若為純應聲詞直接以 Zero-AI 回覆「好的，已停止提醒。」，若為一般指令則靜默停止催促並照常執行原指令。

### Requirement: Portal 手動停止與 UI（IDEF0 A4）
- `box_controls_routes.py` MUST expose `POST /api/portal/devices/{devid}/alarms/{alarm_id}/ack` enforcing device ownership (`assert_device_owner`) and return `active_nags` in `GET /api/portal/devices/{devid}/alarms`.
- `box_alarms_nag_ui.js` (`<= 200` LOC) and `box_alarms.js` (`<= 500` LOC) MUST render mode/cadence/cap/override_dnd inputs and an active nag stop banner using DOM APIs only (zero `innerHTML`, zero inline `style=`).

#### Scenario: 網頁端手動停止進行中催促
- WHEN 裝置擁有者於 Settings 頁面點擊進行中催促橫幅的「立即停止」按鈕
- THEN 前端呼叫 `POST /api/portal/devices/{devid}/alarms/{alarm_id}/ack` 回傳 `200 acked=true`，橫幅消失且不再重播。

## Acceptance Checks
1. All modified/created Python and JS files remain strictly `<= 800` LOC (`box_alarms.js <= 500`, `box_alarms_nag_ui.js <= 200`, `alarm_scheduler.py <= 350`).
2. Offline unit & integration tests (`baoserver/tests/test_alarm_modes.py`) pass for `v12` idempotency, `announce` vs `nag` MQTT cleanup, DND suppression & `override_dnd`, `nag_max_attempts` cap, `ptc == "200"` wake ack, ASR speech ack, `is_middle_result=1`/`is_timeout=1`, and Portal `/ack`.
3. Post-deploy live check on CT 510 / `000000000000001` verifies 1-turn open-mic behavior after nag audio playback.
