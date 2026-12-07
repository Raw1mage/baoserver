# Design: SSOT Playback State Machine & Real-Time Portal Synchronization

## Context

`baoserver` currently splits playback state across `MediaQueueManager` RAM (`baoserver/core/media_queue.py`), SQLite `device_playback_state` (`baoserver/portal/migrations.py:285-299`), MQTT control state (`baoserver/portal/mqtt_routes.py:129-171`), and optimistic browser caches (`baoserver/portal/static/global_playback_dock.js`). Eight verified root causes (`AUDIT-playback-ssot-fsm`) produce ghost `playing` states, split-brain speaker vs. UI behavior, and dropped firmware telemetry.

This design follows the IDEF0 functional decomposition (`idef0.json` `A0`: `A1` Event Ingestion, `A2` DevicePlaybackActor Arbitration, `A3` Atomic Persistence & Side-Effect Dispatch, `A4` Persistent SSE & Frontend Reducer) and GRAFCET control flow (`grafcet.json` `G0`, `S2`) to unify all playback and interrupt transitions under a single per-device **`DevicePlaybackActor`**.

## Goals / Non-Goals

### Goals
- Single Writer SSOT (`DevicePlaybackActor`) per `devid` with a single `RLock` covering RAM transition, atomic SQLite persistence, monotonic `state_seq`/`epoch_id` increments, and `PlaybackEventBus` publication.
- Dual-Channel Preemption (`media_channel` vs. `interrupt_channel`) with deterministic per-source resume policy.
- Repair inbound firmware telemetry (`nlu.py`, `nlu_transport.py`) with 2.5s intent-aware debouncing, 60s periodic `updateStatus` + expected-EOF detection, and `RangeAudioProxy` terminal error callbacks.
- Strict abort-before-commit inside the actor gate for 4.5s voice deadlines (`conversation.py`, `ytlite_tool.py`), plus LLM `media_control` wiring and `(devid, epoch_id)`-bound `_PENDING_YT_PREVIEWS`.
- True persistent `resp.stream` SSE (`http_server.py:118-135`) and monotonic `state_seq` frontend reducer with zero `playMap`/`devicePlayMap` latches.

### Non-Goals
- Modifying speaker APK firmware (`content/d.java`); instead, server-side EOF/timeout + periodic `updateStatus` reconciliation closes the gap.
- Changing non-playback Portal IA or unrelated multi-tenant auth boundaries.

## Decisions

### DD-1: Per-Device `DevicePlaybackActor` & Single `RLock` Commit Gate
- **Module**: `baoserver/core/playback_actor.py` (new, `<= 450` LOC) + `baoserver/core/playback_event_bus.py` (new, `<= 250` LOC).
- **Locking & Atomicity**: Each `devid` owns a `_DeviceSlot` containing one `threading.RLock`. All state mutations (`set_queue`, `play`, `pause`, `resume`, `stop`, `next`, `prev`, `jump`, `clear`, `mode`, `interrupt_start`, `interrupt_end`, `telemetry`, `proxy_error`, `eof_timeout`, `mqtt_connect_reset`) acquire the device's `RLock`, execute the FSM transition, persist atomically to SQLite **inside the same lock** (fixing `media_queue.py:218,281,303,337,354,365,387` where `_persist` ran outside `_lock`), increment `state_seq += 1` (and `epoch_id += 1` on queue/track/stream/reset changes), and fan out the immutable snapshot to `PlaybackEventBus`.
- **Non-Blocking Side-Effect Dispatch**: MQTT pushes (`publish_push_protocol`), audio URL prewarms, and TTS dispatches execute **after** releasing the `RLock`, carrying `(devid, epoch_id, intent_id)`. Any late callback or `_PENDING_YT_PREVIEWS` entry whose `epoch_id != current.epoch_id` is discarded (`PLAYBACK_EPOCH_STALE`).
- **TTL Eviction Fix**: `MediaQueueManager._evict_locked` must never resurrect `playing` from SQLite on re-hydration; expired active queues transition via the actor to `stopped` (`play_state="stopped"`, `media_state="stopped"`).

### DD-2: Dual-Channel Preemption (`media_channel` vs. `interrupt_channel`) & Resume Policy
- `media_channel`: `idle | playing | paused | stopped | interrupted | error`
- `interrupt_channel`: `none | wakeup | alarm_local | alarm_nag | tts_broadcast | mcp_voice`
- When `interrupt_channel` becomes active while `media_channel == "playing"`, the actor transitions `media_channel -> "interrupted"`, records `interrupted_by = interrupt_channel`, preserves `playlist_id`, `tracks`, `current_index`, and `play_mode`, and sets `resume_eligible` per the policy table below:

