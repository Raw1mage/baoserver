# Tasks: Unified Playlist Curation Reusing `ytlite_core` (`baoserver_playlist-ytlite-reuse`)

- [x] **T1: Bridge `search_playlists` & `search_catalog` (`ytlite_bridge.py` <= 450 LOC)**
  - Add `search_playlists()` and `search_catalog()` to `baoserver/providers/media/ytlite_bridge.py` with per-`user_id` cache isolation and `get_playlist_details(..., page, max_tracks)` pagination.
  - Ensure `vendor/ytlite` submodule pin includes `YTLITE-CORE-playlist-search` before running live tests.

- [x] **T2: Portal Discovery & Source-Title Import Routes**
  - Extend `baoserver/portal/ytlite_routes.py` (`<= 350` LOC) with `include_playlists=1` on `/api/portal/ytlite/search` and `page`/`max_tracks` on `/api/portal/ytlite/playlist/{pid}`.
  - [x] split: baoserver/portal/playlist_routes.py — extract import/ingest helper cleanly so `playlist_routes.py` stays `<= 500` LOC while defaulting `POST /api/portal/media/import` playlist creation name to the resolved YouTube source `title` (never `"匯入清單"`).

- [x] **T3: Unified `/portal/media#playlists` One-Stop Workbench UI**
  - Refactor `baoserver/portal/static/ytlite_curation.js` (`<= 450` LOC) and `baoserver/portal/static/playback_studio.js` (`<= 500` LOC) to embed a single Google-like omni-input (URL auto-detect + keyword catalog search) inside `#studio-playlists-root`.
  - Render **公開播放清單** (expandable inline track preview + 1-click full import under native title) and **相關影片** (multi-select "以所選建立新清單" + 1-click add + `…` overflow actions).
  - Preserve `#pl-create-name`, `#pl-import-source`, `#disc-search-query`, and `#disc-search-btn` compatibility with `0` `innerHTML` and `0` inline `style=`.

- [x] **T4: E2E, Mobile Viewport & Static Gates**
  - Update/extend `baoserver/tests/test_portal_playback_studio_js_e2e.py` and `baoserver/tests/test_v11_ytlite_submodule.py` for catalog search, public playlist expansion, and native-title import.
  - Verify `0` `innerHTML`, `0` upward imports, `0` SCC cycles, and Frontend Runbook mobile geometry (`390x844`, `375x667`, `headerH <= 64`, `overflowX === 0`).
