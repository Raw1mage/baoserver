# Specification: SSOT Playback State Machine & Real-Time Portal Synchronization

## Purpose

Establish a single, deterministic, per-device Single Source of Truth (`DevicePlaybackActor`) for `baoserver` playback and interrupt state, eliminating RAM/SQLite races, dead speaker telemetry, voice 4.5s deadline split-brain, unrecorded interruptions, and Portal UI optimistic-latch drift.

## Requirements

### Requirement: Per-Device Atomic Playback Actor
Every playback mutation, interrupt transition, telemetry reconciliation, and reconnect reset for a `devid` MUST execute inside a single per-device `threading.RLock` (`DevicePlaybackActor`), atomically updating RAM state, persisting to SQLite `device_playback_state` (`v13`), incrementing monotonic `state_seq` and `epoch_id`, and publishing an atomic snapshot to `PlaybackEventBus`.

#### Scenario: Concurrent Portal Play and Telemetry Update
- **WHEN** a Portal `play` request and an inbound `BoxStatus` report arrive concurrently for the same `devid`
- **THEN** the per-device `RLock` serializes both transitions, increments `state_seq` monotonically (`N -> N+1 -> N+2`), and guarantees RAM, SQLite, and SSE subscribers observe the identical final state.

### Requirement: Dual-Channel Preemption and Resume Policy
The FSM MUST separate persistent media queue state (`media_channel`: `idle | playing | paused | stopped | interrupted | error`) from foreground interrupt state (`interrupt_channel`: `none | wakeup | alarm_local | alarm_nag | tts_broadcast | mcp_voice`), preserving queue items, `current_index`, `interrupted_by`, and `resume_eligible` during preemption.

#### Scenario: Wakeup Preempts Playing Music and Resumes on No-Op End
- **WHEN** `media_channel` is `playing` and a `wakeup` (`ptc="200"`) arrives
- **THEN** `media_channel` transitions to `interrupted` with `interrupt_channel="wakeup"` and `resume_eligible=True`, and upon `wakeup_end` without a superseding media command it resumes `playing`.

### Requirement: Intent-Aware Debounced Firmware Telemetry Reconciliation
`baoserver/edge/nlu.py` and `baoserver/edge/nlu_transport.py` MUST extract `BizInverseControl.reportStatus` and `BizSpeaker.updateStatus` payloads (`item["slots"][0]["action"]`) and route them to `DevicePlaybackActor`, applying `action="1"` immediately (`playing`) and debouncing `action="0"` with a 2.5s intent-aware grace window suppressed during recent wakeup, `action=13` preload ack, or active interrupt windows.

#### Scenario: Last-Track EOF Detection via Periodic updateStatus
- **WHEN** the speaker finishes the last track without emitting `auto_next`, and a periodic 60s `BizSpeaker.updateStatus` (`action="0"`) or expected track-end timeout fires outside any suppression window
- **THEN** `DevicePlaybackActor` transitions `media_channel` from `playing` to `stopped` and broadcasts the updated snapshot over SSE.

### Requirement: Strict Abort-Before-Commit on Voice 4.5s Deadline
`baoserver/agent/ytlite_tool.py` and `baoserver/core/conversation.py` MUST validate `cancel_ev` and deadline margin inside the `DevicePlaybackActor` commit gate before mutating queue or SQLite state.

#### Scenario: Voice Deadline Expires Before Actor Commit
- **WHEN** `conversation.py` sets `cancel_ev` at the 4.5s deadline while `play_audio_program` is awaiting queue commit
- **THEN** the actor aborts the commit, leaves `media_channel` and SQLite unchanged, and prevents speaker filler text vs. UI `playing` split-brain.

### Requirement: Persistent SSE Stream and Monotonic Frontend Reducer
`GET /api/portal/devices/{devid}/playback/events` MUST stream persistent `text/event-stream` frames via `resp.stream` with `15s` heartbeats and `Last-Event-ID` support, and Portal JS modules MUST enforce `state_seq > lastAppliedSeq` with zero `playMap`/`devicePlayMap` optimistic latches.

#### Scenario: Stale HTTP Response Arrives After Newer SSE Snapshot
- **WHEN** an in-flight REST response with `state_seq=10` resolves after an SSE `snapshot` event with `state_seq=11` has already been applied
- **THEN** the frontend reducer discards the stale `state_seq=10` payload and retains `state_seq=11` UI state.

### Requirement: Nag Alarm Two-Step Open-Mic & Closed-Loop Listen Guard
`baoserver/edge/h2tts.py` MUST NOT attach `is_middle_result=1, is_timeout=1` to `answer.type="A"` responses, MUST trigger a follow-up `answer.type="T"` `open_mic=True` TTS prompt after audio `alarm_mode=nag` completion (guarded by active nag & `epoch_id`), and `AlarmNagScheduler` MUST track `nag_playing -> nag_listening -> nag_cooldown` so `next_nag_at` never preempts an active 12s VAD listen window.

#### Scenario: Audio Nag Completes and Opens Mic Without Premature Next Nag
- **WHEN** a YouTube/audio `alarm_mode=nag` finishes streaming via `ContentSession`
- **THEN** `h2tts.py` / `AlarmNagScheduler` pushes a follow-up `answer.type="T"` (`is_middle_result=1, is_timeout=1`) TTS prompt via `QuerySession` to open VAD, and delays `next_nag_at` until playback + 12s listen window completes.

## Acceptance Checks

- `DevicePlaybackActor` unit tests verify monotonic `state_seq`/`epoch_id`, dual-channel preemption/resume matrix, 4.5s `cancel_ev` abort-before-commit, and MQTT `CONNECT` reset (`playing`/`interrupted` -> `stopped`).
- `nlu.py` / `nlu_transport.py` tests verify `BizInverseControl.reportStatus` & `BizSpeaker.updateStatus` parsing (`action="0"/"1"`) and 2.5s intent-aware debounce suppression.
- `h2tts.py` / `alarm_scheduler.py` tests verify `answer.type="A"` omits `is_middle_result`/`is_timeout`, two-step `play_then_open_mic` follow-up TTS on audio nag completion, and closed-loop `nag_playing -> nag_listening -> nag_cooldown` listen-window guard (`>= duration + 12s`).
- `playlist_routes.py` / `http_server.py` tests verify persistent `resp.stream` SSE framing, `Last-Event-ID` replay, and `POST /playback/queue { action: "clear" }`.
- `RangeAudioProxy` tests verify 502/504 upstream failure transitions bound `(devid, epoch_id)` to `error`.
- Frontend JS unit/DOM checks verify `state_seq` monotonic guard, removal of `playMap`/`devicePlayMap`, accurate status badges, and `bao:playback-updated` dispatch.
