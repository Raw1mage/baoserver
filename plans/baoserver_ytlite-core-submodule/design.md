# Design: baoserver_ytlite-core-submodule

## Context

In the current `baoserver/` codebase:
- `baoserver/providers/media/` has `ytlite.py` (`423` LOC), `playlist_ingest.py` (`310` LOC), `ytdlp_client.py` (`325` LOC), `rss_channels.py` (`601` LOC), `standalone.py` (`220` LOC), and `range_proxy.py` (`785` LOC, near `800` LOC ceiling).
- `baoserver/portal/ytlite_routes.py` (`140` LOC) currently serves only owner-only admin/probe endpoints (`/api/portal/admin/ytlite/*`) and `/portal/ytlite`, while `ytlite_admin.py` (`723` LOC) and `ytlite_coordinator.py` (`609` LOC) handle config/probe/queues.
- `baoserver/portal/static/ytlite.js` (`402` LOC) renders only the owner maintenance console (config, probe, queues, audit) and has no user-facing multi-source YouTube search + playlist track curation workflow (e.g., building `"希希歌單"`).
- Meanwhile, upstream `ytlite` (`git@github.com:Raw1mage/ytlite_i6plus.git`, `main`) has now shipped `ytlite-core==0.1.0` at commit `8406829ee85170edade755c497b0aba700e30667` (`pyproject.toml` with `httpx>=0.25`, `yt-dlp>=2026.11.23`, zero import-time side effects).
- Importantly, `/portal/ytlite` (`ytlite_routes.py:31`) is **owner-only** (`require_owner`), whereas `/portal/media#discover` (`views_pages.py`, `playback_studio.js`) is open to ALL `ytlite_entitled` users (including non-owner family members curating `"希希歌單"`).

Derived 1:1 from `idef0.json` (`A1..A4`) and `grafcet.json` (`S0..S4`), this design extracts `ytlite_core` upstream, pins it at `vendor/ytlite`, wraps it in `providers/media/ytlite_bridge.py`, and mounts a clean multi-source track curation shell in `baoserver`.

## Goals / Non-Goals

### Goals
- Extract a zero-side-effect `ytlite_core` package upstream and pin it via `git submodule` at `vendor/ytlite` (outside `baoserver/` so `module_contract` scans `baoserver/` cleanly).
- Wrap `ytlite_core` in `baoserver/providers/media/ytlite_bridge.py` (`<= 350` LOC, `0` upward imports) with Invidious + `yt-dlp` fallback and per-tenant cache isolation.
- Expand `ytlite_routes.py` (`<= 350` LOC) & `playlist_routes.py` (`<= 550` LOC) and build `ytlite_curation.js` (`<= 350` LOC, zero `innerHTML`) so users can pick a target playlist (e.g., `"希希歌單"`), search/paste URL/browse channels, and 1-click add tracks (`已加入 ✓`), `試聽`, `投放`, or `設為鬧鐘`.
- Stay 100% compatible with `baoserver_mcp-agent-onboarding` (`DD-6` single-view IA, `DD-7` collapsible sidebar, `?v=19`).

### Non-Goals
- Modifying `baoserver/` or `.gitmodules` during this planning pass.
- Touching `ytlite_admin.py` (`723` LOC) or `range_proxy.py` (`785` LOC).

## Decisions

### DD-1: Upstream `ytlite_core` Submodule Pin & Exact Exported API (`A1`)
- **Pinned Submodule**: `git submodule add git@github.com:Raw1mage/ytlite_i6plus.git vendor/ytlite` pinned to `main` @ `8406829ee85170edade755c497b0aba700e30667` (`ytlite-core==0.1.0`, `httpx>=0.25`, `yt-dlp>=2026.11.23`).
- **Exact Exported API (`ytlite_core`)**:
  - Config: `YtliteCoreConfig(invidious_url=None, transport=None, enable_ytdlp_fallback=True, timeout_s=10.0, ...)`
  - Async Client (`YtliteCoreClient`): `search_videos(query, page=1, limit=20)`, `get_video_metadata(video_id)`, `get_channel_details(channel_id_or_handle)`, `get_channel_playlists(channel_id_or_handle)`, `get_playlist_details(playlist_id)` (with `length_seconds`), `resolve_audio_stream(video_id)`.
  - Models: `Track`, `ParsedYouTubeUrl`, `SearchResult`, `VideoMetadata`, `ChannelDetails`, `ChannelPlaylistSummary`, `PlaylistDetails`, `AudioStreamInfo`.
  - Sync Helpers: `parse_youtube_url(url)`, `extract_youtube_video_id(raw)`.

