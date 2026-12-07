# Tasks: SSOT Playback State Machine & Real-Time Portal Synchronization

## Tasks

### Milestone 1: SSOT Core Actor, SQLite `v13` Migration & EventBus
- [x] M1.1 Implement `apply_v13_migration(db)` in `baoserver/portal/migrations.py` adding `media_state`, `state_seq`, `epoch_id`, `interrupt_state`, `interrupted_by`, `resume_eligible`, `last_intent_id`, `last_source`, `last_speaker_report_at`, `error_code` to `device_playback_state`.
- [x] M1.2 Extend `baoserver/core/media_models.py` with `VALID_MEDIA_STATES`, `VALID_INTERRUPT_STATES`, and enriched `PlaybackSnapshot` fields (`state_seq`, `epoch_id`, `media_state`, `interrupt`, `error_code`).
- [x] M1.3 Create `baoserver/core/playback_event_bus.py` (`PlaybackEventBus`) with per-device subscriber queues (`maxsize=32`, coalesce-latest), `15s` keepalive framing, and `Last-Event-ID` support.
- [x] M1.4 Create `baoserver/core/playback_actor.py` (`DevicePlaybackActor`) with per-device `RLock` atomic RAM+SQLite commit, dual-channel FSM, and non-blocking side-effect dispatch guarded by `(devid, epoch_id)`.
- [x] M1.5 Refactor `baoserver/core/media_queue.py` so all `_persist` calls run inside `self._lock` and `_evict_locked` transitions expired active queues to `stopped` without resurrecting `playing`.
- [x] M1.6 Add unit tests for M1 (`DevicePlaybackActor` concurrency, monotonic `state_seq`/`epoch_id`, `v13` idempotent migration, `_evict_locked` no-resurrection, `PlaybackEventBus` backpressure).

### Milestone 2: Telemetry Pipeline, EOF/Error Detection & MQTT Reconnect Reset
- [x] M2.1 Fix `business_label()` in `baoserver/edge/nlu.py:121-133` to extract `intent_raw[0]["intent"]` for `BizInverseControl.reportStatus` and `BizSpeaker.updateStatus`.
- [x] M2.2 Update `baoserver/edge/nlu_transport.py:181-223` to parse `item["slots"][0]["action"]` (`"0"`/`"1"`), `action_key`, `volume`, `mic_status`, `bluetooth_status`, `action_vod` and route to `DevicePlaybackActor.reconcile_box_status()`.
- [x] M2.3 Implement 2.5s intent-aware debouncing (`action="0"` suppressed during recent wakeup `ptc="200"`, `action=13` preload ack, or active interrupt) + 60s `updateStatus`/expected-EOF `stopped` transition.
- [x] M2.4 Bind `RangeAudioProxy` (`baoserver/providers/media/range_proxy.py:669-687`) token -> `(devid, epoch_id)` terminal 502/504/410 error callback to `DevicePlaybackActor.report_stream_error()`.
- [x] M2.5 Wire `baoserver/edge/mqtt_server.py` (`on_device_ready_fn`) on fresh `CONNECT` to reset stale `playing`/`interrupted` -> `stopped` (preserving queue & `current_index`).
- [x] M2.6 Add unit/integration tests for M2 (NLU `reportStatus`/`updateStatus` parsing, 2.5s debounce & suppression windows, EOF timeout, `RangeAudioProxy` 502/504 -> `error`, MQTT `CONNECT` reset).

### Milestone 3: Voice 4.5s Deadline Gate, Interrupt Policy & LLM `media_control`
- [x] M3.1 Enforce `cancel_ev` / deadline check inside `DevicePlaybackActor` commit gate for `baoserver/core/conversation.py:476-551` & `baoserver/agent/ytlite_tool.py:499-512` (abort-before-commit).
- [x] M3.2 Wire `alarm_scheduler.py`, `h2tts.py:402-445` (`_PENDING_YT_PREVIEWS` bound to `(devid, epoch_id)`), and `llm_slot_dispatch.py:152-190` (`mcp_voice`) into `DevicePlaybackActor` dual-channel `interrupt_start`/`interrupt_end`.
- [x] M3.2b Implement DD-8a two-step `play_then_open_mic` in `baoserver/edge/h2tts.py:492-513` (omit `is_middle_result`/`is_timeout` on `answer.type="A"`; trigger follow-up `answer.type="T"` `open_mic=True` TTS prompt after audio nag EOF/completion guarded by active nag & `epoch_id`) + DD-8c structured logs in `h2tts.py` & `h2asr.py`.
- [x] M3.2c Implement DD-8b closed-loop nag scheduling (`nag_playing -> nag_listening -> nag_cooldown`) in `baoserver/portal/alarm_scheduler.py:279,317-331` & `DevicePlaybackActor`, anchoring `next_nag_at` after playback + 12s listen-window completion.
- [x] M3.3 Wire `baoserver/agent/llm_prompts.py:424-429`, `llm_gemini.py:169`, and `llm_openai.py:148` `media_control` (`pause`/`resume`/`stop`/`next`/`previous`) through `DevicePlaybackActor` so `next`/`previous` push the next track URL.
- [x] M3.4 Route `baoserver/portal/mqtt_routes.py:129-171` playback commands (`play`/`pause`/`stop`/`next`/`prev`/`tts_broadcast`) through `DevicePlaybackActor`.
- [x] M3.5 Add unit/integration tests for M3 (4.5s `cancel_ev` abort-before-commit, dual-channel preemption/resume matrix, `_PENDING_YT_PREVIEWS` epoch isolation, LLM `media_control` next/prev, DD-8a `play_then_open_mic` on `answer.type="A"` vs `"T"`, and DD-8b closed-loop nag listen-window guard).

### Milestone 4: Persistent `resp.stream` SSE & Monotonic Frontend Reducer
- [x] M4.1 Upgrade `GET /api/portal/devices/{devid}/playback/events` (`baoserver/portal/playlist_routes.py:246-255`) to persistent `resp.stream` SSE (`http_server.py:118-135`) and implement `POST /playback/queue { action: "clear" }`.
- [x] M4.2 Refactor `baoserver/portal/static/global_playback_dock.js` to enforce `state_seq > lastAppliedSeq`, remove `playMap`, fix status badges (`播放中 · ` only when `playing`), and sequence-guard the volume slider.
- [x] M4.3 Update `playback_studio.js`, `ytlite_curation.js`, `media_channels.js`, `box_controls.js`, and `box_alarms.js` to remove `devicePlayMap`, apply monotonic `state_seq`, dispatch `bao:playback-updated`, and route alarm preview stop through the SSOT actor.
- [x] M4.4 Add backend SSE streaming tests and frontend JS/DOM reducer tests (monotonic `state_seq` rejection, zero optimistic latches, `queue.clear`, `Last-Event-ID` reconnect).
