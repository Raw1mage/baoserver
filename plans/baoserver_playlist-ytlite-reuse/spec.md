# Specification: Unified Playlist Curation Reusing `ytlite_core` (`baoserver_playlist-ytlite-reuse`)

## Purpose

Reuse `ytlite_core` (`search_playlists`, `search_catalog`, `get_playlist_details`, `resolve_url`) to unify `/portal/media#playlists` into a single Google-like workbench where users can search keywords (getting both tracks and public playlists), paste YouTube/YouTube Music URLs with native title resolution, and pick tracks to create or update playlists.

## Requirements

### Requirement: Catalog & Public Playlist Search Bridge
`YtliteCoreBridge` MUST wrap `ytlite_core.search_playlists()` and `ytlite_core.search_catalog()` with per-`user_id` cache isolation and paginated `get_playlist_details(page, max_tracks)`.

#### Scenario: Keyword catalog search returns tracks and public playlists
- GIVEN an authenticated user queries `GET /api/portal/ytlite/search?q=jazz&include_playlists=1`
- WHEN `YtliteCoreBridge.search_catalog()` executes
- THEN the JSON response includes both `tracks` (`MediaTrack[]`) and `playlists` (`ChannelPlaylistSummary[]` with `playlist_id`, `title`, `author`, `video_count`, `thumbnail`).

### Requirement: Native Source Title Playlist Import
`POST /api/portal/media/import` MUST default new playlist names to the resolved YouTube playlist `title` when `create_playlist_name` is omitted, rather than hardcoding `"匯入清單"`.

#### Scenario: Pasting YouTube playlist URL creates playlist with native title
- GIVEN a user submits `https://www.youtube.com/playlist?list=PLxyz` without specifying `create_playlist_name`
- WHEN `POST /api/portal/media/import` resolves `title: "Lo-Fi Study Beats"`
- THEN the created playlist in `media_playlists` has `name == "Lo-Fi Study Beats"` and enqueues background audio ingest.

### Requirement: Unified My Playlists Workbench & Zero-innerHTML Compliance
`playback_studio.js` and `ytlite_curation.js` MUST provide a unified omni-input inside `#studio-playlists-root` supporting URL auto-detection, expandable public playlists, and multi-select playlist creation while preserving `#pl-create-name`, `#pl-import-source`, `#disc-search-query`, and `#disc-search-btn` with zero `innerHTML`.

#### Scenario: Multi-select tracks from keyword search to create playlist
- GIVEN a user enters a keyword in `#studio-playlists-root`, checks 3 tracks, and clicks "以所選建立新清單"
- WHEN `POST /api/portal/playlists` submits with `items`
- THEN a new playlist is persisted and immediately rendered in `#studio-playlists-root` with `0` `innerHTML` usage.

## Acceptance Checks

1. `rg -n "innerHTML" baoserver/portal/static/playback_studio.js baoserver/portal/static/ytlite_curation.js` returns 0 matches.
2. `ytlite_bridge.py <= 450` LOC, `ytlite_routes.py <= 350` LOC, `playlist_routes.py <= 500` LOC, `ytlite_curation.js <= 450` LOC, `playback_studio.js <= 500` LOC.
3. Existing tests `test_portal_playback_studio_js_e2e.py` and `test_v11_ytlite_submodule.py` pass alongside new catalog search & source-title import tests.