### DD-2: `providers/media/ytlite_bridge.py` Lazy Import, Async-to-Sync & Tenant Cache (`A2`)
- Create `baoserver/providers/media/ytlite_bridge.py` (`<= 350` LOC) importing only `core/` (`core/config.py`, `core/media_models.py`) — **zero** imports from `edge/`, `agent/`, or `portal/`.
- **Host Stdlib Test Isolation**: Host `/usr/bin/python3` runs core stdlib tests WITHOUT global `httpx`/`yt-dlp`, while CT 510 runs inside `/opt/baoserver/venv/` (and `uv`/test venv on dev host). Therefore `ytlite_bridge.py` MUST **lazily import** `ytlite_core.client` / `httpx` inside bridge calls/initialization (adding `vendor/ytlite` to `sys.path` if not editable-installed), and fail loud (`YtliteError("YTLITE_CORE_UNAVAILABLE", ...)`) only when invoked without runtime deps.
- **Deadlock-Free Async Bridge**: Run `YtliteCoreClient` async coroutines via a bounded thread/event-loop helper so Portal's synchronous `ThreadingHTTPServer` never deadlocks.
- Map `ytlite_core` models (`Track`, `PlaylistDetails`, `AudioStreamInfo`, etc.) into `baoserver.core.media_models.MediaTrack` and `UpstreamAudioStream`, scoping in-memory TTL caches strictly by `(user_id, op, normalized_key)`.
- Keep `providers/media/ytlite.py` (`423` LOC) and `playlist_ingest.py` (`310` LOC) backwards-compatible while delegating shared URL parsing / playlist expansion to `ytlite_bridge.py` where helpful.

### DD-3: Expanded Portal API & Optional MCP Seam (`A3`)
- Extend `baoserver/portal/ytlite_routes.py` (`140 -> ~320 <= 350` LOC):
  - Keep `/api/portal/admin/ytlite/*` strictly `require_owner(ctx)`.
  - Add authenticated & `ytlite_entitled` (or `owner`) user discovery endpoints:
    - `GET /api/portal/ytlite/search?q=...&page=1`
    - `POST /api/portal/ytlite/resolve` (`{ "url": "..." }` -> detects `video` / `playlist` / `channel` and returns normalized tracks)
    - `GET /api/portal/ytlite/channel/{channel_id}` (recent uploads + channel playlists)
    - `GET /api/portal/ytlite/playlist/{playlist_id}` (expanded tracks with `length_seconds`)
- Extend `baoserver/portal/playlist_routes.py` (`462 -> ~510 <= 550` LOC) to support idempotent duplicate-safe track membership check (`existing_video_ids`) and clean batch add (`POST /api/portal/playlists/{pid}/items`).
- **MCP Extension Seam**: Document `bao_search_youtube(query, page=1)` and `bao_add_playlist_track(playlist_id, video_id, title?, ...)` for `baoserver/portal/mcp_tools.py` (added only after `baoserver_mcp-agent-onboarding` Wave 2 lands `mcp_tools.py`).

