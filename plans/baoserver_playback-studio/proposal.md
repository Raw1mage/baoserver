# Proposal: baoserver_playback-studio

## Why

- Remote speaker controls ("上一首" / "下一首" via MQTT `action="4"`/`"5"` and hardware buttons `key_next`/`key_previous`) currently fail in `baoserver/edge/nlu.py:327` because `dispatch_turn` only checks `_is_auto_next_intent` (`intent == "auto_next"`), dropping `next_command`, `previous_command`, `key_next`, and `key_previous` into empty `reply_kind="none"` when `text=""`.
- Meanwhile, `MediaQueueManager` (`baoserver/core/media_queue.py`) is volatile RAM only (lost on restart), lacks play modes (`sequential`, `repeat_all`, `repeat_one`, `shuffle`), queue mutations (`insert_next`, `append`, `reorder`, `jump_to`, `remove`), and persistent multi-tenant playlists.
- User `pkcs12` directed that `baoserver` should absorb and **surpass** `ytlite`'s playlist & discovery capabilities—turning `/portal/media` into a professional Playback & Playlist Management Studio while keeping `/portal/settings` `#box-mqtt-remote-card` equipped with a compact Now-Playing Remote Deck.

## Original Requirement Wording (Baseline)

- 「遠端遙控音箱的「上一首」「下一首」功能目前沒有意義。你應該把ytlite原有的那套播放清單功能搬過來。讓播放管理後臺成為這個baoserver裏很專業的一部份。發散開來設計完整。」

## Requirement Revision History

- 2026-12-05: Initial specification package created via `plan-init.ts`, grounded in `RECON-baoserver-media-playback-gaps` and `ASK-ytlite-playlist-features`, with IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0` + `G5`) validated and rendered before prose.

## Effective Requirement Description

1. **Unified Speaker Transport & Navigation (`A1`)**: Fix `/intent/invoke` (`next_command`, `previous_command`, `key_next`, `key_previous`, `auto_next`), hydrate `MediaQueueManager` from SQLite `v10` on restart, generalize `action=13` `/text-asr/v1` Web-to-Speaker silent push, process `reportStatus`/`updateStatus` + HTTP stream hits, and push SSE/fast-sync snapshots to the Portal UI.
2. **v10 Multi-Tenant Persistence (`A2`)**: Add SQLite `v10` tables (`media_playlists`, `media_playlist_items`, `device_playback_state`, `media_play_history`) and upgrade `MediaQueueManager` with `play_mode` (`sequential`/`repeat_all`/`repeat_one`/`shuffle`), `insert_next`, `append`, `reorder`, `jump_to`, `remove`, and `play_state`.
3. **YouTube & Channel Ingestion (`A3`)**: Resolve `list=PL...` (+ continuation >100 items, `RD...` Mix), single video URLs, batch newline/M3U imports, channel playlists, durations (`lengthSeconds`), blocklist filtering, and next-track URL pre-warming.
4. **Pro Playback Studio UI & Compact Remote Deck (`A4`)**: Upgrade `/portal/media` with multi-playlist sidebar, Excel-style tracklist (reorder, multi-select batch ops), Discovery tab (Search + Channel/Topic feeds with Implicit Dynamic Queue), Live Speaker Queue Drawer + Browser `<audio>` Sticky Mini-Player Bar, and Play History tab; upgrade `/portal/settings` `#box-mqtt-remote-card` with Now Playing, Prev/Play/Pause/Next, Play Mode cycle, Playlist quick-launch picker, and collapsible Up Next drawer.
5. **Voice & Alarm Synergy (`A5`)**: Support voice `"播放 <清單名稱/別名>"`, voice play mode toggles (`"單曲循環"`/`"隨機播放"`), and 1-click "設為鬧鐘鈴聲" from any playlist track, cleanly separated from owner-only `/portal/ytlite`.

## Scope

### IN
- IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0` + `G5`) models + SVGs.
- SQLite `v9 -> v10` schema (`data-schema.json`), API & UI architecture (`design.md`), error codomain (`errors.md`), observability (`observability.md`), test vectors (`test-vectors.json`), and Wave tasks (`tasks.md`).

### OUT
- Modifying `baoserver/` source code, CT 510, or speaker devices during this planning pass.

## Non-Goals

- Replacing owner-only `/portal/ytlite` infrastructure diagnostics with user playlist controls (the two remain strictly separated).
- Exceeding `< 900` LOC in any `.py` or `.js` file (new studio/player/deck modules are split cleanly).

## Constraints

- Strict multi-tenant isolation: `media_playlists` and `media_play_history` are `user_id`-scoped; `device_playback_state` and remote transport require `devid` ownership + `ytlite_entitled` (for `member`s).
- Flat 1-level Portal IA: Playback Studio (`播放清單`, `探索與搜尋`, `頻道與主題`, `播放紀錄`) and per-box remote playback controls MUST plug into a **1-level flat Portal Navigation / Tree** (1 click to switch peer views; zero Header-Tab -> Page-Tab -> Sub-Tab nesting and zero redundant duplicate controls).
- CSP zero-`innerHTML` rule: all Portal JS (`playback_studio.js`, `playback_player.js`, `box_playback_deck.js`) MUST use pure DOM APIs (`createElement`, `textContent`, `replaceChildren`).

## What Changes

- `baoserver/edge/nlu.py` & `mqtt_broker.py` & `portal/mqtt_routes.py`: unified transport, `next_command`/`previous_command`/`key_next`/`key_previous` routing, `action=13` silent push, `reportStatus` ingestion, SSE snapshot.
- `baoserver/portal/migrations.py` (`v10`), `playlists.py`, `playlist_routes.py`, `core/media_queue.py`: persistent playlists, play modes, queue mutations, and history.
- `baoserver/providers/media/playlist_ingest.py` & `range_proxy.py`: YouTube playlist/Mix/M3U ingestion and next-track URL pre-warming.
- `baoserver/portal/static/{playback_studio,playback_player,box_playback_deck}.js` & `media_prefs_routes.py`: Pro Playback Studio & Compact Now-Playing Deck.

## Capabilities

### New Capabilities
- `persistent-playlists-v10`: Multi-tenant SQLite `v10` playlists, items, playback state, and history.
- `youtube-playlist-ingestion`: `list=PL...`, `RD...` Mix, M3U/batch URL, and channel playlists importer with duration & blocklist filtering.
- `pro-playback-studio-ui`: `/portal/media` Studio (multi-select, reorder, Discovery Implicit Dynamic Queue, Browser `<audio>` Sticky Mini-Player, Speaker Queue Drawer) + `/portal/settings` Compact Now-Playing Deck.
- `voice-alarm-playlist-synergy`: Voice playlist launch, play mode commands, and 1-click alarm ringtone binding.

### Modified Capabilities
- `speaker-transport-navigation`: `nlu.py` handles `next_command`/`previous_command`/`key_next`/`key_previous`/`auto_next` and hydrates queue from SQLite `v10`.
- `media-queue-manager`: Adds `play_mode`, `insert_next`, `append`, `reorder`, `jump_to`, `remove`, and SQLite persistence.

## Impact

- Affected code: `baoserver/edge/nlu.py`, `baoserver/core/media_queue.py`, `baoserver/portal/{migrations,playlists,playlist_routes,media_prefs_routes,mqtt_routes,box_controls}.py`, `baoserver/providers/media/{playlist_ingest,standalone,range_proxy}.py`, `baoserver/agent/{ytlite_tool,llm_direct}.py`, `baoserver/portal/static/{playback_studio,playback_player,box_playback_deck}.js`.
- Affected DB: Portal SQLite schema `v9 -> v10`.
