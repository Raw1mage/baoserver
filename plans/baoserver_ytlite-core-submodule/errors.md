# Error Codomain: baoserver_ytlite-core-submodule

## Error Catalogue

| Code | HTTP Status | Layer | Cause | Recovery / Handling |
| --- | ---: | --- | --- | --- |
| `YTLITE_CORE_UNAVAILABLE` | `503` | `A2` (`ytlite_bridge.py`) | `vendor/ytlite` (`ytlite_core`) missing or `Invidious` + `yt-dlp` fallback both failed | Return typed `YtliteError`; surface actionable banner without silent fallback |
| `YTLITE_URL_UNSUPPORTED` | `400` | `A2` / `A3` | Pasted URL is not a valid YouTube video, playlist, or channel URL | Return `400` with supported URL format hint |
| `YTLITE_PERMISSION_DENIED` | `403` | `A3` (`ytlite_routes.py`) | Non-owner user lacks `ytlite_entitled` permission | Return `403`; direct user to family owner |
| `PORTAL_OWNER_REQUIRED` | `403` | `A3` (`ytlite_routes.py`) | Non-owner attempts `/api/portal/admin/ytlite/*` | Enforce `require_owner(ctx)` strictly |
| `YTLITE_PLAYLIST_NOT_FOUND` | `404` | `A3` (`playlist_routes.py`) | Target playlist (`playlist_id`) missing or owned by another user | Return `404` (multi-tenant isolation) |
| `YTLITE_UPSTREAM_TIMEOUT` | `504` | `A2` | Invidious and `yt-dlp` exceeded `timeout_s` | Return `504` with retry hint |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| `ytlite_bridge` | `list[MediaTrack] / UpstreamAudioStream` | ok | Valid tracks returned or `itag 140` stream resolved | `ytlite_bridge.py` |
| `ytlite_bridge` | `[]` | empty | Valid search/channel/playlist query succeeded with `0` matching tracks | `ytlite_bridge.py` |
| `ytlite_bridge` | `YtliteError` | failed | `YTLITE_CORE_UNAVAILABLE`, `YTLITE_URL_UNSUPPORTED`, or `YTLITE_UPSTREAM_TIMEOUT` | `ytlite_bridge.py` |
| `ytlite_bridge` | `disabled_skip` | not-run | Bridge call skipped when `ytlite` is disabled in config | `ytlite_bridge.py` |
| `ytlite_bridge` | `skipped_count > 0` | indeterminate | Partial playlist expansion where private/unavailable items are skipped | `ytlite_bridge.py` |
| `ytlite_routes` | `200 OK` | ok | Search/resolve/channel/playlist response or admin mutation succeeded | `ytlite_routes.py` |
| `ytlite_routes` | `200 {tracks: []}` | empty | Valid search/resolve returned `0` tracks | `ytlite_routes.py` |
| `ytlite_routes` | `400/404/503/504` | failed | Validation error, missing playlist, or upstream failure | `ytlite_routes.py` |
| `ytlite_routes` | `403 YTLITE_PERMISSION_DENIED` | not-run | User lacks `ytlite_entitled` or `owner` role before upstream I/O | `ytlite_routes.py` |
| `ytlite_routes` | `n/a (delegated to ytlite_bridge)` | indeterminate | Partial playlist skip count forwarded verbatim from `ytlite_bridge` | `ytlite_routes.py` |

