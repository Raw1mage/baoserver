# Proposal: Single Source of Truth (SSOT) Playback State Machine & Real-Time Portal Synchronization

## Why

`baoserver` currently exhibits severe playback state drift ("ghost playing", split-brain queue vs. speaker audio, UI toggle bounce-back, and unrecorded voice/alarm interruptions) across 8 verified root causes (`AUDIT-playback-ssot-fsm`):

1. **Dead speaker telemetry pipeline**: `baoserver/edge/nlu.py:121-133` (`business_label("音箱", intent_raw)`) strips `reportStatus`/`updateStatus` because `"音箱"` fails ASCII `LABEL_RX`; `baoserver/edge/nlu_transport.py:181-223` looks for `play_state`/`status` instead of firmware `item["slots"][0]["action"]` (`"1"`/`"0"`); and `baoserver/portal/playlists.py:546-561` (`sync_playback_status`) updates SQLite without updating `MediaQueueManager` RAM or notifying UI subscribers.
2. **Last-track EOF & `RangeAudioProxy` 502/504 ghost `playing`**: The speaker APK (`content/d.java:291-296`) does not emit a terminal EOF event on the last track, and `baoserver/providers/media/range_proxy.py:669-687` swallows upstream 502/504 errors without transitioning device playback state to `stopped`/`error`.
3. **3s single-shot fake SSE & optimistic UI latches**: `GET /api/portal/devices/{devid}/playback/events` (`baoserver/portal/playlist_routes.py:246-255`) returns a single-shot 3s poll instead of a persistent `resp.stream` SSE connection; `global_playback_dock.js:142,167,260,293` lacks monotonic `state_seq` guards, relies on optimistic `playMap`/`devicePlayMap` latches, renders `"播放中 · "` even when paused/stopped, and calls `POST /playback/queue { action: "clear" }` which is unimplemented on the backend.
4. **Side-channel playback bypasses**: Raw `/api/portal/devices/{devid}/mqtt/control` (`mqtt_routes.py:129-171`) and alarm preview stop (`box_alarms.js:100`) mutate speaker playback without transitioning the device queue state.
5. **Voice LLM `play_audio_program` 4.5s deadline split-brain**: `baoserver/core/conversation.py:476-551` and `baoserver/agent/ytlite_tool.py:499-512` check `cancel_ev` before `media_queue.set_queue(...)`, leaving a race window where the speaker receives deadline filler text while the queue/DB commits `playing`.
6. **Unrecorded interruptions & unbound previews**: Alarm/nag (`alarm_scheduler.py`), `action=13` TTS broadcasts (`h2tts.py:402-445`), and MCP voice takeovers (`llm_slot_dispatch.py:152-190`) preempt playing music without recording interruption/resume state, while `_PENDING_YT_PREVIEWS` lacks `(devid, epoch_id)` binding.
7. **LLM `media_control` no-op & broken `next`/`previous` TTS-only fallback**: `baoserver/agent/llm_prompts.py:424-429`, `llm_gemini.py:169`, and `llm_openai.py:148` emit `CommandAction` without stepping `media_queue` or pushing the next audio track URL.
8. **Unlocked RAM-vs-SQLite dual-write race & reconnect staleness**: `baoserver/core/media_queue.py` releases `self._lock` before calling `self._persist(dev, snap)` (`lines 218, 281, 303, 337, 354, 365, 387`), `_evict_locked` can resurrect stale `playing` state from SQLite on re-hydration, and `mqtt_server.py` (`on_device_ready_fn`) does not reset stale `playing`/`interrupted` on fresh MQTT `CONNECT`.

## What Changes

- Introduce a per-device **`DevicePlaybackActor`** (SSOT Playback FSM) backed by a single per-device `RLock` covering RAM state transitions, atomic SQLite persistence, monotonic `state_seq`/`epoch_id` increments, and in-process `PlaybackEventBus` publication.
- Implement **Dual-Channel Preemption + Optional Resume** separating `media_channel` (`idle | playing | paused | stopped | interrupted | error`) from `interrupt_channel` (`none | wakeup | alarm_local | alarm_nag | tts_broadcast | mcp_voice`) with an explicit per-source resume policy.
- Repair inbound firmware `BoxStatus` telemetry (`nlu.py`, `nlu_transport.py`) with **intent-aware debounced reconciliation**, periodic 60s `updateStatus` + EOF timeout detection, and `RangeAudioProxy` terminal error callbacks.
- Enforce **strict abort-before-commit** inside the actor commit gate for voice `play_audio_program` 4.5s deadlines, wire LLM `media_control` to the SSOT actor, bind `_PENDING_YT_PREVIEWS` to `(devid, epoch_id)`, and reset stale `playing`/`interrupted` -> `stopped` on MQTT `CONNECT`.
- Upgrade `GET /api/portal/devices/{devid}/playback/events` to true persistent **`resp.stream` SSE** (`http_server.py:118-135`), implement `POST /playback/queue { action: "clear" }`, and refactor Portal frontend (`global_playback_dock.js`, `playback_studio.js`, `ytlite_curation.js`, `media_channels.js`, `box_controls.js`, `box_alarms.js`) to use a monotonic `state_seq` reducer without `playMap`/`devicePlayMap` latches.

## Capabilities

- **Single-Writer Per-Device Playback FSM**: Atomic state transitions with monotonic `state_seq` and `epoch_id` fencing across all playback, voice, alarm, and telemetry paths.
- **Dual-Channel Preemption & Resume**: Deterministic `interrupted` state tracking and configurable post-interrupt resume vs. pause policy.
- **Real-Time Persistent SSE Synchronization**: Zero-polling `resp.stream` SSE push with heartbeat keepalive, `Last-Event-ID` support, and monotonic frontend reducer.
- **Telemetry & Stream Failure Reconciliation**: Intent-aware debounced firmware `BoxStatus` handling, last-track EOF detection, and `RangeAudioProxy` error transition.

## Impact

- **Database**: Additive idempotent SQLite migration (`v13`, following current `v12`) on `device_playback_state` (`state_seq`, `epoch_id`, `interrupt_state`, `interrupted_by`, `resume_eligible`, `last_intent_id`, `last_source`, `last_speaker_report_at`).
- **Backend (`baoserver/`)**: `core/playback_actor.py` (new), `core/playback_event_bus.py` (new), `core/media_models.py`, `core/media_queue.py`, `core/conversation.py`, `edge/nlu.py`, `edge/nlu_transport.py`, `edge/h2tts.py`, `edge/mqtt_server.py`, `providers/media/range_proxy.py`, `agent/ytlite_tool.py`, `agent/llm_prompts.py`, `agent/llm_gemini.py`, `agent/llm_openai.py`, `portal/migrations.py`, `portal/playlists.py`, `portal/playlist_routes.py`, `portal/mqtt_routes.py`, `portal/alarm_scheduler.py`.
- **Frontend (`baoserver/portal/static/`)**: `global_playback_dock.js`, `playback_studio.js`, `ytlite_curation.js`, `media_channels.js`, `box_controls.js`, `box_alarms.js`.
- **Plan Scope**: Authoring specification artifacts only under `plans/baoserver_playback-ssot-fsm/`; zero product code or CT 510 changes in this work order.