| Interrupt Source | On Start (`media_channel == playing`) | `resume_eligible` | On End / Ack (`interrupt_channel -> none`) | Suppression / Notes |
|---|---|---|---|---|
| `wakeup` (`ptc="200"`) | `playing -> interrupted` | `True` | If `resume_eligible` & no new media cmd: `-> playing`; else `-> paused` | Suppresses `BoxStatus action="0"` for 3s. |
| `alarm_local` | `playing -> interrupted` | `True` | Dismiss/end: `-> playing` if `resume_eligible` | Preserves queue index. |
| `alarm_nag` | `playing -> interrupted` | `False` | On `nag_ack`: `-> paused` (user must explicitly resume) | Active nag listed in SSE `active_nags`. |
| `tts_broadcast` (`action=13`) | `playing -> interrupted` | `True` | After TTS window: `-> playing` if `resume_eligible` | Suppresses `BoxStatus action="0"` during TTS. |
| `mcp_voice` | `playing -> interrupted` | `False` (unless `resume_media=True`) | If MCP reply sets `play_url` -> new queue; elif `resume_media=True` -> `playing`; else `-> paused` | `llm_slot_dispatch.py:152-190`. |

### DD-3: Explicit State Transition Table

| Current `media_channel` | Event / Trigger | Guard | Next `media_channel` | `interrupt_channel` | Side Effects & Persisted Fields |
|---|---|---|---|---|---|
| `idle / stopped / paused / error` | `PORTAL_PLAY` / `LLM_PLAY` | `NOT cancel_ev.is_set()` & `tracks` non-empty | `playing` | `none` | `state_seq++`, `epoch_id++`, persist SQLite, SSE push, MQTT play URL push |
| `any` | `LLM_PLAY` (`ytlite_tool.py`) | `cancel_ev.is_set()` or deadline expired | *(unchanged)* | *(unchanged)* | Abort commit (`PLAYBACK_DEADLINE_ABORTED`), no DB/SSE mutation |
| `playing` | `PORTAL_PAUSE` / `MQTT_PAUSE` / `LLM_PAUSE` / `ALARM_PREVIEW_STOP` | — | `paused` | `none` | `state_seq++`, persist, SSE push, MQTT `pause` |
| `paused / interrupted` | `PORTAL_RESUME` / `MQTT_PLAY` / `LLM_RESUME` | queue non-empty | `playing` | `none` | `state_seq++`, `resume_eligible=0`, persist, SSE push, MQTT `play` |
| `playing / paused / interrupted / error` | `PORTAL_STOP` / `QUEUE_CLEAR` / `TTL_EVICT` | — | `stopped` (or `idle` if cleared) | `none` | `state_seq++`, `epoch_id++`, clear/keep queue per op, persist, SSE push, MQTT `pause` |
| `playing / paused` | `NEXT` / `PREV` / `JUMP` / `AUTO_NEXT` / `KEY_NEXT` / `KEY_PREV` | target index valid | `playing` | `none` | `state_seq++`, `epoch_id++`, update `current_index`, persist, SSE push, MQTT track push |
| `playing` | `AUTO_NEXT` / `EOF_TIMEOUT` / `UPDATE_STATUS_0` | at last track (non-repeat) & outside suppress window | `stopped` | `none` | `state_seq++`, `epoch_id++`, persist, SSE push |
| `playing` | `INTERRUPT_START` (`wakeup`/`alarm`/`nag`/`tts`/`mcp`) | — | `interrupted` | `<source>` | `state_seq++`, `interrupted_by=<source>`, `resume_eligible` per policy, persist, SSE push |
| `interrupted` | `INTERRUPT_END` | `interrupt_channel == <source>` | `playing` or `paused` | `none` | Per policy table above; `state_seq++`, persist, SSE push |
| `paused / stopped / interrupted` | `BOX_STATUS(action="1")` | — | `playing` | `none` | `state_seq++`, `last_speaker_report_at=now`, persist, SSE push |
| `playing` | `BOX_STATUS(action="0")` | outside 2.5s debounce & outside wakeup/preload/interrupt suppress window | `paused` (or `stopped` if 60s `updateStatus` at EOF) | `none` | `state_seq++`, `last_speaker_report_at=now`, persist, SSE push |
| `playing` | `RANGE_PROXY_ERROR` (502/504/410) | `callback.epoch_id == current.epoch_id` | `error` | `none` | `state_seq++`, `error_code`, persist, SSE push |
| `playing / interrupted` | `MQTT_CONNECT_READY` (`mqtt_server.py`) | fresh session `CONNECT` | `stopped` | `none` | Preserve queue & `current_index`; `state_seq++`, `epoch_id++`, persist, SSE push |

