# Handoff: Unified Playlist Curation Reusing `ytlite_core` (`baoserver_playlist-ytlite-reuse`)

## Execution Contract
- Target lifecycle state: `planned` -> `implementing` -> `verified`.
- Dependency: Upstream `YTLITE-CORE-playlist-search` in `vendor/ytlite` (`search_playlists`, `search_catalog`, paginated `get_playlist_details`) must be merged/pinned before live integration tests run (unit tests may stub `YtliteCoreClient`).
- Scope: `baoserver/providers/media/ytlite_bridge.py`, `baoserver/portal/{ytlite_routes.py,playlist_routes.py,playlists.py}`, `baoserver/portal/static/{ytlite_curation.js,playback_studio.js}`, and `baoserver/tests/`.

## Required Reads
- `plans/baoserver_playlist-ytlite-reuse/design.md` (`DD-1`..`DD-3`)
- `plans/baoserver_playlist-ytlite-reuse/data-schema.json`
- `baoserver/providers/media/ytlite_bridge.py`
- `baoserver/portal/static/ytlite_curation.js` & `playback_studio.js`

## Stop Gates In Force
1. **Zero Wheel Reinvention**: All YouTube/Invidious search & playlist parsing MUST go through `ytlite_core` via `ytlite_bridge.py` (`0` upward imports).
2. **Native Title Default**: `POST /api/portal/media/import` MUST NOT hardcode `"匯入清單"` when `ing["title"]` is available.
3. **Frontend Runbook & Security**: `0` `innerHTML`, `0` inline `style=`, `0px` tab height jump, `headerH <= 64px` & `overflowX === 0` on mobile, and preserve `#pl-create-name`, `#pl-import-source`, `#disc-search-query`, `#disc-search-btn`.
4. **LOC Ceilings**: `ytlite_bridge.py <= 450`, `ytlite_routes.py <= 350`, `playlist_routes.py <= 500`, `ytlite_curation.js <= 450`, `playback_studio.js <= 500`.

## Execution-Ready Checklist
- [x] IDEF0 (`idef0.A0.svg`, `idef0.A2.svg`, `idef0.A3.svg`) & GRAFCET (`grafcet.svg`) validated and rendered
- [x] `proposal.md`, `design.md`, `spec.md`, `data-schema.json`, `errors.md`, `observability.md`, `sequence.json`, `test-vectors.json`, `tasks.md` authored
- [ ] Upstream `YTLITE-CORE-playlist-search` pinned in `vendor/ytlite` before `implementing`
