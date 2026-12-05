# Tasks: baoserver_playback-studio

## Tasks

### Wave 1 — Persistence (v10) & Unified Speaker Transport Engine (`A1` + `A2`)
- [ ] T1 (A2): Implement `apply_v10_migration` in `baoserver/portal/migrations.py` (`media_playlists`, `media_playlist_items`, `device_playback_state`, `media_play_history`) and new `baoserver/portal/playlists.py` (`PlaylistStore` CRUD, reorder, playback state persistence, `< 600` LOC).
- [ ] T2 (A2): Upgrade `baoserver/core/media_queue.py` (`MediaQueueManager`) with `play_mode` (`sequential`/`repeat_all`/`repeat_one`/`shuffle`), `insert_next`, `append`, `reorder`, `jump_to`, `remove`, `snapshot`, and SQLite hydration (`< 500` LOC).
- [ ] T3 (A1): Fix `baoserver/edge/nlu.py` (`_extract_transport_intent`) to handle `next_command`, `previous_command`, `key_next`, `key_previous`, and `auto_next` with `text=""`, hydrate cold RAM from SQLite `v10`, and ingest `BizInverseControl/reportStatus` + `BizSpeaker/updateStatus`.
- [ ] T4 (A1): Generalize `action=13` `/text-asr/v1` Web-to-Speaker silent push helper in `baoserver/edge/mqtt_broker.py` / `portal/runtime.py` and add SSE fast-sync endpoint (`GET /api/portal/devices/{devid}/playback/events`) in `baoserver/portal/mqtt_routes.py`.
- [ ] Gate W1: Unit tests pass for `TV-1`, `TV-2`, `TV-3` and `v10` migration idempotency; zero `leak_guard` issues.

### Wave 2 — YouTube & Channel Ingestion Pipeline + Pre-Warming (`A3`)
- [ ] T5 (A3): Create `baoserver/providers/media/playlist_ingest.py` (`PlaylistIngestor`, `< 600` LOC) supporting `list=PL...` (+ continuation `>100` items), `RD...` Mix, single video URLs, batch newline/M3U import, channel `/playlists` browser, `duration_sec` extraction, deduplication, and `user_media_blocks` filtering.
- [ ] T6 (A3): Harden `baoserver/providers/media/standalone.py` & `range_proxy.py` with next-track background URL pre-warming on track start and preserved `403`/`410` single-retry + `bytes=0-0` fallback.
- [ ] T7 (A2/A4): Create `baoserver/portal/playlist_routes.py` (`< 600` LOC) exposing `/api/portal/playlists/*`, `/api/portal/media/import`, and `/api/portal/devices/{devid}/playback/*` with strict `user_id`/`devid`/`ytlite_entitled` guards.
- [ ] Gate W2: Unit tests pass for `TV-4` (continuation, durations, blocklist, pre-warming, tenant isolation).

### Wave 3 — Pro Playback Studio UI (`/portal/media`) & Compact Remote Deck (`/portal/settings`) (`A4`)
- [ ] T8 (A4): Update `baoserver/portal/media_prefs_routes.py` SSR shell and create modular pure-DOM `baoserver/portal/static/playback_studio.js` (`< 800` LOC, zero `innerHTML`) plugging `播放清單`, `探索與搜尋` (Search + Channel/Topic feeds with Implicit Dynamic Queue), `播放紀錄`, and `頻道與過濾` into a **1-level flat Portal Navigation / Tree** (zero 2nd/3rd-level nested tabs).
- [ ] T9 (A4): Create modular pure-DOM `baoserver/portal/static/playback_player.js` (`< 500` LOC, zero `innerHTML`) for Browser `<audio>` Sticky Mini-Player Bar and Live Speaker Queue Drawer synced via SSE.
- [ ] T10 (A4): Create modular pure-DOM `baoserver/portal/static/box_playback_deck.js` (`< 450` LOC, zero `innerHTML`) mounted in `#box-mqtt-remote-card` as a flat peer view (Now Playing, Prev/Play/Pause/Next, Play Mode cycle, Playlist quick-launch picker, collapsible Up Next drawer; zero nested sub-tabs), keeping `box_controls.js` & `media_prefs.js` `< 900` LOC.
- [ ] Gate W3: JS syntax checks, CSP zero-`innerHTML` audit, LOC `< 900` check across all JS/PY files, and `TV-5` API/UI integration tests pass.

### Wave 4 — Voice + Alarm Cross-Feature Synergy & Final Verification (`A5`)
- [ ] T11 (A5): Update `baoserver/agent/ytlite_tool.py` and `llm_direct.py` for voice `"播放 <清單名稱/別名>"` and voice play-mode toggles (`"單曲循環"`/`"隨機播放"`/`"全部循環"`/`"順序播放"`).
- [ ] T12 (A5): Wire 1-click "設為鬧鐘鈴聲" from any playlist track into `baoserver/portal/box_controls.py` (`box_alarms.ringtone_type='youtube'`), keeping `/portal/ytlite` strictly owner-only.
- [ ] Gate W4: Full test suite (`TV-1..TV-6`), `leak_guard.py`, and live speaker Prev/Next + Studio push verification pass.
