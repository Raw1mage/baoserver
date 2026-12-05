# Specification: baoserver_playback-studio

## Purpose

Deliver a unified speaker transport & navigation engine, SQLite `v10` multi-tenant playlist persistence, YouTube/channel ingestion pipeline, Pro Playback Studio UI (`/portal/media`) + Compact Now-Playing Remote Deck (`/portal/settings`), and voice/alarm cross-feature synergy.

## Requirements

### Requirement: Pillar 1 Unified Speaker Transport & Navigation Engine
`baoserver/edge/nlu.py` (`dispatch_turn`) SHALL handle `next_command`, `previous_command`, `key_next`, `key_previous`, and `auto_next` from `/intent/invoke` (even when `text=""`), hydrating `MediaQueueManager` from SQLite `device_playback_state` on cold RAM after restart. A generalized `action=13` `/text-asr/v1` Web-to-Speaker silent push helper (`answer.type="A", text=""`) SHALL trigger immediate speaker playback from any Web UI action. `BizInverseControl/reportStatus` and `BizSpeaker/updateStatus` plus `/ainirobot/yt/{token}.m4a` stream hits SHALL update `device_playback_state` and broadcast SSE/fast-sync snapshots to subscribed Portal clients.

#### Scenario: MQTT or hardware Next button advances speaker track
- **WHEN** the speaker sends `POST /intent/invoke` with `text=""` and `intent=[{"english_domain":"general_command","intent":"next_command"}]` (or `"key_next"`)
- **THEN** `dispatch_turn` resolves the next track from `MediaQueueManager` (hydrating from SQLite `v10` if RAM is empty) according to `play_mode` and returns `IntentProtocol` `domain="music"`, `intent="play_audio"`, `audio_url`, and `has_next`.

### Requirement: Pillar 2 SQLite v10 Multi-Tenant Persistence & Rich MediaQueueManager
`baoserver/portal/migrations.py` (`apply_v10_migration`) SHALL create `media_playlists`, `media_playlist_items`, `device_playback_state`, and `media_play_history`. `MediaQueueManager` (`baoserver/core/media_queue.py`) SHALL support `play_mode` (`sequential`, `repeat_all`, `repeat_one`, `shuffle`), `insert_next`, `append`, `reorder`, `jump_to`, `remove`, and `play_state` (`playing`, `paused`, `stopped`), persisting state transitions to SQLite `v10`.

#### Scenario: Repeat-one vs shuffle navigation
- **WHEN** `device_playback_state.play_mode` is `"repeat_one"` and `auto_next` arrives
- **THEN** `MediaQueueManager` returns the current track without advancing `current_index`; when `"shuffle"`, it selects the next unplayed track in the deterministic shuffle order.

### Requirement: Pillar 3 YouTube & Channel Ingestion Pipeline
`baoserver/providers/media/playlist_ingest.py` SHALL resolve YouTube Playlist URLs (`list=PL...` with continuation for `>100` items and `RD...` Mix handling), single video URLs, batch newline/M3U imports, and channel playlists, extracting `lengthSeconds` durations, deduplicating `video_id`s, filtering against `user_media_blocks`, and pre-warming the next track's `googlevideo` URL in `range_proxy.py`.

#### Scenario: Import >100-item YouTube playlist URL
- **WHEN** an authenticated user submits `https://www.youtube.com/playlist?list=PL...` with 125 items
- **THEN** `PlaylistIngestor` resolves all available items (respecting `ytdlp` limits, `clen` `bytes=0-0` fallback, and `user_media_blocks`), normalizes thumbnails to `https://i.ytimg.com/vi/{vid}/hqdefault.jpg`, and persists them into `media_playlist_items`.

### Requirement: Pillar 4 Pro Playback Studio UI & Compact Now-Playing Deck
Playback Studio (`playback_studio.js`, `playback_player.js`, `< 900` LOC each, zero `innerHTML`) SHALL plug into a **1-level flat Portal Navigation / Tree** (zero 2nd/3rd-level nested tab bars under Header or `/portal/media`, 1 click to switch peer views, zero duplicate controls) and provide:
- Multi-playlist sidebar/cards + Excel-style tracklist with drag/button reorder and Touch/Desktop multi-select (`Ctrl/Shift` + mobile `#select-mode-btn` + batch bar: `加入清單`, `下一首插播`, `刪除`, `設為鬧鐘鈴聲`).
- Discovery view (Search + Channel feeds + Topic feeds) where clicking any track builds an Implicit Dynamic Queue (`ytlite`-style).
- Live Speaker Queue Drawer + Browser `<audio>` Sticky Mini-Player Bar + Play History view.
The per-box Remote Control peer view (`box_playback_deck.js` inside `#box-mqtt-remote-card`) SHALL display Now Playing, Prev/Play/Pause/Next, Play Mode cycle button, Playlist quick-launch picker, and collapsible Up Next drawer without introducing nested sub-tabs.

#### Scenario: Clicking a track in Discovery builds an Implicit Dynamic Queue
- **WHEN** a user clicks track #3 in a Channel feed or Search result list and pushes it to a speaker
- **THEN** the backend initializes a dynamic queue containing the surrounding result list starting at index 2 (`0-based`) so speaker Prev/Next works immediately.

### Requirement: Pillar 5 Voice & Alarm Cross-Feature Synergy
`baoserver/agent/ytlite_tool.py` and `llm_direct.py` SHALL support voice `"播放 <清單名稱/別名>"` and voice play mode toggles (`"單曲循環"`, `"隨機播放"`, `"全部循環"`, `"順序播放"`). Any playlist track SHALL offer 1-click "設為鬧鐘鈴聲" binding to `box_alarms` (`ringtone_type="youtube"`). User playback UI remains strictly separated from owner-only `/portal/ytlite`.

#### Scenario: Voice playlist launch and play mode toggle
- **WHEN** an entitled user says "播放我的睡前音樂" followed by "開啟單曲循環"
- **THEN** `ytlite_tool.py` loads the matching `media_playlists` row (filtered by `user_media_blocks`) onto the speaker and switches `play_mode` to `"repeat_one"`.

## Acceptance Checks

- `plan-validate.ts plans/baoserver_playback-studio --target-state planned` exits 0 with zero errors.
- `specbase_diagram_validate` passes for both `idef0.json` and `grafcet.json`, with rendered SVGs present.
- Every `.py` and `.js` module planned in `tasks.md` remains `< 900` LOC with zero `innerHTML` / XSS sinks.