### DD-4: Dual-Mount Track Curation Shell (`/portal/media#discover` + `/portal/ytlite`) & CT 510 Packaging (`A4`)
- **Multi-Tenant Access Dual-Mount (`<= 350` LOC, zero `innerHTML`)**:
  - Because `/portal/ytlite` is **owner-only** (`require_owner`), `baoserver/portal/static/ytlite_curation.js` (`<= 350` LOC, zero `innerHTML`, registered in `views_shell._ALLOWED_STATIC` `?v=19`) MUST mount cleanly onto **BOTH**:
    1. `/portal/media#discover` (inside `#discover`, replacing/upgrading `#studio-discover-root` cleanly for **all `ytlite_entitled` users** curating `"希希歌單"` right next to `"播放清單"`, while preserving `#disc-search-query` and `#disc-search-btn` IDs/compatibility for existing Wave 5b DOM E2E tests!).
    2. `/portal/ytlite` (`#ytlite-curation-root`, for owners alongside owner maintenance sections).
  - **Target Playlist Bar**: Select existing playlist (e.g. `"希希歌單"`) or quick-create a new playlist inline; tracks already in the selected playlist show an `已加入 ✓` badge.
  - **Multi-Source Discovery Tabs**: (1) 關鍵字搜尋 (with `"載入更多"` pagination, `#disc-search-query` / `#disc-search-btn` compatible), (2) 貼上 YouTube 網址/清單, (3) 頻道瀏覽.
  - **Per-Track Row Actions**: `＋ 加入「<target_playlist>」`, `🎧 試聽` (`BaoStickyPlayer`), `🔊 投放音箱`, `⏰ 設為鬧鐘`, plus multi-select `"批次加入歌單"`.
  - Wire mount cleanly in `playback_studio.js` (`309 -> ~315` LOC) and `ytlite.js` (`402 -> ~425` LOC).
- **CT 510 Deployment Packaging Gate (`deploy/lxc/README.md`)**:
  - Update `deploy/lxc/README.md` with explicit CT 510 steps: bundle `vendor/ytlite/ytlite_core/` (since `git archive` skips git submodules), install `httpx>=0.25` + `yt-dlp>=2026.11.23` + `-e vendor/ytlite` inside `/opt/baoserver/venv/`, and verify `deno` binary + `ffmpeg` on CT 510.

## Risks / Trade-offs

- **Upstream 21 unpushed commits**: Blocked cleanly by `S0 -> S1` gate until `ytlite ★main` pushes `ytlite_core` to `origin`.
- **`git archive` submodule omission**: Mitigated by explicit deploy bundle checklist (`tar` / `git-archive-all` / explicit `vendor/ytlite/ytlite_core` copy + import smoke check on CT 510).
- **LOC ceilings**: `ytlite_admin.py` (`723` LOC) and `range_proxy.py` (`785` LOC) are untouched; all new modules stay `<= 350` LOC.

## Critical Files

| File | Current LOC | Planned Delta / Target LOC | Exact Hook / Anchor |
| --- | ---: | ---: | --- |
| `vendor/ytlite/ytlite_core/` | *(submodule)* | *(upstream)* | Headless `ytlite_core` package outside `baoserver/` |
| `baoserver/providers/media/ytlite_bridge.py` | *(new)* | `<= 350` | `YtliteBridge` adapter (`0` upward imports, tenant-scoped cache) |
| `baoserver/providers/media/ytlite.py` | `423` | `+15 -> ~438` | Optional delegation to shared URL/resolve helpers |
| `baoserver/providers/media/playlist_ingest.py` | `310` | `+15 -> ~325` | Reuse `ytlite_core` playlist/channel expansion |
| `baoserver/portal/ytlite_routes.py` | `140` | `+180 -> ~320` | Add `/api/portal/ytlite/{search,resolve,channel,playlist}` |
| `baoserver/portal/playlist_routes.py` | `462` | `+45 -> ~507` | Duplicate-safe membership & batch `+ Add to Playlist` |
| `baoserver/portal/views_shell.py` | `267` | `+3 -> ~270` | Register `"ytlite_curation.js"` in `_ALLOWED_STATIC` (`?v=19`) |
| `baoserver/portal/views_pages.py` | `324` | `+15 -> ~339 <= 360` | Add `#ytlite-curation-root` mount in `render_ytlite_body_html` & preserve `#discover` mount |
| `baoserver/portal/static/ytlite_curation.js` | *(new)* | `<= 350` | Dual-mount target playlist bar, multi-source tabs (`#disc-search-query`/`#disc-search-btn` compatible), per-track `+加入`/`試聽`/`投放`/`鬧鐘` |
| `baoserver/portal/static/playback_studio.js` | `309` | `+6 -> ~315` | Delegate `#discover` to `ytlite_curation.js` when loaded, refreshing playlists on add |
| `baoserver/portal/static/ytlite.js` | `402` | `+23 -> ~425` | Mount `ytlite_curation.js` on `#ytlite-curation-root` (`<= 450` LOC, zero `innerHTML`) |
