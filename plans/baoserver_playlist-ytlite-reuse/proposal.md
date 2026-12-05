# Proposal: Unified Playlist Curation Reusing `ytlite_core` (`baoserver_playlist-ytlite-reuse`)

## Why

1. **Fragmented Playlist Curation UX**: On `/portal/media#playlists` (`playback_studio.js`), users only see an empty-playlist creator (`#pl-create-name`) and a blind URL importer (`#pl-import-source` that hardcodes `"匯入清單"` instead of using the YouTube playlist title). Meanwhile, YouTube search and URL/channel browsing (`ytlite_curation.js`) live in a separate hidden section (`/portal/media#discover`).
2. **Missing Public Playlist Search**: `ytlite_core` v0.1.0 previously exposed `search_videos()` and `get_playlist_details()`, so `GET /api/portal/ytlite/search` could only return individual videos—users could not search for public playlists created by others by keyword.
3. **Upstream Contract Ready (`YTLITE-CORE-playlist-search`)**: Upstream `ytlite_core` adds `search_playlists()` and `search_catalog()`, enabling `baoserver` to reuse `ytlite_core` directly as a unified backend engine without reimplementing YouTube/Invidious scraping.

## What Changes

1. **Bridge & Adapter (`baoserver/providers/media/ytlite_bridge.py` <= 450 LOC)**: Wrap `ytlite_core.search_playlists()` and `ytlite_core.search_catalog()` with strict per-`user_id` cache isolation and `get_playlist_details(..., page, max_tracks)` pagination support.
2. **Portal Discovery & Import APIs (`ytlite_routes.py` <= 350 LOC, `playlist_routes.py` <= 500 LOC)**:
   - Extend `GET /api/portal/ytlite/search` with `include_playlists=1` to return both `tracks` and public `playlists` (`ChannelPlaylistSummary`).
   - Extend `GET /api/portal/ytlite/playlist/{pid}` with `page` and `max_tracks` query params.
   - Update `POST /api/portal/media/import` to default `create_playlist_name` to the resolved YouTube source `title` (never hardcoding `"匯入清單"`), and trigger background faststart caching on newly added/imported tracks.
3. **Unified One-Stop `/portal/media#playlists` UI (`playback_studio.js` <= 500 LOC, `ytlite_curation.js` <= 450 LOC)**:
   - Place a single Google-like omni-input bar at the top of `#studio-playlists-root` (auto-detecting URLs vs keyword search).
   - Render dual result groups for keyword search: **相關影片** (checkbox multi-select to create/append playlist, 1-click add, preview, speaker play) and **公開播放清單** (expandable inline track preview with selective pick or 1-click full-playlist import under its original title).
   - Preserve `#discover` (`#disc-search-query`, `#disc-search-btn`), `#pl-create-name`, and `#pl-import-source` compatibility for existing E2E tests.

## Capabilities

- Keyword search returning both individual YouTube tracks and public user-created playlists via `ytlite_core.search_catalog()`.
- Auto-detected YouTube / YouTube Music URL resolution expanding native playlist title and tracks before selective or 1-click import.
- Zero-hardcoded-title playlist creation from resolved YouTube playlist metadata or multi-selected search tracks.
- Frontend Runbook compliance: Google-like single entry, `0px` tab height jump, zero `innerHTML`, zero inline `style=`, `>= 44px` touch targets, `overflowX === 0`.

## Impact

- **Zero wheel reinvention**: All YouTube/Invidious search and playlist parsing stay in `vendor/ytlite` (`ytlite_core`).
- **Multi-tenant safe**: All search/catalog caches in `ytlite_bridge.py` remain keyed by `user_id`.
- **Backward compatible**: Existing `#discover` and `#playlists` DOM selectors remain functional.
