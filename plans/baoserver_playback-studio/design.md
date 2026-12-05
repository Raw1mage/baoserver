# Design: baoserver_playback-studio

## Context

`baoserver` already has standalone YouTube audio streaming (`baoserver/providers/media/standalone.py`, `range_proxy.py` with RFC 9110 `itag 140` 8 MiB segmented streaming, `rss_channels.py` Atom feeds), `/portal/media` user preferences (`user_media_channels`, `user_media_topics`, `user_media_blocks` at `media_prefs_routes.py`), and `/portal/settings` `#box-mqtt-remote-card` (`box_controls.js`, `881` LOC).

However, remote Prev/Next and persistent playback management are broken or missing:
- **Root Cause of Broken Prev/Next (`baoserver/edge/nlu.py:327`)**: MQTT `action="4"`/`"5"` and hardware buttons `key_next`/`key_previous` send `POST /intent/invoke` with `text=""` and `intent=[{"english_domain":"general_command","intent":"next_command"|"previous_command"|"key_next"|"key_previous"}]`. `nlu.py:327` only checks `_is_auto_next_intent(intent_raw)` (`intent == "auto_next"`), dropping the rest into `reply_kind="none"`.
- **Volatile Queue (`baoserver/core/media_queue.py`)**: RAM-only `MediaQueueManager` loses state on restart, has no `play_mode`, `insert_next`, `reorder`, `jump_to`, or `remove`.
- **No Persistent Playlists or Ingestion (`baoserver/portal/migrations.py` is currently `v9`)**: No SQLite tables for playlists, items, per-device playback state, or play history; no YouTube Playlist (`list=PL...` / `RD...`) or M3U importer.
- **Module Size Guard**: `baoserver/portal/static/media_prefs.js` (`858` LOC) and `box_controls.js` (`881` LOC) are near the `900` LOC ceiling, so all new Playback Studio, Sticky Mini-Player, and Compact Remote Deck code MUST live in dedicated modular JS/PY files.

This architecture is derived 1:1 from `idef0.json` (`A0` -> `A1..A5`) and `grafcet.json` (`G0` + `G5`).

## Goals / Non-Goals

### Goals
- Fix speaker Prev/Next (`next_command`, `previous_command`, `key_next`, `key_previous`, `auto_next`) with warm SQLite `v10` hydration and generalized `action=13` `/text-asr/v1` Web-to-Speaker push.
- Deliver SQLite `v10` multi-tenant playlists, rich `MediaQueueManager` (`sequential`, `repeat_all`, `repeat_one`, `shuffle`), and YouTube/M3U/Channel ingestion with next-track pre-warming.
- Build a Pro Playback Studio in `/portal/media` (multi-playlist, Excel-style tracklist, Touch/Desktop multi-select, Discovery Implicit Dynamic Queue, Browser `<audio>` Sticky Mini-Player, Speaker Queue Drawer, History) and a Compact Now-Playing Deck in `/portal/settings` `#box-mqtt-remote-card`.
- Enable voice playlist launch, voice play-mode toggles, and 1-click "設為鬧鐘鈴聲" synergy.

### Non-Goals
- Editing `baoserver/` source code during this planning pass.
- Exposing `/portal/ytlite` infra controls to non-owner `member` accounts.

## Decisions

### DD-1: Unified Speaker Transport & Navigation Engine (`A1`)
- Extend `baoserver/edge/nlu.py:191-202,327` (`_extract_transport_intent`) to recognize `auto_next`, `next_command`, `key_next` -> `"next"` and `previous_command`, `key_previous` -> `"previous"` when `text=""`.
- On RAM miss (`not MEDIA_QUEUE.has_active_queue(devid)`), hydrate `MediaQueueManager` from SQLite `device_playback_state` + `media_playlist_items` (or `implicit_queue_json`) so Prev/Next survives `baoserver` restarts.
- Generalize `action=13` + `/text-asr/v1` sentinel (`answer.type="A", text=""`, proven in `a6fc877`) into a reusable `push_audio_to_speaker(devid, audio_url, has_next)` helper in `mqtt_broker.py` / `runtime.py`.
- In `nlu.py:292-324`, ingest `BizInverseControl/reportStatus` (`w.java`) and `BizSpeaker/updateStatus` (`v.java`) plus `range_proxy.py` stream hits to update `device_playback_state.play_state` and push SSE (`GET /api/portal/devices/{devid}/playback/events`) snapshots.

