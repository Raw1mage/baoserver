# Spec: baoserver_ytlite-core-submodule

## Purpose

Integrate `ytlite` as a Git Submodule (`vendor/ytlite`) exposing a headless `ytlite_core` package wrapped by `baoserver/providers/media/ytlite_bridge.py`, and extend `baoserver`'s Portal API and pure-DOM Shell UI (`/portal/ytlite` + `ytlite_curation.js`) so users can search YouTube, paste URLs/playlists, browse channels, and curate playlists like `"希希歌單"` track-by-track.

## Requirements

### Requirement: Upstream `ytlite_core` Submodule Contract (`A1`)
`ytlite` MUST expose a zero-side-effect `ytlite_core` package (`pyproject.toml`, `YtliteCoreConfig` DI, `search_videos(page=...)`, URL parser, channel/playlist expansion w/ `lengthSeconds`, `itag 140` + `yt-dlp` fallback, `_transport` test seam) pushed to `origin` before `baobao` pins `vendor/ytlite`.

#### Scenario: Headless `ytlite_core` import without FastAPI or filesystem side effects
- **WHEN** `baoserver` imports `ytlite_core` with `invidious_url=None` and `enable_ytdlp_fallback=True`
- **THEN** the import succeeds without requiring `SESSION_SECRET_KEY`, `FastAPI`, or `/app/data/`

### Requirement: Tenant-Isolated `ytlite_bridge` & Expanded Portal API (`A2`, `A3`)
`baoserver/providers/media/ytlite_bridge.py` (`<= 350` LOC) MUST have `0` upward imports and scope cache keys by `user_id`; `ytlite_routes.py` (`<= 350` LOC) and `playlist_routes.py` (`<= 550` LOC) MUST expose paginated search, URL/playlist/channel resolve, and single/batch `+ Add to Playlist`.

#### Scenario: Search and add track to `"希希歌單"`
- **WHEN** an entitled user searches YouTube or pastes a playlist URL and clicks `+ 加入「希希歌單」`
- **THEN** the track is added via `POST /api/portal/playlists/{pid}/items`, shows `已加入 ✓`, and other users cannot mutate that playlist (`404`)

### Requirement: Pure-DOM Curation Shell UI & CT 510 Submodule Bundle (`A4`)
`ytlite_curation.js` (`<= 350` LOC) and `ytlite.js` (`<= 450` LOC) MUST use zero `innerHTML`, and CT 510 deployment packaging MUST explicitly bundle `vendor/ytlite/ytlite_core/` alongside `deno`/`ffmpeg`/`yt-dlp`.

#### Scenario: CT 510 deploy verification
- **WHEN** CT 510 deployment bundle is unpacked without `git archive` submodule omission
- **THEN** `python3 -c "import ytlite_core"` succeeds and `deno`, `ffmpeg`, and `yt-dlp` are present

## Acceptance Checks

- `bun "$HOME/.local/share/opencode/skills/plan-builder/scripts/plan-validate.ts" plans/baoserver_ytlite-core-submodule --target-state planned --placeholders block` -> `PASS`.
- `python3 -m unittest discover -s baoserver/tests -v` -> 100% pass (after Wave 3).
- `rg -n "innerHTML|outerHTML|insertAdjacentHTML" baoserver/portal/static/` -> `0` hits.