### DD-4: Inbound Firmware Telemetry Repair & Intent-Aware Debounce
- **`baoserver/edge/nlu.py:121-133`**: Fix `business_label(text, intent_raw)` so when `text` fails `LABEL_RX` (e.g. `"音箱"`), it extracts the real method name from `intent_raw[0]["intent"]` (e.g. `BizInverseControl.reportStatus`, `BizSpeaker.updateStatus`) instead of collapsing to `dom + ".*"`.
- **`baoserver/edge/nlu_transport.py:181-223`**: Parse `item["slots"][0]["action"]` (`"1"` -> `playing`, `"0"` -> `stopped/paused`), `action_key`, `volume`, `mic_status`, `bluetooth_status`, and `action_vod`. Route parsed reports to `DevicePlaybackActor.reconcile_box_status(devid, report)` (replacing `playlists.sync_playback_status` SQLite-only write).
- **Intent-Aware 2.5s Debounce**: `action="1"` applies immediately (`playing`). `action="0"` schedules a 2.5s debounced check and is suppressed if: (a) a wakeup (`ptc="200"`) occurred within the last 3s, (b) an `action=13` preload ack (`f(actionKey)`) occurred before playback start, or (c) `interrupt_channel != "none"`.
- **Last-Track EOF & Stream Failure**: Combine periodic 60s `BizSpeaker.updateStatus` (`action="0"`), expected track-end (`duration_sec + grace`) missing `auto_next` timer, and `RangeAudioProxy` terminal error callback (`range_proxy.py:669-687`, bound via token -> `(devid, epoch_id)`) to transition `playing -> stopped` / `error`.

### DD-5: SQLite `v13` Additive Migration (`baoserver/portal/migrations.py`)
- Add `apply_v13_migration(db)` (after current `v12`) using `table_columns(db, "device_playback_state")` idempotent `ALTER TABLE ADD COLUMN` checks for: `media_state`, `state_seq`, `epoch_id`, `interrupt_state`, `interrupted_by`, `resume_eligible`, `last_intent_id`, `last_source`, `last_speaker_report_at`, `error_code`.
- Maintain legacy `play_state` column (`CHECK(play_state IN ('playing','paused','stopped'))`) as a deterministic projection (`interrupted -> 'paused'`, `idle|stopped|error -> 'stopped'`) so existing queries never violate the `CHECK` constraint.

### DD-6: Persistent `resp.stream` SSE & Monotonic Frontend Reducer
- **`GET /api/portal/devices/{devid}/playback/events`** (`playlist_routes.py:246-255`): Replace 3s single-shot response with `PortalHttpResponse(status=200, stream=bus.subscribe(devid, last_event_id=...), content_type="text/event-stream; charset=utf-8")` leveraging `http_server.py:118-135` (`X-Accel-Buffering: no`, `Cache-Control: no-cache`, `Connection: close`).
- **Framing & Backpressure**: Initial `event: snapshot\nid: <state_seq>\ndata: <json>\n\n`, `: keepalive\n\n` every `15s`, `Last-Event-ID` replay/resync, per-subscriber bounded queue (`maxsize=32`, coalesce-latest on overflow), and `finally: unsubscribe()` on disconnect.
- **Missing Queue Clear & Side-Channel Unification**: Implement `POST /playback/queue { action: "clear" }` in `playlist_routes.py:321-337`; route `mqtt_routes.py:129-171` (`play`/`pause`/`stop`/`next`/`prev`/`tts_broadcast`) and `box_alarms.js:100` preview stop through `DevicePlaybackActor`.
- **Frontend Reducer**: In `global_playback_dock.js`, `playback_studio.js`, `ytlite_curation.js`, `media_channels.js`, `box_controls.js`, `box_alarms.js`:
  - Enforce `if (snap.state_seq <= lastAppliedSeq.get(devid)) return;`.
  - Remove `playMap` and `devicePlayMap` optimistic latches completely.
  - Render `"播放中 · "` ONLY when `media_state === "playing"`; render distinct badges for `paused` (`"已暫停 · "`), `interrupted` (`"已中斷 · "`), `stopped` (`"已停止 · "`), `error` (`"錯誤 · "`).
  - Add `state_seq` guard to dock volume slider; dispatch `bao:playback-updated` consistently across `ytlite_curation.js` and `media_channels.js`.

### DD-7: Voice 4.5s Deadline Gate, LLM `media_control`, & Preview Binding
- `baoserver/core/conversation.py:476-551` & `baoserver/agent/ytlite_tool.py:499-512`: Pass `cancel_ev` into `DevicePlaybackActor.commit_voice_queue(...)`; check `cancel_ev.is_set()` **inside** the per-device `RLock` before mutating RAM/SQLite.
- `baoserver/edge/h2tts.py:402-445`: Bind `_PENDING_YT_PREVIEWS` entries to `(devid, epoch_id)` so stale previews from prior epochs cannot fire.
- `baoserver/agent/llm_prompts.py:424-429`, `llm_gemini.py:169`, `llm_openai.py:148`: Wire `media_control` (`pause`, `resume`, `stop`, `next`, `previous`) to `DevicePlaybackActor` so `next`/`previous` step `media_queue` and return the next track `audio_url` instead of TTS-only fallback.

