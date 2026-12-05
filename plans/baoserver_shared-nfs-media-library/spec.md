# Specification: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

## Purpose

Provide a single-writer (`baoserver` CT 510 `rw`), multi-reader (`ytlite` CT 105 `ro=1`) shared NFS media library under `/srv/baoserver/shared-media` with zero-PII content-addressed storage, O(64 KiB) chunked byte-range streaming, 3-tier playback fallback, bounded `ffmpeg -movflags +faststart` background ingest, and pin-safe quota GC.

## Requirements

### Requirement: Canonical Zero-PII Layout and Atomic Commit
`SharedMediaStore` MUST store tracks at `<shared_dir>/v1/<vid[:2]>/<video_id>/{audio.m4a,cover.jpg,meta.json}` with zero `user_id`, zero PII, zero SQLite files, and zero `flock`/`xattr`. `meta.json` MUST be committed last via same-directory `.tmp.<host>.<pid>.<uuid>` + `os.fsync()` + `os.replace()` with `0o755` directories and `0o644` files.

#### Scenario: Atomic commit readable by CT 105 ro=1
- GIVEN `MediaIngestWorker` finishes remuxing `audio.m4a` for `dQw4w9WgXcQ`
- WHEN `SharedMediaStore.commit_track()` writes `audio.m4a` and `meta.json`
- THEN `audio.m4a` is synced and replaced before `meta.json`, permissions are `0644`/`0755`, and `has_ready("dQw4w9WgXcQ")` returns `True`.

### Requirement: Chunked O(64 KiB) Byte-Range Serving
`file_range.serve_file_range()` MUST stream files in `64 KiB` chunks without loading the whole file into memory, supporting `HEAD` and `GET` with `200 OK`, `206 Partial Content`, and `416 Range Not Satisfiable`.

#### Scenario: Multi-hour M4A byte-range seek
- GIVEN a cached `audio.m4a` of size 50 MiB
- WHEN the speaker requests `GET /ainirobot/yt/<token>.m4a` with `Range: bytes=1048576-2097151`
- THEN `baoserver` responds `206 Partial Content` with `Content-Type: audio/mp4`, `Content-Range: bytes 1048576-2097151/52428800`, and streams `64 KiB` chunks.

### Requirement: 3-Tier Playback Resolution and NAS Offline Safety
`stream_ytlite_video()` MUST attempt Tier-1 `SharedMediaStore` first, fall back non-blockingly to Tier-2 live `ytlite_core` / `RangeAudioProxy` on cache miss or NAS `OSError`, and optionally enqueue Tier-3 background ingest. Missing or unmounted `shared_dir` MUST NOT crash startup or block live playback.

#### Scenario: NAS offline during speaker playback
- GIVEN `shared_dir` is unmounted or raises `OSError`
- WHEN a speaker or alarm requests playback
- THEN `SharedMediaStore` degrades cleanly and `stream_ytlite_video()` streams Tier-2 live audio (or WAV chime fallback when `allow_chime_fallback=True`).

### Requirement: Pin Protection and CT 510 Sole Quota GC
`media_gc.sweep_unpinned_cache()` MUST never delete any `video_id` referenced in `media_playlist_items` or `box_alarms`, and MUST evict oldest unpinned entries by LRU until unpinned usage is at or below `cache_max_unpinned_gb`.

#### Scenario: Alarm ringtone protected during GC sweep
- GIVEN `video_id` `"abc12345678"` is bound in `box_alarms` and unpinned cache exceeds `max_unpinned_bytes`
- WHEN `sweep_unpinned_cache()` runs
- THEN `"abc12345678"` is preserved while older unpinned directories are removed.

### Requirement: Portal Offline Status & Zero-innerHTML UI
Portal endpoints and UI (`playback_studio.js`, `box_alarms.js`) MUST expose `cached_offline` status and manual pin actions without using `innerHTML`.

#### Scenario: Manual pin from Playback Studio
- GIVEN an authenticated user clicks the cache/pin button for a playlist track
- WHEN `POST /api/portal/media/cache/pin` succeeds
- THEN background ingest is enqueued and UI updates via DOM `textContent` with zero `innerHTML`.

## Acceptance Checks

1. `rg -n "innerHTML" baoserver/portal/static/playback_studio.js baoserver/portal/static/box_alarms.js` returns 0 matches.
2. `wc -l baoserver/providers/media/range_proxy.py` is `<= 800` (target `<= 720`); `shared_store.py <= 400`, `file_range.py <= 220`, `media_ingest.py <= 380`, `media_gc.py <= 240`.
3. Architectural import test confirms `0` upward imports (`core <- edge <- providers <- agent <- portal`) and `0` SCC cycles.
4. Unit tests verify `200`/`206`/`416` chunked Range streaming, atomic `meta.json` last-write order, per-`video_id` ingest dedup, NAS offline fallback, and GC pin protection.
