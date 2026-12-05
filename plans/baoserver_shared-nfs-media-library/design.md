# Design: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

## Context

`pkcs12` approved **Scheme A (Single-Writer Shared `rawdb` NFS Media Library)**:
- **Host / Storage Boundary (`wuyangadmin` provisioned)**:
  - CT 510 (`baoserver`) mounts `/srv/baoserver/shared-media` read-write (`rw`, `uid 999:gid 996`). CT 510 is the **sole writer and sole garbage collector**.
  - CT 105 (`ytlite`) mounts the same `rawdb` dataset read-only (`ro=1`), enabling zero-duplicate audio sharing without NFS lock contention.
- **SQLite vs NFS Separation**:
  - All SQLite databases (`portal.db`) stay on fast CT 510 local `mp0` (`/srv/baoserver/state/`).
  - Zero `user_id`, zero PII, zero SQLite files, and zero `flock`/`xattr` are ever written to `shared_media_dir`.

## Goals / Non-Goals

### Goals
- **IDEF0 `A1` (Layout & Health)**: Provide content-addressed `v1/<vid[:2]>/<video_id>/` storage with atomic `meta.json` last-commit markers and NAS offline safety.
- **IDEF0 `A2` (Chunked Range & 3-Tier Streaming)**: Serve Tier-1 local hits via O(64 KiB) chunked `HEAD`/`GET`/`Range` (`200`/`206`/`416`), shrinking `range_proxy.py` (`785` -> `<= 720` LOC), with non-blocking Tier-2 live fallback.
- **IDEF0 `A3` (Background Ingest & Remux)**: Deduplicate per-`video_id` jobs, remux/transcode via `ffmpeg -movflags +faststart`, and commit atomically (`0644`/`0755`).
- **IDEF0 `A4` (Pinning, Quota GC & Portal UI)**: Protect `media_playlist_items` and `box_alarms` `video_id`s from eviction, sweep unpinned cache over `cache_max_unpinned_gb`, and expose `cached_offline` badges + pin UI (`0` `innerHTML`).

### Non-Goals
- Proxmox/PVE host or ZFS/NFS mount provisioning (`wuyangadmin` scope).
- CT 105 `ytlite` consumer code (`ytlite` repo scope).
- Speaker firmware or MQTT wire protocol changes.

```
[baoserver/core/config_schema.py] (MediaConfig: shared_dir, cache_max_unpinned_gb, ...)
        ▲
        │ (imports core only)
[baoserver/providers/media/]
  ├── file_range.py     (<= 220 LOC) — O(64 KiB) chunked byte-range iterator (HEAD/GET 200/206/416)
  ├── shared_store.py   (<= 400 LOC) — v1/<vid[:2]>/<video_id>/ layout, atomic meta.json commit, NAS offline safety
  ├── media_ingest.py   (<= 380 LOC) — bounded worker, per-video_id dedup, ffmpeg -movflags +faststart
  ├── media_gc.py       (<= 240 LOC) — CT 510 sole GC LRU sweep (pinned IDs injected via callback)
  └── range_proxy.py    (<= 720 LOC) — shrinks from 785 LOC; delegates static & Tier-1 hits to file_range + shared_store
        ▲
        │ (portal imports providers/media; providers NEVER import portal)
[baoserver/portal/]
  ├── playlist_routes.py / playlists.py       — auto-enqueue on playlist add + /api/portal/media/cache/(status|pin)
  ├── box_controls_routes.py / box_controls.py — auto-enqueue on YouTube alarm ringtone bind + cached_offline flag
  └── static/{playback_studio.js,box_alarms.js} — offline-ready badges & manual pin button (0 innerHTML)
```

## Decisions

### DD-1: Canonical Zero-PII NFS Layout & Atomic Read-Only-Safe Commit (`shared_store.py`)
- Content-addressed directory per validated YouTube `video_id` (`^[A-Za-z0-9_-]{6,32}$`):
  - `<shared_dir>/v1/<vid[:2]>/<video_id>/audio.m4a` (canonical `audio/mp4`, `-movflags +faststart`)
  - `<shared_dir>/v1/<vid[:2]>/<video_id>/cover.jpg` (optional thumbnail)
  - `<shared_dir>/v1/<vid[:2]>/<video_id>/meta.json` (written **LAST** as atomic readiness commit marker)