### DD-2: SQLite `v10` Multi-Tenant Persistence & Rich `MediaQueueManager` (`A2`)
- `apply_v10_migration` in `baoserver/portal/migrations.py` adds:
  - `media_playlists` (`playlist_id`, `user_id`, `name`, `alias`, `description`, `source_url`, `pinned`, `created_at`, `updated_at`)
  - `media_playlist_items` (`item_id`, `playlist_id`, `position`, `video_id`, `title`, `channel_title`, `duration_sec`, `thumb_url`, `added_at`)
  - `device_playback_state` (`devid`, `user_id`, `playlist_id`, `current_index`, `play_mode`, `play_state`, `shuffle_order_json`, `implicit_queue_json`, `updated_at`)
  - `media_play_history` (`history_id`, `user_id`, `devid`, `video_id`, `title`, `channel_title`, `duration_sec`, `source`, `played_at`)
- Upgrade `MediaQueueManager` (`baoserver/core/media_queue.py`) with `play_mode` (`sequential` | `repeat_all` | `repeat_one` | `shuffle`), `insert_next()`, `append()`, `reorder()`, `jump_to()`, `remove()`, and `snapshot()`.

### DD-3: YouTube & Channel Ingestion Pipeline (`A3`)
- New `baoserver/providers/media/playlist_ingest.py` (`PlaylistIngestor`):
  - Resolves `list=PL...` (with `yt-dlp` flat-playlist + continuation for `>100` items), `RD...` Mixes (capped safely, e.g. 50 items), single video URLs, batch newline/M3U text, and channel playlists (`channel/{id}/playlists` or `yt-dlp` channel `/playlists` tab).
  - Extracts `duration` (`lengthSeconds`), normalizes thumbnails to `https://i.ytimg.com/vi/{vid}/hqdefault.jpg`, deduplicates within target playlist, and filters against `user_media_blocks`.
- Preserves `ytlite` hardening: HTTP 500 unavailable handling, 422 live/no-140 rejection, `clen` `bytes=0-0` fallback, `expire - 300s` URL TTL + single `403`/`410` retry.
- Adds background next-track URL pre-warming in `range_proxy.py` / `standalone.py` when a track starts playing.

### DD-4: Pro Playback Studio & Compact Remote Deck in a Flat 1-Level IA (`A4`)
- Keep `media_prefs.js` (`858` LOC) and `box_controls.js` (`881` LOC) under `900` LOC by introducing:
  - `baoserver/portal/static/playback_studio.js`: Multi-playlist sidebar/cards, Excel-style tracklist (drag/move reorder, `Ctrl/Shift` + mobile `#select-mode-btn` multi-select batch bar: `加入清單` / `下一首插播` / `刪除` / `設為鬧鐘鈴聲`), Discovery peer view (Search + Channel feeds + Topic feeds with Implicit Dynamic Queue), and Play History peer view.
  - `baoserver/portal/static/playback_player.js`: Browser `<audio>` Sticky Mini-Player Bar (via `/api/portal/media/preview/{video_id}.m4a` or existing preview token) + Live Speaker Queue Drawer (synced via SSE).
  - `baoserver/portal/static/box_playback_deck.js`: Compact Now-Playing Remote Deck mounted inside `#box-mqtt-remote-card` (Now Playing title/thumb, Prev/Play/Pause/Next, Play Mode cycle button, Playlist quick-launch picker, collapsible Up Next drawer).
- All JS modules use pure DOM APIs (`createElement`, `textContent`, `replaceChildren`) — zero `innerHTML`.

