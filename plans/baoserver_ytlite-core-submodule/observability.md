# Observability: baoserver_ytlite-core-submodule

## Events

- `ytlite_bridge.search`: `{user_id, page, backend: "invidious"|"ytdlp_fallback", cache_hit, track_count, latency_ms}`
- `ytlite_bridge.resolve`: `{user_id, kind: "video"|"playlist"|"channel", backend, track_count, latency_ms}`
- `playlist_routes.add_items`: `{user_id, playlist_id, added_count, skipped_duplicates}`

## Metrics

- `ytlite_bridge_requests_total{op, backend, outcome}`
- `ytlite_bridge_latency_ms{op, backend}`
- `ytlite_curation_adds_total{mode: "single"|"batch"}`

## Health & Deploy Checks

- CT 510 pre-flight check: `python3 -c "import ytlite_core"` + `which deno ffmpeg yt-dlp` + `yt-dlp --version`.