- **Write Protocol (Safe for CT 105 `ro=1` Readers)**:
  1. Create parent directories with `0o755`.
  2. Write each artifact to a same-directory temp file `.tmp.<hostname>.<pid>.<uuid>`.
  3. Call `f.flush()` + `os.fsync(f.fileno())`, `os.chmod(tmp_path, 0o644)`, then `os.replace(tmp_path, final_path)`.
  4. `meta.json` is written and `os.replace()`d **only after** `audio.m4a` (and optional `cover.jpg`) are durable on disk.
  5. A track is considered **ready** (`has_ready(video_id)`) only if `meta.json` parses cleanly with `schema_version == 1` and `audio.m4a` exists with `st_size > 0`.

### DD-2: Chunked O(64 KiB) Byte-Range Serving & Shrinking `range_proxy.py` (`file_range.py`)
- `baoserver/providers/media/range_proxy.py` is currently `785` LOC (near the `800` LOC hard ceiling).
- Extract byte-range parsing and chunked file iteration into leaf module `baoserver/providers/media/file_range.py` (`<= 220` LOC):
  - `parse_byte_range(range_header: str, total_size: int) -> tuple[int, int] | None | Literal["invalid"]`
  - `serve_file_range(req: Any, file_path: str, content_type: str, *, chunk_size: int = 65536) -> MediaResponse`
  - Yields `64 KiB` slices via `stream=` iterator on `MediaResponse` for `GET`, and `b""` with exact `Content-Length` / `Content-Range` / `Accept-Ranges: bytes` headers for `HEAD`.
  - Returns `416 Range Not Satisfiable` (`Content-Range: bytes */<total>`) for out-of-bounds or inverted ranges, and `206 Partial Content` for valid `bytes=...` ranges.
- `range_proxy.py` delegates both `serve_static_media_file(req, media_dir)` and Tier-1 `SharedMediaStore` hits to `serve_file_range()`, shrinking `range_proxy.py` below `720` LOC.

### DD-3: 3-Tier Playback Resolution (`stream_ytlite_video`)
- **Tier 1 (Local NFS Hit)**: If `shared_store` is configured, mounted, and `shared_store.open_ready_audio(video_id)` returns an `audio.m4a` path, immediately call `serve_file_range(req, path, "audio/mp4")` and record `coordinator.record_stream(True, resp.status, video_id, None, source="shared_nfs")`.
- **Tier 2 (Non-Blocking Live Proxy)**: On cache miss, `shared_dir == ""`, or NAS `OSError`, fall straight through to existing `ytlite_client.open_audio_stream(...)` without blocking HTTP playback on `ffmpeg` or download.
- **Tier 3 (Background Ingest + `ffmpeg -movflags +faststart`)**:
  - `MediaIngestWorker` (`baoserver/providers/media/media_ingest.py`, `<= 380` LOC) maintains a bounded `ThreadPoolExecutor(max_workers=cache_ingest_concurrency)` and an in-process `_inflight: set[str]` guarded by `threading.Lock` so concurrent triggers for the same `video_id` deduplicate to one job.
  - Downloads best M4A (`itag 140` / `yt-dlp`) or remuxes/transcodes via `ffmpeg -y -i <src> -vn -c:a copy -movflags +faststart` (falling back to `-c:a aac -b:a 128k -movflags +faststart` if input codec is not AAC-in-MP4), optionally downloads `cover.jpg`, and commits via `SharedMediaStore.commit_track(...)`.
  - Trigger points:
    1. Playlist item add (`POST /api/portal/playlists/{id}/items` & import) -> fire-and-forget `ingest_worker.enqueue(video_id, ...)`.
    2. YouTube alarm ringtone bind (`box_controls_routes.py` / `playlist_routes.py` `set-alarm`) -> fire-and-forget `ingest_worker.enqueue(video_id, ...)` so alarms become immune to internet outages.
    3. Manual pin (`POST /api/portal/media/cache/pin`) -> enqueues ingest and returns current status.
    4. Optional play-through caching (`MediaConfig.cache_on_play == True`) -> enqueues on Tier-2 miss.

### DD-4: CT 510 Sole GC & Pin Protection (`media_gc.py`)
- `baoserver/providers/media/media_gc.py` (`<= 240` LOC) exposes `sweep_unpinned_cache(store: SharedMediaStore, pinned_video_ids: AbstractSet[str], max_unpinned_bytes: int) -> GcSweepResult`.
- **Upward-Import-Free Pin Collection**: `baoserver/main.py` (or `PortalRuntime` wiring) passes a `pinned_ids_fn` callback querying SQLite:
  - `SELECT DISTINCT video_id FROM media_playlist_items WHERE video_id != ''`
  - `SELECT DISTINCT ringtone_source FROM box_alarms WHERE ringtone_type = 'youtube' AND ringtone_source != ''`