### DD-6: Flat 1-Level Portal Navigation / Tree Alignment (`A4`)
- Per `pkcs12`'s IA directive, Playback Studio MUST NOT add 2nd/3rd-level nested tab bars under Header or `/portal/media`.
- All views (`播放清單`, `探索與搜尋`, `播放紀錄`, `頻道與過濾`, and per-box `遠端遙控`) plug in as **peer leaf nodes in a 1-level flat Portal Navigation / Tree** (1 click to switch peer views; zero Header-Tab -> Page-Tab -> Sub-Tab maze, zero disorienting cross-tab hyperlinks, and zero duplicate controls). Aligned with the concurrent Portal-wide IA flattening audit.

### DD-5: Voice & Alarm Cross-Feature Synergy (`A5`)
- `baoserver/agent/ytlite_tool.py` & `llm_direct.py`: Inject owner's `media_playlists` (`name`, `alias`) into LLM prompt context; support voice `"播放 <清單名稱/別名>"` and deterministic/LLM play mode toggles (`"單曲循環"`, `"隨機播放"`, `"全部循環"`, `"順序播放"`).
- `baoserver/portal/box_controls.py`: Support 1-click "設為鬧鐘鈴聲" from any playlist track, populating `box_alarms` (`ringtone_type="youtube"`, `ringtone_source=video_id`, `ringtone_title=title`).
- `/portal/ytlite` remains strictly owner-only for `yt-dlp`/`deno`/cache/engine diagnostics.

## Risks / Trade-offs

- **Large YouTube Playlist (>100 items) latency**: `yt-dlp` flat-playlist extraction of 200+ items can take several seconds. Mitigation: cap single import batch (e.g., 200 items configurable), run async or return progress/partial count cleanly, and pre-warm only the immediate next track.
- **Speaker `reportStatus` frequency & stale state**: Speakers may disconnect without `DISCONNECT`. Mitigation: combine `reportStatus`, `:1883` MQTT session state, and `/ainirobot/yt/{token}.m4a` HTTP Range hit timestamps.
- **JS/PY `< 900` LOC discipline**: Adding Studio UI to existing `media_prefs.js`/`box_controls.js` would breach `900` LOC. Mitigation: enforce dedicated new files (`playlists.py`, `playlist_routes.py`, `playlist_ingest.py`, `playback_studio.js`, `playback_player.js`, `box_playback_deck.js`).

## Critical Files

- `baoserver/edge/nlu.py:191-274,292-370` — Transport intent extraction (`next_command`/`previous_command`/`key_next`/`key_previous`/`auto_next`), `reportStatus` ingestion, and RAM hydration
- `baoserver/edge/mqtt_broker.py` — Generalized `action=13` `/text-asr/v1` Web-to-Speaker silent audio push
- `baoserver/core/media_queue.py:16-150` — `MediaQueueManager` (`play_mode`, `insert_next`, `append`, `reorder`, `jump_to`, `remove`, SQLite hydration)
- `baoserver/portal/migrations.py:256-280` — `apply_v10_migration` (`media_playlists`, `media_playlist_items`, `device_playback_state`, `media_play_history`)
- `baoserver/portal/playlists.py` — New `PlaylistStore` (`< 600` LOC)
- `baoserver/portal/playlist_routes.py` — New `/api/portal/playlists/*` & `/api/portal/devices/{devid}/playback/*` (`< 600` LOC)
- `baoserver/providers/media/playlist_ingest.py` — New `PlaylistIngestor` (`< 600` LOC)
- `baoserver/providers/media/range_proxy.py` — Next-track URL pre-warming hook
- `baoserver/portal/media_prefs_routes.py:19-96` — Mount Studio tabs & Sticky Mini-Player shell
- `baoserver/portal/static/playback_studio.js` — New Studio UI controller (`< 800` LOC, zero `innerHTML`)
- `baoserver/portal/static/playback_player.js` — New Sticky Mini-Player & Speaker Queue Drawer (`< 500` LOC, zero `innerHTML`)
- `baoserver/portal/static/box_playback_deck.js` — New Compact Now-Playing Deck in `#box-mqtt-remote-card` (`< 450` LOC, zero `innerHTML`)
- `baoserver/agent/ytlite_tool.py` & `baoserver/agent/llm_direct.py` — Voice playlist & play-mode synergy
- `baoserver/portal/box_controls.py` — 1-click playlist track -> `box_alarms` ringtone binding
