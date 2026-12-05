# Bug Report: Channel Recent Videos Not Visible & Cannot Curate Playlists (`/portal/media#prefs`)

- **Date**: 2026-12-05
- **Work Order**: `RECON-media-recent-videos`
- **Reporter**: `pkcs12` (live CT 510 test on `https://baoserver.example.com/portal/media#prefs`)
- **Severity**: High (core playlist curation & channel preview UX broken)

## Symptom

When clicking `"查看近期影片"` on a subscribed YouTube channel under `/portal/media#prefs`:
1. The status banner displays `"已載入「十萬個為什麼 | Tell Me Why」，共 15 部近期影片。"`, yet **nothing appears in the user's viewport**.
2. Even if located, the rendered output provides **no way to curate/add** those loaded videos into a playlist or play them.
3. Furthermore, `/portal/media` stacks all 4 sections (`#playlists`, `#discover`, `#play-history`, `#prefs`) vertically in one long page instead of showing only the active sidebar leaf section.

## Root Causes (Grounded in Live Code)

### RC-1: Collapsed `<details>` Off-Screen Below Channel List (`media_channels.js:62-82`, `views_pages.py:204-205`)
- `baoserver/portal/static/media_channels.js:125-126` calls `renderPreview(data.channel || ch, videos)` and sets the top status banner (`setChannelFeedback(...)`).
- `renderPreview` (`media_channels.js:62-82`) populates `#media-preview-box`, which sits **below** `#media-channels-list` (`baoserver/portal/views_pages.py:204-205`). When a user has multiple channels, `#media-preview-box` is pushed below the fold.
- Worse, `media_channels.js:69-70` wraps the video list inside `<details class="legacy-details section-gap-sm">` **without `details.open = true`**, so the video list is **collapsed by default** even if the user scrolls down.

### RC-2: Plain-Text `<li>` Output with Zero Playlist/Playback Actions (`media_channels.js:77-80`)
- `media_channels.js:77-79` only renders:
  ```js
  for (const v of list) ul.appendChild(el("li", null, `${v.title || v.video_id} (${v.video_id})`));
  ```
- There are **zero** controls to:
  - Select a target playlist and add single/multi-selected videos (`POST /api/portal/playlists/{playlist_id}/items`)
  - Play in browser (`BaoStickyPlayer.playBrowserTrack`) or push to speaker (`POST /api/portal/devices/{devid}/playback/play`)
  - Bind a track as an alarm ringtone (`set-alarm`)
- `playback_studio.js` (`initPlaybackStudio`) implements playlist-add and Implicit Dynamic Queue only inside `#studio-playlists-root` / `#studio-discover-root`, completely isolated from `media_channels.js`.

### RC-3: Multi-Section Stacked Dump on `/portal/media` (`views_pages.py:187-232`, `app.js:105`)
- `baoserver/portal/views_pages.py:187-232` renders `#playlists`, `#discover`, `#play-history`, and `#prefs` all visible simultaneously on `/portal/media`.
- `baoserver/portal/static/app.js:105` listens to `hashchange` and updates `syncFlatSidebarActive(page)`, but **never toggles `.hidden` on the 4 media sections** — violating the 1-level flat sidebar rule ("sidebar click shows only that section").

## Recommended Modular Fix Plan (For `[Portal Engineer]`)

Keep all files `<= 800` LOC (currently `media_channels.js` is `339` LOC, `playback_studio.js` is `309` LOC, `media_prefs.js` is `< 250` LOC) and zero `innerHTML`:

1. **Fix Channel Recent Videos Rendering & Immediate Visibility (`media_channels.js` / `views_pages.py`)**:
   - Place `#media-preview-box` cleanly (or auto-scroll into view `previewBox.scrollIntoView({ behavior: "smooth", block: "nearest" })`) and **remove the collapsed `<details>` wrapper** (or render an open interactive track table directly, not collapsed).
   - Render each fetched video as an interactive track row (`title`, `duration`, checkbox for multi-select, `試聽` browser button, `投放音箱` button, and `+ 加入播放清單` dropdown/button wired to `/api/portal/playlists` + `/api/portal/playlists/{pid}/items`), plus a batch `"全部/已選加入清單"` bar.
   - Emit a custom DOM event or callback (`onPlaylistMutated`) so `playback_studio.js` refreshes `#playlists` state immediately.
2. **Enforce Single-Section View Switching on `/portal/media` (`media_prefs.js` / `app.js` / `views_pages.py`)**:
   - Add a `syncMediaHashSection()` helper on `DOMContentLoaded` and `hashchange` that shows **only** the active section (`#playlists` default, `#discover`, `#play-history`, or `#prefs`) and hides the other three with `.hidden` — eliminating the full-page multi-section dump.
3. **Verification**:
   - Add unit/DOM or Playwright check verifying clicking `"查看近期影片"` renders visible interactive track rows with `"加入播放清單"` controls, and switching sidebar hashes shows only 1 section at a time.
   - Run `python3 -m unittest discover -s baoserver/tests -v` and `rg -n "innerHTML" baoserver/portal/static/`.
