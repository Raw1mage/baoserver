# Proposal: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

## Why

1. **Zero Disk Audio Persistence Today**: `baoserver` currently persists only metadata and `video_id` references in SQLite (`media_playlists`, `media_playlist_items`, `box_alarms`) and proxies YouTube audio via short-lived upstream URLs (`RangeAudioProxy` / `ytlite_core`). If upstream YouTube URL resolution fails or internet connectivity drops—especially when a speaker alarm fires—the speaker falls back to a synthesized WAV chime or fails playback.
2. **Whole-File RAM Reads on Static Files**: `serve_static_media_file()` in `baoserver/providers/media/range_proxy.py` currently reads the entire file into memory via `f.read()`, which does not scale to multi-hour tracks over `2.5GbE` NFS.
3. **Cross-Service Media Sharing (`baoserver` + `ytlite`)**: `pkcs12` approved **Scheme A (Single-Writer Shared `rawdb` NFS Media Library)**:
   - CT 510 (`baoserver`) mounts `/srv/baoserver/shared-media` read-write (`rw`, `uid 999:gid 996`), acting as the sole writer and garbage collector.
   - CT 105 (`ytlite`) mounts the same `rawdb` dataset read-only (`ro=1`), enabling zero-duplicate audio sharing without NFS lock contention or SQLite-on-NFS corruption.

## What Changes

1. Add `[media]` shared NFS settings (`shared_dir`, `cache_max_unpinned_gb`, `cache_ingest_concurrency`, `cache_on_play`, `ffmpeg_bin`) to `MediaConfig`.
2. Add leaf modules `file_range.py` (`<= 220` LOC), `shared_store.py` (`<= 400` LOC), `media_ingest.py` (`<= 380` LOC), and `media_gc.py` (`<= 240` LOC) under `baoserver/providers/media/`.
3. Refactor `baoserver/providers/media/range_proxy.py` (`785` -> `<= 720` LOC) to delegate static & Tier-1 hits to `file_range.serve_file_range()` and fall back cleanly to Tier-2 live streaming.
4. Wire background ingest triggers on playlist add, YouTube alarm ringtone bind, and manual pin (`POST /api/portal/media/cache/pin`), plus `cached_offline` badges in `playback_studio.js` and `box_alarms.js` (`0` `innerHTML`).

## Capabilities

- Content-addressed zero-PII shared media cache (`v1/<vid[:2]>/<video_id>/{audio.m4a,cover.jpg,meta.json}`) safe for CT 510 `rw` + CT 105 `ro=1`.
- O(64 KiB) chunked HTTP `HEAD`/`GET`/`Range` (`200`/`206`/`416`) streaming over `2.5GbE` NFS.
- Non-blocking 3-tier playback (`SharedMediaStore` hit -> `ytlite_core` live -> background `ffmpeg -movflags +faststart` ingest).
- CT 510 sole GC owner protecting all `media_playlist_items` and `box_alarms` `video_id`s.

## Impact

- **Zero breaking changes**: If `shared_dir` is empty or unmounted, `baoserver` operates cleanly in live-only mode.
- **Speaker alarm resilience**: YouTube alarm ringtones become immune to internet drops once cached.
- **Multi-tenant isolation**: Zero `user_id` or PII on NFS; all tenant state remains in local SQLite `portal.db`.

## Effective Requirements

1. **Canonical Zero-PII NFS Layout**: Store only content-addressed YouTube media blobs (`v1/<vid[:2]>/<video_id>/audio.m4a`, optional `cover.jpg`, and atomic `meta.json` commit marker) on `shared_media_dir`. Zero `user_id`, zero PII, zero SQLite files, and zero `flock`/`xattr` on NFS.
2. **Atomic Read-Only-Safe Commits**: Write `meta.json` last via same-directory `.tmp.<host>.<pid>.<uuid>` + `os.fsync()` + `os.replace()` with `0644` files and `0755` directories so CT 105 (`ro=1`) never observes partial writes.
3. **Chunked O(64 KiB) Range Serving**: Replace whole-file `f.read()` with a streaming byte-range iterator supporting `HEAD` and `GET` (`200 OK`, `206 Partial Content`, `416 Range Not Satisfiable`) with `Content-Type: audio/mp4` (`-movflags +faststart`).
4. **3-Tier Playback Resolution**:
   - **Tier 1**: Local `shared_media_dir` hit (`meta.json` + `audio.m4a` valid) -> instant Range serving.
   - **Tier 2**: Cache miss or NAS unavailable -> non-blocking live `ytlite_core` / `RangeAudioProxy` streaming.
   - **Tier 3**: Bounded-concurrency background ingest worker (`ffmpeg` remux `itag 140` or AAC transcode with `-movflags +faststart`, per-`video_id` in-process dedup) triggered on playlist item add/pin, YouTube alarm ringtone bind (`box_alarms`), or optional play-through caching.
5. **CT 510 Sole GC & Pin Protection**: Never evict any `video_id` referenced in `media_playlist_items` or `box_alarms`. Enforce configurable `cache_max_unpinned_gb` via LRU sweep of unpinned entries.
6. **NAS Offline Safety**: Missing, unmounted, or I/O-erroring `shared_media_dir` must never crash `baoserver` startup or block live HTTP playback.
7. **Module & Security Discipline**: Keep `baoserver/providers/media/range_proxy.py` `<= 800` LOC (shrink via `shared_store.py` `<= 400` LOC and `file_range.py` `<= 220` LOC), preserve `0` upward imports (`core <- edge <- providers <- agent <- portal`), `0` SCC cycles, and `0` JS `innerHTML`.

## Scope

### In Scope
- `baoserver/core/config_schema.py`, `baoserver/core/config.py`, `deploy/baoserver.toml.example` (`[media]` shared cache settings)
- `baoserver/providers/media/{shared_store.py,file_range.py,media_ingest.py,media_gc.py,range_proxy.py}`
- `baoserver/main.py` wiring for `SharedMediaStore`, `MediaIngestWorker`, and `sweep_unpinned_cache`
- `baoserver/portal/{playlists.py,playlist_routes.py,box_controls.py,box_controls_routes.py}` & `baoserver/portal/static/{playback_studio.js,box_alarms.js}` (offline-ready badges, manual pin/cache endpoint, alarm/playlist auto-ingest triggers)
- Unit & integration tests under `baoserver/tests/`

### Out of Scope
- Proxmox/PVE host or ZFS/NFS bind-mount provisioning (`wuyangadmin` responsibility)
- CT 105 `ytlite` consumer implementation (`ytlite` repository responsibility)
- Modifying speaker firmware or MQTT wire protocol
