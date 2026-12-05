# Tasks: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

- [x] **T1: Config Schema & Example Extension**
  - Extend `MediaConfig` in `baoserver/core/config_schema.py` + loader in `baoserver/core/config.py` with `shared_dir`, `cache_max_unpinned_gb`, `cache_ingest_concurrency`, `cache_on_play`, `ffmpeg_bin`.
  - Document `[media]` shared NFS keys cleanly in `deploy/baoserver.toml.example`.

- [x] **T2: Leaf `file_range.py` & `shared_store.py` (`0` Upward Imports)**
  - Implement `baoserver/providers/media/file_range.py` (`<= 220` LOC): O(64 KiB) chunked byte-range iterator (`HEAD`/`GET` `200`/`206`/`416`).
  - Implement `baoserver/providers/media/shared_store.py` (`<= 400` LOC): `v1/<vid[:2]>/<video_id>/` layout, zero PII/SQLite/`flock`, atomic `.tmp.<host>.<pid>.<uuid>` + `os.fsync()` + `os.replace()` (`meta.json` last, `0644`/`0755`), NAS offline safety.

- [x] **T3: 3-Tier `range_proxy.py` Shrink & Delegation**
  - [x] split: baoserver/providers/media/range_proxy.py — extract static byte-range logic into `file_range.py` (`<= 220` LOC) and Tier-1 lookup into `shared_store.py` (`<= 400` LOC) so `range_proxy.py` shrinks from `785` to `<= 720` LOC (`712` LOC verified).
  - Refactor `baoserver/providers/media/range_proxy.py` (`<= 720` LOC) to delegate `serve_static_media_file()` to `file_range.serve_file_range()` and check `SharedMediaStore` Tier-1 hits before Tier-2 live `ytlite_core` streaming in `stream_ytlite_video()`.

- [x] **T4: Background Ingest Worker & CT 510 Sole GC**
  - Implement `baoserver/providers/media/media_ingest.py` (`<= 380` LOC): bounded `ThreadPoolExecutor`, per-`video_id` dedup, `yt-dlp`/`ytlite_core` fetch + `ffmpeg -movflags +faststart` remux/transcode + optional `cover.jpg` + atomic commit.
  - Implement `baoserver/providers/media/media_gc.py` (`<= 240` LOC): LRU unpinned eviction protecting `media_playlist_items` + `box_alarms` `video_id`s via injected callback.
  - Wire `SharedMediaStore`, `MediaIngestWorker`, and periodic GC in `baoserver/main.py`.

- [x] **T5: Portal API Triggers & Zero-`innerHTML` UI**
  - Enqueue ingest on playlist item add/import (`playlist_routes.py` / `playlists.py`) and YouTube alarm bind (`box_controls_routes.py` / `playlist_routes.py`).
  - Add `GET /api/portal/media/cache/status`, `POST /api/portal/media/cache/pin`, and `cached_offline` enrichment on track/alarm responses.
  - Update `baoserver/portal/static/playback_studio.js` and `baoserver/portal/static/box_alarms.js` with `離線可用` badges and pin button using `0` `innerHTML`.

- [x] **T6: Verification & Gates**
  - Add unit/integration tests covering TV-1..TV-8 (`file_range`, `shared_store`, `media_ingest`, `media_gc`, `range_proxy` 3-tier, portal cache API).
  - Run full test suite, LOC ceiling check (`range_proxy.py <= 800`), zero-`innerHTML` check, layer DAG / zero SCC check, and `leak_guard.py`.
