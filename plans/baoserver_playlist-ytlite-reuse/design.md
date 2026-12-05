# Design: Unified Playlist Curation Reusing `ytlite_core` (`baoserver_playlist-ytlite-reuse`)

## Context

Users on `/portal/media#playlists` (`playback_studio.js`, `356` LOC) currently see only an empty playlist creator (`#pl-create-name`) and a blind URL importer (`#pl-import-source`) that hardcodes `"匯入清單"` when no playlist is selected, while YouTube search/URL/channel discovery (`ytlite_curation.js`, `307` LOC) is isolated in `/portal/media#discover`. Furthermore, `ytlite_core` v0.1.0 only exposed `search_videos()` and `get_playlist_details()`, so keyword searches could not return public playlists created by other YouTube users.

With upstream `YTLITE-CORE-playlist-search` adding `search_playlists()` and `search_catalog()`, `baoserver` can reuse `ytlite_core` directly as the backend search/playlist engine and unify `/portal/media#playlists` into a single Google-like one-stop workbench aligned with the central Frontend Runbook (`frontend-guide-web-ui-design-preferences-mobile-density-icon`).

## Goals / Non-Goals

### Goals
- **IDEF0 `A1` (Bridge `ytlite_core` Catalog & Playlist Search)**: Wrap `search_playlists()`, `search_catalog()`, and paginated `get_playlist_details(playlist_id, page=..., max_tracks=...)` in `baoserver/providers/media/ytlite_bridge.py` (`<= 450` LOC) with per-`user_id` cache isolation and `0` upward imports.
- **IDEF0 `A2` (`A21`/`A22` — Portal Catalog Search & Source-Title Import)**:
  - Extend `GET /api/portal/ytlite/search` (`include_playlists=1`) to return both `tracks` and public `playlists`, and `/api/portal/ytlite/playlist/{pid}` to support `page` and `max_tracks`.
  - Default `POST /api/portal/media/import` playlist creation name to the resolved YouTube source `title` (never hardcoding `"匯入清單"`), and trigger background faststart ingest via `baoserver_shared-nfs-media-library`.
- **IDEF0 `A3` (`A31`/`A32` — Unified `/portal/media#playlists` Workbench)**:
  - Embed a single Google-like omni-input inside `#studio-playlists-root` (auto-detecting URLs vs keyword search), rendering **相關影片** and expandable **公開播放清單**, supporting multi-select "create playlist from selected tracks" and 1-click full-playlist import under its original title.
  - Preserve `#pl-create-name`, `#pl-import-source`, `#disc-search-query`, and `#disc-search-btn` for E2E test compatibility.
- **IDEF0 `A4` (Quality & Mobile Gates)**: Zero `innerHTML`, zero inline `style=`, `>= 44px` touch targets, `<= 64px` mobile header, `0px` horizontal overflow, and strict LOC ceilings.

### Non-Goals
- Reimplementing YouTube/Invidious scraping inside `baoserver` (stays in `vendor/ytlite` / `ytlite_core`).
- Breaking `/portal/media#discover` or `/portal/ytlite` curation mounts.

## Decisions

### DD-1: Bridge Extensions in `ytlite_bridge.py` (`<= 450` LOC)
- Add `search_playlists(*, user_id: str, query: str, page: int = 1, limit: int = 10) -> dict[str, Any]` calling `client.search_playlists(q, page=p, limit=lim)`.
- Add `search_catalog(*, user_id: str, query: str, page: int = 1, limit: int = 20, sort_by: str | None = None, playlist_limit: int = 6) -> dict[str, Any]` calling `client.search_catalog(...)` and returning `{query, page, limit, has_more, tracks: [MediaTrack...], playlists: [ChannelPlaylistSummary dict...], source}`.
- Extend `get_playlist_details(*, user_id: str, playlist_id: str, page: int = 1, max_tracks: int | None = None)` passing `page` and `max_tracks` through to `ytlite_core` and keying the per-`user_id` cache by `(uid, "playlist", pid, page, max_tracks)`.

