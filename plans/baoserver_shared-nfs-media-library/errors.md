# Error Catalogue & Outcome Codomain

## Error Catalogue

| Code | HTTP | Module | Condition | Recovery |
| --- | --- | --- | --- | --- |
| `SHARED_MEDIA_INVALID_ID` | `400` | `shared_store.py` | `video_id` fails `^[A-Za-z0-9_-]{6,32}$` or path escapes `v1/` | Reject request with 400; never touch filesystem |
| `SHARED_MEDIA_UNMOUNTED` | `503` (internal degrade) | `shared_store.py` | `shared_dir` empty, missing, or raises `OSError` | Mark `mounted=false`; fall back transparently to Tier-2 live stream |
| `RANGE_NOT_SATISFIABLE` | `416` | `file_range.py` | `Range: bytes=start-end` out of bounds or `start > end` | Return `416` with `Content-Range: bytes */<total>` |
| `INGEST_FFMPEG_FAILED` | `502` (background) | `media_ingest.py` | `yt-dlp` or `ffmpeg` exits non-zero / times out | Clean `.tmp.*` files; leave existing cache untouched; log failure |
| `INGEST_QUEUE_FULL` | `429` (non-fatal) | `media_ingest.py` | Bounded queue saturated or worker shut down | Skip enqueue without blocking playback or playlist save |
| `GC_SWEEP_IO_ERROR` | `500` (background) | `media_gc.py` | `OSError` scanning/unlinking unpinned NFS directory | Abort current entry cleanly and continue remaining sweep |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| shared_store.py | ready | ok | Shared media path validated or atomic commit succeeded | SharedMediaStore.open_ready_audio |
| shared_store.py | miss | empty | Track not yet cached in shared_dir (normal cache miss) | SharedMediaStore.open_ready_audio |
| shared_store.py | unmounted | not-run | shared_dir unconfigured or unmounted; degraded to live_only | SharedMediaStore.probe_health |
| shared_store.py | io_error | failed | Invalid video_id, corrupt meta.json, or atomic write OSError | SharedMediaStore.commit_track |
| shared_store.py | partial_entry | indeterminate | Partial directory without valid meta.json marker | SharedMediaStore.has_ready |
| file_range.py | streamed | ok | 200 OK or 206 Partial Content chunked stream returned | serve_file_range |
| file_range.py | head_only | empty | HEAD request served with headers only (0 body bytes) | serve_file_range |
| file_range.py | missing_file | not-run | File path not found before streaming | serve_file_range |
| file_range.py | range_416 | failed | 416 Range Not Satisfiable or I/O read error | serve_file_range |
| file_range.py | client_abort | indeterminate | Client closed socket mid-stream | serve_file_range |
| media_ingest.py | committed | ok | Faststart audio.m4a and meta.json committed atomically | MediaIngestWorker.enqueue |
| media_ingest.py | deduplicated | empty | Track already cached or deduplicated in-flight | MediaIngestWorker.enqueue |
| media_ingest.py | skipped | not-run | shared_dir unmounted/disabled or queue saturated | MediaIngestWorker.enqueue |
| media_ingest.py | ffmpeg_failed | failed | Download or ffmpeg remux failed after cleanup | MediaIngestWorker._run_job |
| media_ingest.py | no_cover | indeterminate | Audio committed without optional cover.jpg | MediaIngestWorker._run_job |
| media_gc.py | swept | ok | Unpinned cache swept within max_unpinned_bytes quota | sweep_unpinned_cache |
| media_gc.py | under_quota | empty | Unpinned usage already below quota; zero deletions | sweep_unpinned_cache |
| media_gc.py | skipped | not-run | shared_dir unmounted or max_unpinned_gb == 0 | sweep_unpinned_cache |
| media_gc.py | scan_error | failed | Unrecoverable OSError reading root v1 directory | sweep_unpinned_cache |
| media_gc.py | pinned_over_cap | indeterminate | Quota exceeded solely by pinned playlist/alarm tracks | sweep_unpinned_cache |
