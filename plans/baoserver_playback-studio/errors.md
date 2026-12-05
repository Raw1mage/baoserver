# Errors: baoserver_playback-studio

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `nlu._extract_transport_intent` | `"next_or_previous"` | ok | Matched `next_command`/`previous_command`/`key_next`/`key_previous`/`auto_next` | `baoserver/edge/nlu.py:_extract_transport_intent` |
| `nlu._extract_transport_intent` | `None` | not-run | Intent is not a media transport event | `baoserver/edge/nlu.py:_extract_transport_intent` |
| `nlu._extract_transport_intent` | `TurnReply(speak_text="已經是最後一首了")` | empty | Queue active but reached boundary in `sequential` mode | `baoserver/edge/nlu.py:_queue_nav_reply` |
| `nlu._extract_transport_intent` | `PortalForbiddenError` | failed | Device owner lacks `ytlite_entitled` | `baoserver/edge/nlu.py:_queue_nav_reply` |
| `nlu._extract_transport_intent` | `n/a (deterministic JSON parse)` | indeterminate | Intent JSON is deterministically classified | `n/a (deterministic JSON parse)` |
| `playlist_ingest.resolve` | `list[MediaTrack]` | ok | Resolved playlist/Mix/M3U tracks with `duration_sec` | `baoserver/providers/media/playlist_ingest.py:PlaylistIngestor` |
| `playlist_ingest.resolve` | `[]` | empty | All resolved tracks filtered out by `user_media_blocks` or empty list | `baoserver/providers/media/playlist_ingest.py:PlaylistIngestor` |
| `playlist_ingest.resolve` | `YtliteError` | failed | Unavailable video (`500`), live/no-140 (`422`), or invalid URL (`400`) | `baoserver/providers/media/playlist_ingest.py:PlaylistIngestor` |
| `playlist_ingest.resolve` | `not-run` | not-run | Skipped when user submits manual single `video_id` already cached | `baoserver/providers/media/playlist_ingest.py:PlaylistIngestor` |
| `playlist_ingest.resolve` | `n/a (bounded yt-dlp/Atom call)` | indeterminate | Timeout or parse always resolves to tracks or `YtliteError` | `n/a (bounded yt-dlp/Atom call)` |
| `playlists.PlaylistStore` | `PlaylistRecord` | ok | SQLite `v10` CRUD / reorder / playback state committed | `baoserver/portal/playlists.py:PlaylistStore` |
| `playlists.PlaylistStore` | `PortalNotFoundError` / `PortalConflictError` | failed | Missing `playlist_id`, duplicate name, or cross-tenant access (`403`) | `baoserver/portal/playlists.py:PlaylistStore` |
| `playlists.PlaylistStore` | `[]` | empty | User has zero playlists or playlist has zero items | `baoserver/portal/playlists.py:PlaylistStore` |
| `playlists.PlaylistStore` | `not-run` | not-run | Skipped when `device_playback_state` has no bound playlist | `baoserver/portal/playlists.py:PlaylistStore` |
| `playlists.PlaylistStore` | `n/a (transactional SQLite WAL)` | indeterminate | WAL transaction commits or rolls back atomically | `n/a (transactional SQLite WAL)` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PLAYLIST_NOT_FOUND` | `playlist_id` missing or owned by another `user_id` | HTTP `404` / `403` | Refresh playlist list or verify ownership |
| `PLAYLIST_NAME_CONFLICT` | Duplicate playlist `name` for same `user_id` | HTTP `409` | Choose a distinct playlist name |
| `PLAYLIST_IMPORT_INVALID_URL` | Unsupported URL or empty M3U/batch input | HTTP `400` | Provide valid `youtube.com/playlist?list=...`, video URL, or M3U |
| `PLAYLIST_LIVE_OR_NO_140` | Stream is live or lacks `itag 140` audio | HTTP `422` | Skip unavailable/live item; import remaining tracks |
| `PLAYLIST_ALL_BLOCKED` | Every candidate track matched `user_media_blocks` | HTTP `200` with `imported: 0` / spoken refusal | Review `user_media_blocks` in `/portal/media` |
| `PLAYBACK_DEVICE_OFFLINE` | Web-to-Speaker `action=13` invoked while speaker `:1883` MQTT offline | HTTP `409` | Verify speaker power/Wi-Fi and MQTT online badge |