- **Never Evict Pinned Tracks**: Any `video_id` in `pinned_video_ids` is unconditionally retained even if total pinned size exceeds `cache_max_unpinned_gb`.
- **LRU Unpinned Eviction**: Unpinned directories are sorted by `meta.json` `mtime` (oldest first) and deleted (`shutil.rmtree` with containment guard under `v1/`) until unpinned total `<= max_unpinned_bytes`. Orphan `.tmp.*` files older than `3600s` are also cleaned up.

### DD-5: NAS Offline Safety & Graceful Degradation
- Startup checks `shared_store.probe_health()` without raising if `shared_dir` is empty, unmounted, or permission-denied.
- Every `SharedMediaStore` read/write catches `OSError` / `json.JSONDecodeError`, logs a structured warning, marks store temporarily degraded (`mounted=False`), and lets Tier-2 live playback proceed uninterrupted.

### DD-6: Portal API & Zero-`innerHTML` UI Extensions
- **Config (`baoserver/core/config_schema.py`, `baoserver/core/config.py`, `deploy/baoserver.toml.example`)**:
  - Extend `MediaConfig` with: `shared_dir: str = ""`, `cache_max_unpinned_gb: float = 20.0`, `cache_ingest_concurrency: int = 2`, `cache_on_play: bool = False`, `ffmpeg_bin: str = "ffmpeg"`.
- **Portal API**:
  - Track/alarm serialization attaches `cached_offline: bool` when `shared_store` is attached.
  - `GET /api/portal/media/cache/status`: returns `{ok, configured, mounted, shared_dir, ready_count, pinned_count, unpinned_bytes, max_unpinned_bytes, inflight_count}`.
  - `POST /api/portal/media/cache/pin`: validates `video_id`, checks auth, enqueues `ingest_worker.enqueue(...)`, returns `{ok, video_id, status: "ready" | "queued" | "unavailable"}`.
- **Portal UI (`playback_studio.js`, `box_alarms.js`)**:
  - Render `離線可用` badge (`el("span", "badge badge-ok", "離線可用")`) when `cached_offline === true`, and a `快取` / `離線釘選` button calling `POST /api/portal/media/cache/pin` using pure DOM `createElement`/`textContent` (`0` `innerHTML`).

## Risks / Trade-offs

- **NAS Unmounted / Stale Handle**: Mitigated by `SharedMediaStore.probe_health()` catching `OSError` and transparently routing playback to Tier-2 live streaming.
- **Concurrent Duplicate Ingests**: Mitigated by `_inflight: set[str]` under `threading.Lock` in `MediaIngestWorker` (`A3`).
- **`range_proxy.py` LOC Ceiling**: Mitigated by extracting `file_range.py` (`A22`) and `shared_store.py` (`A1`) so `range_proxy.py` (`A21`) shrinks below `720` LOC.

## Critical Files

- `baoserver/core/config_schema.py`, `baoserver/core/config.py`, `deploy/baoserver.toml.example` (`A1`)
- `baoserver/providers/media/shared_store.py` (`A1`, `<= 400` LOC)
- `baoserver/providers/media/file_range.py` (`A22`, `<= 220` LOC)
- `baoserver/providers/media/range_proxy.py` (`A21`, `<= 720` LOC)
- `baoserver/providers/media/media_ingest.py` (`A31`, `A32`, `<= 380` LOC)
- `baoserver/providers/media/media_gc.py` (`A4`, `<= 240` LOC)
- `baoserver/portal/{playlist_routes.py,box_controls_routes.py}` & `baoserver/portal/static/{playback_studio.js,box_alarms.js}` (`A4`)

## Open Design Choices for `★main` / `pkcs12` Review
1. **Default `cache_on_play` value**: Recommended `False` (cache only playlist items, alarm ringtones, and manual pins to avoid filling NAS with one-off voice searches); toggleable to `True` in `baoserver.toml`.
2. **GC sweep cadence**: Periodic background timer every `3600s` + post-ingest check when unpinned bytes exceed `cache_max_unpinned_gb`.
3. **`cover.jpg` fetch policy**: Best-effort non-fatal thumbnail download during ingest (failure to fetch thumbnail never fails `audio.m4a` + `meta.json` commit).
