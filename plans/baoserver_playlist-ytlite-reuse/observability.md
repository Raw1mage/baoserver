# Observability: Unified Playlist Curation Reusing `ytlite_core`

## Events

| Event Name | Source Module | Fields | Trigger |
| --- | --- | --- | --- |
| `ytlite.catalog.search` | `ytlite_bridge.py` | `user_id`, `query_len`, `tracks_count`, `playlists_count`, `cache_hit` | `search_catalog()` or `search_playlists()` executed |
| `ytlite.playlist.expand` | `ytlite_routes.py` | `user_id`, `playlist_id`, `page`, `tracks_count` | Public playlist expanded inline via `/api/portal/ytlite/playlist/{pid}` |
| `portal.playlist.import_native` | `playlist_routes.py` | `user_id`, `playlist_id`, `used_native_title`, `added_count` | Playlist created/imported with native YouTube title |

## Metrics

| Metric Name | Type | Labels | Description |
| --- | --- | --- | --- |
| `baoserver_ytlite_catalog_searches_total` | counter | `include_playlists`, `cache_hit` | Discovery search requests split by catalog vs video-only |
| `baoserver_playlist_native_title_imports_total` | counter | `source_kind` (`playlist` \| `mix` \| `single`) | Imports using native YouTube playlist title |
