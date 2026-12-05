# Observability: Shared NFS Media Library (`baoserver_shared-nfs-media-library`)

## Events

| Event Name | Source Module | Fields | Trigger |
| --- | --- | --- | --- |
| `media.shared_store.probe` | `shared_store.py` | `mounted`, `shared_dir`, `reason` | Startup mount check or transient `OSError` degrade/recovery |
| `media.stream.tier1_hit` | `range_proxy.py` | `video_id`, `status`, `range`, `bytes_total` | Tier-1 local `audio.m4a` hit served via `file_range` |
| `media.stream.tier2_fallback` | `range_proxy.py` | `video_id`, `reason` (`miss` \| `unmounted` \| `io_error`), `status` | Tier-2 live `ytlite_core` fallback used |
| `media.ingest.queued` | `media_ingest.py` | `video_id`, `trigger` (`playlist` \| `alarm` \| `pin` \| `play`) | Deduplicated background ingest job submitted |
| `media.ingest.completed` | `media_ingest.py` | `video_id`, `codec`, `audio_bytes`, `has_cover`, `duration_ms` | Atomic commit (`meta.json` last) succeeded |
| `media.ingest.failed` | `media_ingest.py` | `video_id`, `error_code`, `detail` | `yt-dlp` or `ffmpeg` failed; temp files cleaned |
| `media.gc.swept` | `media_gc.py` | `pinned_count`, `evicted_count`, `reclaimed_bytes`, `unpinned_bytes_after` | CT 510 sole GC sweep finished |

## Metrics

| Metric Name | Type | Labels | Description |
| --- | --- | --- | --- |
| `baoserver_media_stream_requests_total` | counter | `tier` (`tier1_nfs` \| `tier2_live` \| `chime`), `status` | HTTP audio stream requests by serving tier and status |
| `baoserver_media_ingest_jobs_total` | counter | `outcome` (`ok` \| `dedup_skip` \| `failed`) | Background ingest job outcomes |
| `baoserver_media_shared_unpinned_bytes` | gauge | `mounted` | Current unpinned bytes in `shared_media_dir` |
| `baoserver_media_shared_pinned_count` | gauge | — | Distinct `video_id` count protected by `media_playlist_items` + `box_alarms` |
