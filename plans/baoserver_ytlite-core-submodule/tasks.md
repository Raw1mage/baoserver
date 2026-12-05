# Tasks: baoserver_ytlite-core-submodule

## Tasks

### Wave 0 — Upstream `ytlite_core` Submodule Pin (`A1`)
- [x] T1 (A1): Upstream `ytlite ★main` extracted headless `ytlite-core==0.1.0` (`pyproject.toml`, `YtliteCoreConfig` DI, async `YtliteCoreClient`, sync `parse_youtube_url`/`extract_youtube_video_id`, `httpx>=0.25`, `yt-dlp>=2026.11.23`) and pushed to `git@github.com:Raw1mage/ytlite_i6plus.git` `main` @ `8406829ee85170edade755c497b0aba700e30667`. artifact: none (upstream ytlite_i6plus commit 8406829ee85170edade755c497b0aba700e30667)
- [x] T2 (A1): Pin submodule via `git submodule add git@github.com:Raw1mage/ytlite_i6plus.git vendor/ytlite` at `8406829ee85170edade755c497b0aba700e30667` (outside `baoserver/`) and verify clean `import ytlite_core` in venv without affecting `/usr/bin/python3` stdlib tests. artifact: vendor/ytlite/pyproject.toml

### Wave 1 — Backend Adapter & Portal Discovery APIs (`A2`, `A3`)
- [x] T3 (A2): Create `baoserver/providers/media/ytlite_bridge.py` (`<= 350` LOC, `0` upward imports) with lazy `ytlite_core.client`/`httpx` import (`sys.path` fallback for `vendor/ytlite`), bounded thread/event-loop async-to-sync helper (deadlock-free under `ThreadingHTTPServer`), `user_id`-scoped cache isolation, and `YtliteError("YTLITE_CORE_UNAVAILABLE", ...)` when runtime deps absent; wire shared helpers in `ytlite.py` and `playlist_ingest.py`. artifact: baoserver/providers/media/ytlite_bridge.py
- [x] T4 (A3): Extend `baoserver/portal/ytlite_routes.py` (`140 -> 245 <= 350` LOC) with `GET /api/portal/ytlite/search`, `POST /api/portal/ytlite/resolve`, `GET /api/portal/ytlite/channel/{cid}`, and `GET /api/portal/ytlite/playlist/{pid}` (preserving `require_owner` on `/api/portal/admin/ytlite/*`), and update `playlist_routes.py` (`<= 550` LOC) for `already_in_playlist` flags + batch `+ Add to Playlist`. artifact: baoserver/portal/ytlite_routes.py
- [x] T5 (A3): Document/wire optional MCP extension tools (`bao_search_youtube`, `bao_add_playlist_track`) in `baoserver/portal/mcp_tools.py` once `baoserver_mcp-agent-onboarding` Wave 2 lands. artifact: baoserver/portal/mcp_tools.py

### Wave 2 — Pure-DOM Dual-Mount Curation Shell UI (`A4`)
- [x] T6 (A4): Create `baoserver/portal/static/ytlite_curation.js` (`<= 350` LOC, zero `innerHTML`) implementing target playlist bar (pick `"希希歌單"` or quick-create), multi-source discovery tabs (paginated keyword search preserving `#disc-search-query`/`#disc-search-btn` for Wave 5b E2E tests, URL/playlist paste, channel browse), and per-track `＋ 加入「<target>」` (`已加入 ✓`), `試聽`, `投放`, `設為鬧鐘`, plus batch add; mount on **both** `/portal/media#discover` (all `ytlite_entitled` users) and `/portal/ytlite` (owners). artifact: baoserver/portal/static/ytlite_curation.js
- [x] T7 (A4): Update `baoserver/portal/static/playback_studio.js` (`332` LOC), `ytlite.js` (`406 <= 450` LOC, zero `innerHTML`), `views_pages.py` (`325 <= 360` LOC, `#ytlite-curation-root`), and `views_shell.py` (`268` LOC, register `"ytlite_curation.js"` in `_ALLOWED_STATIC`, `?v=19`). artifact: baoserver/portal/static/playback_studio.js

### Wave 3 — Deploy Packaging & Blocking Architecture Gates (`A4`)
- [x] T8 (A4): Update `deploy/lxc/README.md` and CT 510 deployment packaging so `vendor/ytlite/ytlite_core/` is bundled explicitly (not omitted by `git archive`), `/opt/baoserver/venv` installs `httpx>=0.25` + `yt-dlp>=2026.11.23` + `-e vendor/ytlite`, and `deno` binary + `ffmpeg` are verified on CT 510. artifact: deploy/lxc/README.md
- [x] T9 (Verify): Add unit & integration tests for `TV-1..TV-6` (`baoserver/tests/test_v11_ytlite_submodule.py`) and run all blocking gates (`unittest` both system stdlib Python & `uv` venv, `leak_guard` 0 hits, AST `SCC > 1: 0` & `0` new upward imports, `0` non-test files `> 800` LOC, `ytlite_admin.py` & `range_proxy.py` untouched, zero JS `innerHTML`, `plan-validate` `verified` PASS). artifact: baoserver/tests/test_v11_ytlite_submodule.py