### DD-2: Unified Portal Search & Source-Title Import (`ytlite_routes.py`, `playlist_routes.py`)
- `GET /api/portal/ytlite/search` (`ytlite_routes.py` `<= 350` LOC):
  - Accepts `include_playlists=1` (default `0` for backward compatibility, `1` used by unified workbench).
  - When `include_playlists=1`, calls `bridge.search_catalog(...)` and returns `{ok: true, query, page, has_more, tracks: [...], playlists: [...], source}`.
- `GET /api/portal/ytlite/playlist/{pid}`:
  - Accepts optional `page` (default `1`) and `max_tracks` (bounded `1..200`), returning `{ok: true, playlist_id, title, author, video_count, tracks: [...], has_more}`.
- `POST /api/portal/media/import` (`playlist_routes.py` `<= 500` LOC):
  - When `playlist_id` is omitted and `create_playlist_name` is blank, automatically default the new playlist name to `ing["title"]` (falling back to `"匯入清單"` only if `ing["title"]` is empty or equals a bare ID).
  - Enqueue `media_ingest_worker.enqueue(...)` for newly added/imported tracks when `media_ingest_worker` is configured.

### DD-3: One-Stop `/portal/media#playlists` Workbench (`ytlite_curation.js` + `playback_studio.js`)
- Extract/share the pure-DOM picker logic in `ytlite_curation.js` (`<= 450` LOC) so `#studio-playlists-root` hosts:
  1. **Single Google-like Omni-Input**:
     - Detects `https?://(www\.|music\.)?youtube\.com/...` or `youtu\.be/...` -> calls `POST /api/portal/ytlite/resolve`, renders native playlist `title`, `author`, and selectable track list with **"以「<原標題>」建立清單"** / **"加入目前清單"** buttons.
     - Otherwise (keyword) -> calls `GET /api/portal/ytlite/search?q=...&include_playlists=1` and renders two clean groups:
       - **公開播放清單** (compact cards showing `title`, `author`, `video_count`, **展開選曲** button calling `/api/portal/ytlite/playlist/{pid}` inline, and **匯入整份清單** button using native `title`).
       - **相關影片** (checkbox multi-select + **以所選建立新清單** / **＋加入** + `…` overflow menu for preview/speaker/alarm).
  2. **Backward-Compatible Selectors**: Keep `#pl-create-name`, `#pl-import-source` (or alias the omni-input / quick-create bar cleanly), and `#disc-search-query` / `#disc-search-btn` in `#studio-discover-root`.
  3. **Frontend Runbook Compliance**: Zero `innerHTML`, zero inline `style=`, `0px` tab height jump, `>= 44px` touch buttons, `overflowX === 0` at `390x844` and `375x667`.

## Risks / Trade-offs

- **Public Playlist Expansion Latency**: Expanding a large public playlist could be slow if all tracks are fetched upfront. Mitigated by lazy expansion (`GET /api/portal/ytlite/playlist/{pid}?page=1&max_tracks=50` on click only).
- **LOC Budget on `playlist_routes.py` (`532` LOC) & JS Files**: Mitigated by extracting shared import/ingest helpers out of `playlist_routes.py` (`<= 500` LOC) and keeping picker state inside `ytlite_curation.js` (`<= 450` LOC).

## Critical Files

- `baoserver/providers/media/ytlite_bridge.py` (`A1`, `<= 450` LOC)
- `baoserver/portal/ytlite_routes.py` (`A21`, `<= 350` LOC)
- `baoserver/portal/playlist_routes.py` (`A22`, `<= 500` LOC)
- `baoserver/portal/playlists.py` (`A22`, `<= 650` LOC)
- `baoserver/portal/static/ytlite_curation.js` (`A31`, `<= 450` LOC)
- `baoserver/portal/static/playback_studio.js` (`A32`, `<= 500` LOC)
- `baoserver/tests/{test_portal_playback_studio_js_e2e.py,test_v11_ytlite_submodule.py}` (`A4`)
