# Error Catalogue & Outcome Codomain

## Error Catalogue

| Code | HTTP | Module | Condition | Recovery |
| --- | --- | --- | --- | --- |
| `PORTAL_INVALID_INPUT` | `400` | `ytlite_routes.py` | Empty/overlong `query`, invalid `page`/`max_tracks`, or unsupported URL | Return 400 with descriptive message; keep current UI state intact |
| `PORTAL_RATE_LIMITED` | `429` | `ytlite_routes.py` | Discovery rate limit exceeded for `user_id` | Return 429; UI shows non-blocking retry banner |
| `YT_MEDIA_NOT_FOUND` | `404` | `ytlite_bridge.py` | Private, deleted, or nonexistent YouTube playlist/video | Return 404 without creating empty playlist |
| `YT_UPSTREAM_TIMEOUT` | `504` | `ytlite_bridge.py` | `ytlite_core` Invidious + yt-dlp fallback timed out | Return 504 with in-UI retry action |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| ytlite_bridge.py | catalog_hit | ok | Search or playlist resolution returned tracks/playlists | YtliteCoreBridge.search_catalog |
| ytlite_bridge.py | no_results | empty | Valid query returned zero tracks and zero public playlists | YtliteCoreBridge.search_catalog |
| ytlite_bridge.py | cache_bypass | not-run | Validation rejected empty query before upstream call | YtliteCoreBridge.search_catalog |
| ytlite_bridge.py | upstream_error | failed | ytlite_core raised YtliteCoreError or timed out | YtliteCoreBridge.search_catalog |
| ytlite_bridge.py | partial_playlists | indeterminate | Tracks returned while playlist search sub-query degraded | YtliteCoreBridge.search_catalog |
| ytlite_routes.py | json_200 | ok | Search/resolve/playlist JSON returned to portal UI | _handle_discovery_api |
| ytlite_routes.py | empty_list | empty | 200 OK with empty tracks and playlists arrays | _handle_discovery_api |
| ytlite_routes.py | route_unmatched | not-run | Path did not match /api/portal/ytlite/* | handle_ytlite_api |
| ytlite_routes.py | http_4xx_5xx | failed | Validation, rate limit, or translated YtliteError | _handle_discovery_api |
| ytlite_routes.py | partial_annotation | indeterminate | Results returned without target playlist membership flags | _handle_discovery_api |
| playlist_routes.py | imported | ok | Playlist created/updated with source title and tracks | _handle_playlist_routes |
| playlist_routes.py | zero_added | empty | All resolved tracks already existed in target playlist | _handle_playlist_routes |
| playlist_routes.py | route_unmatched | not-run | Request outside /api/portal/playlists or /media/import | handle_playlist_api |
| playlist_routes.py | validation_or_ingest_err | failed | Invalid input or upstream ingest failure | _handle_playlist_routes |
| playlist_routes.py | truncated_import | indeterminate | Imported up to max_items cap with remaining tracks skipped | _handle_playlist_routes |