### DD-8: Nag Alarm Open-Mic & Closed-Loop Listen-Window Guard (`RCA-nag-alarm-open-mic-ack`)
- **DD-8a: Two-Step `play_then_open_mic` for Audio-Based `alarm_mode=nag`**:
  - Firmware `DefaultSession` (`l/a.java:37-40`, `o/b.java:82-90`, `content/d.java:285-297`) checks `isNeedEnableMicIntent` before `hasContentPlay`; attaching `is_middle_result=1, is_timeout=1` to `answer.type="A"` (`text=""`) routes to `QuerySession` and silently drops `answer.audio`, whereas `ContentSession` never opens the mic on audio completion.
  - **Fix**: Never attach `is_middle_result=1, is_timeout=1` to `answer.type="A"` in `baoserver/edge/h2tts.py:492-513` (`/text-asr/v1`). For audio-based `alarm_mode=nag` (YouTube/ringtone), play the audio cleanly via `ContentSession` first, and upon `RangeAudioProxy` stream EOF / playback completion (plus a short guard delay, fenced by active nag & device `epoch_id`), push a short follow-up TTS prompt (`push_tts_to_speaker(..., open_mic=True)` with `answer.type="T"`, `is_middle_result=1`, `is_timeout=1`, e.g., `"請說知道了關閉提醒"`) so `QuerySession` speaks and opens VAD cleanly.
- **DD-8b: Closed-Loop Nag Scheduling & Listen-Window Guard**:
  - `AlarmNagScheduler.tick()` (`baoserver/portal/alarm_scheduler.py:279,317-331`) previously scheduled `next_nag_at = now + interval_s` blindly at MQTT publish time; if the next `action=13` arrived during an active `WakeupSession`, firmware `InverseHandler` (`inversecontrol/a.java:132-136`) invoked `e.j().a(true)` (`force disableVad`), killing open-mic capture and looping nags.
  - **Fix**: Track nag phase inside `DevicePlaybackActor` / `AlarmNagScheduler` (`nag_playing -> nag_listening -> nag_cooldown`) and anchor `next_nag_at` **after** playback + 12s listen-window completion (enforcing an effective floor `>= playback/TTS duration + 12s listen window`) so `action=13` never preempts an active `WakeupSession` VAD window.
- **DD-8c: Open-Mic & Ack Observability**:
  - Emit structured logs in `baoserver/edge/h2tts.py` (`/text-asr/v1`: `open_mic` hit/miss, `answer.type`, `is_middle_result`, `is_timeout`) and `baoserver/edge/h2asr.py` (`ptc` + `asr_speech` nag ack outcome) to verify live `TalkEnableVad()` (`ptc="309"`) speech capture.

## Risks / Trade-offs

- **Persistent SSE Thread Count**: Each open browser tab holds one `http_server.py` worker thread while streaming; mitigated by `ThreadingHTTPServer` (`daemon_threads=True`), `15s` keepalive, clean `BrokenPipeError` exit, and single `EventSource` per active `devid` in `global_playback_dock.js`.
- **Debounce Window Tuning (2.5s)**: Too short risks false `paused` during speaker buffering; too long delays real hardware pause reflection. Made configurable via `PlaybackActorConfig.box_status_debounce_s = 2.5`.

## Critical Files

- `baoserver/core/playback_actor.py` (new) & `baoserver/core/playback_event_bus.py` (new)
- `baoserver/core/media_models.py`, `baoserver/core/media_queue.py`, `baoserver/core/conversation.py`
- `baoserver/edge/nlu.py`, `baoserver/edge/nlu_transport.py`, `baoserver/edge/h2tts.py`, `baoserver/edge/h2asr.py`, `baoserver/edge/mqtt_server.py`
- `baoserver/providers/media/range_proxy.py`
- `baoserver/agent/ytlite_tool.py`, `baoserver/agent/llm_prompts.py`, `baoserver/agent/llm_gemini.py`, `baoserver/agent/llm_openai.py`, `baoserver/agent/llm_slot_dispatch.py`
- `baoserver/portal/migrations.py`, `baoserver/portal/playlists.py`, `baoserver/portal/playlist_routes.py`, `baoserver/portal/mqtt_routes.py`, `baoserver/portal/alarm_scheduler.py`, `baoserver/portal/http_server.py`
- `baoserver/portal/static/{global_playback_dock.js,playback_studio.js,ytlite_curation.js,media_channels.js,box_controls.js,box_alarms.js}`
