# Observability: baoserver_playback-studio

## Events

| Event Kind | Layer | Fields | Purpose |
| ---------- | ----- | ------ | ------- |
| `edge.transport.nav` | A1 | `devid`, `intent`, `play_mode`, `from_idx`, `to_idx`, `hydrated_from_db` | Verify Prev/Next (`next_command`, `key_next`, `auto_next`) & SQLite hydration |
| `edge.transport.report_status` | A1 | `devid`, `domain`, `intent`, `play_state` | Track speaker `reportStatus` / `updateStatus` telemetry |
| `media.ingest.playlist` | A3 | `user_id`, `source_kind`, `imported_count`, `skipped_blocked`, `duration_ms` | Audit `list=PL...` / `RD...` / M3U imports |
| `media.proxy.prewarm` | A3 | `devid`, `next_video_id`, `cache_hit`, `duration_ms` | Monitor next-track URL pre-warming efficiency |
| `portal.playlist.mutated` | A2 | `user_id`, `playlist_id`, `op` | Track CRUD, reorder, and batch item operations |
| `portal.playback.sse_emitted` | A4 | `devid`, `play_state`, `play_mode`, `current_index` | Verify fast-sync UI updates |
| `agent.playlist.voice_launch` | A5 | `devid`, `user_id`, `playlist_id`, `play_mode` | Confirm voice playlist & play-mode matching |

## Metrics

- `baoserver_transport_nav_total{intent,play_mode,outcome}`: Counter of speaker transport commands (`next_command`, `previous_command`, `key_next`, `key_previous`, `auto_next`).
- `baoserver_playlist_import_items_total{source_kind,status}`: Counter of imported/skipped/blocked tracks.
- `baoserver_playback_prewarm_hits_total{hit}`: Counter of pre-warmed vs cold next-track resolutions.
- `baoserver_playback_sse_clients`: Gauge of active `/api/portal/devices/{devid}/playback/events` streams.
