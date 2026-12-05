# Proposal: baoserver_ytlite-core-submodule

## Why

- `pkcs12` tried curating a playlist ("希希歌單") in `baoserver` and hit a workflow gap: `/portal/ytlite` is currently an owner-only maintenance/probe console (`402` LOC `ytlite.js`), while `/portal/media` lacks a unified multi-source YouTube search/URL/channel track browser with 1-click track-by-track `+ 加入「希希歌單」` curation.
- Rather than duplicating YouTube search, URL parsing, playlist expansion, and `itag 140` stream resolution inside `baoserver/`, `pkcs12` directed reusing `ytlite` as a **Git Submodule** (`vendor/ytlite`) so `ytlite`'s headless backend core (`ytlite_core`) acts as the shared foundation while `baoserver` builds a tailored Portal Shell UI on top.

## Original Requirement Wording (Baseline)

- "你應該把ytlite的部份功能搬過來這裏用。ytlite可以當成submodule引入。ytlite的後端核心邏輯可以直接復用，當成底座，而前端界面可以根據baoserver本身的需求機一個殼。網站能力要擴展。"

## Requirement Revision History

- 2026-12-05: Initial IDEF0 (`A0` -> `A1..A4`) and GRAFCET (`S0..S4`) validated and rendered before prose (`PLAN-ytlite-core-submodule`).
- 2026-12-05 (`[BRNS-DISPATCH wo=SPEC-ytlite-sync-reality]`): Synced to upstream `ytlite-core==0.1.0` @ `8406829ee85170edade755c497b0aba700e30667`, added lazy-import + bounded async-to-sync bridge rules for stdlib host test isolation, and specified dual-mount curation UI (`/portal/media#discover` for all `ytlite_entitled` users + `/portal/ytlite` for owners) while preserving `#disc-search-query` / `#disc-search-btn` E2E compatibility.

## Effective Requirement Description

1. **Upstream `ytlite_core` Extraction & Submodule (`A1`)**: Pin `git@github.com:Raw1mage/ytlite_i6plus.git` `main` @ `8406829ee85170edade755c497b0aba700e30667` (`ytlite-core==0.1.0`, `httpx>=0.25`, `yt-dlp>=2026.11.23`) as Git Submodule at `vendor/ytlite`.
2. **Backend Adapter (`A2`)**: Create `baoserver/providers/media/ytlite_bridge.py` (`<= 350` LOC, `0` upward imports) lazily importing `ytlite_core.client` / `httpx` (preserving host `/usr/bin/python3` stdlib tests), bridging async `YtliteCoreClient` calls via a bounded thread/event-loop helper, and isolating caches by `user_id`.
3. **Expanded Portal API (`A3`)**: Extend `baoserver/portal/ytlite_routes.py` (`140 -> ~320 <= 350` LOC) and `playlist_routes.py` (`462 -> ~507 <= 550` LOC) with paginated search, URL/playlist/channel resolution, speaker preview/play, single-track & batch `+ Add to Playlist`, plus an optional MCP extension seam (`bao_search_youtube`, `bao_add_playlist_track`).
4. **Tailored Shell UI & Deploy Packaging (`A4`)**: Mount `baoserver/portal/static/ytlite_curation.js` (`<= 350` LOC, zero `innerHTML`) on **both** `/portal/media#discover` (all `ytlite_entitled` users, keeping `#disc-search-query` / `#disc-search-btn`) and `/portal/ytlite` (`#ytlite-curation-root`, owners), with `deploy/lxc/README.md` documenting `/opt/baoserver/venv` (`httpx>=0.25 yt-dlp>=2026.11.23`, `-e vendor/ytlite`), `deno`, `ffmpeg`, and `vendor/ytlite/ytlite_core` archive step.

## Scope

### IN
- Cross-repo upstream contract for `ytlite` (`ytlite_core`), `vendor/ytlite` submodule layout, `providers/media/ytlite_bridge.py`, `portal/ytlite_routes.py`, `portal/playlist_routes.py`, `portal/static/ytlite_curation.js`, `portal/static/ytlite.js`, and CT 510 deployment packaging spec.

### OUT
- Modifying `baoserver/` source/test files or `.gitmodules` during this planning pass.
- Reading `/home/user/projects/ytlite` directly (rely strictly on verified `[BRNS-REPLY]` facts).
- Colliding with `plans/baoserver_mcp-agent-onboarding/` `DD-6`/`DD-7` (`views_shell.py` `?v=19` sidebar rules).

## Non-Goals

- Adding code to near-ceiling files `baoserver/portal/ytlite_admin.py` (`723` LOC) or `baoserver/providers/media/range_proxy.py` (`785` LOC).
- Relying on `git archive` alone for CT 510 deploy (must bundle `vendor/ytlite/ytlite_core` explicitly).

## Constraints

- Every `baoserver/` `.py`/`.js` file MUST stay `<= 800` LOC (`<= 550` target), `0` SCC cycles, `0` upward imports, zero `innerHTML`, zero secret leaks (`leak_guard.py`).
- Multi-tenant cache keys in `ytlite_bridge.py` MUST be scoped by `user_id` (and never leak one user's search/playlist results or credentials to another).

## What Changes

- Adds `vendor/ytlite` submodule (outside `baoserver/`), `baoserver/providers/media/ytlite_bridge.py`, `baoserver/portal/static/ytlite_curation.js`, and extends `ytlite_routes.py`, `playlist_routes.py`, `ytlite.js`, `views_shell.py`, `views_pages.py`.

## Capabilities

### New Capabilities
- `ytlite-core-bridge`: Headless `ytlite_core` submodule adapter in `providers/media/` with Invidious + `yt-dlp` fallback and per-tenant cache isolation.
- `ytlite-track-curation-shell`: Multi-source YouTube search/URL/channel browser with 1-click `+ 加入「<target_playlist>」` (`已加入 ✓`) curation.

### Modified Capabilities
- `portal-ytlite-endpoints`: Expands `ytlite_routes.py` with authenticated search/resolve/channel/playlist discovery endpoints while keeping owner-only admin routes strictly RBAC-protected.

## Impact

- Affected modules: `vendor/ytlite` (submodule), `providers/media/{ytlite_bridge,ytlite,playlist_ingest}.py`, `portal/{ytlite_routes,playlist_routes,views_shell,views_pages}.py`, `portal/static/{ytlite_curation,ytlite}.js`.
