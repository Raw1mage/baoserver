# Observability: baoserver_standalone-media

## Events

- `portal.proxy.untrusted_spoof_ignored` (`client_ip`, `spoofed_proto`, `peer_ip`): Emitted when a non-trusted peer sends `X-Forwarded-Proto` or `X-Forwarded-For` headers (logged once per rate-limited bucket, zero PII/cookies).
- `portal.users.entitlement_updated` (`actor_user_id`, `target_user_id`, `ytlite_entitled`, `host_quota_entitled`, `disabled`): Emitted on owner mutation in `/portal/users`; confirms strict D-13 separation and session revocation count.
- `portal.media_prefs.updated` (`user_id`, `kind`, `action`, `row_id`): Emitted on add/pin/delete in `user_media_channels`, `user_media_topics`, or `user_media_blocks`.
- `ytlite.standalone.extract` (`video_id`, `cold_resolve`, `coalesced_waiters`, `latency_ms`, `cache_ttl_s`, `ok`, `error_code`): Emitted when `RangeAudioProxy` resolves an `itag 140` stream URL via `yt-dlp` + `deno` (never logs raw signed CDN query params).
- `ytlite.standalone.range_retry` (`video_id`, `http_status`, `retry_ok`): Emitted when CDN returns `403` or `410` and `range_proxy.py` invalidates cache + performs single re-resolve.
- `ytlite.rss.fetch` (`channel_id`, `cache_hit`, `latency_ms`, `entry_count`, `ok`, `error_code`): Emitted on YouTube Atom RSS channel lookups (expected ~50ms on uncached hit, <1ms on 5m cache hit).
- `ytlite.voice.personalized` (`device_id`, `owner_user_id`, `route_kind`, `blocked_filtered_count`, `queued_count`): Emitted by `ytlite_tool.py` showing `rss_fast_path` / `topic_expand` / `raw_search` and pre-queue block filter count.
- `portal.ytlite.config_updated` (`actor_user_id`, `engine_mode`, `member_access`, `overridden_fields`): Emitted on live hot-reload in `/portal/ytlite` (scrubbing any secrets before logging).
- `portal.ytlite.probe` (`actor_user_id`, `engine_mode`, `query`, `ok`, `yt_dlp_version`, `deno_ok`, `rss_latency_ms`, `resolve_latency_ms`, `error_code`): Emitted by rate-limited owner probe action.

## Metrics

- `ytlite_engine_mode` (gauge/label): Active runtime mode (`standalone`, `hybrid`, `external_ytlite`).
- `ytlite_cache_hits_total` / `ytlite_cache_misses_total` / `ytlite_coalesced_waiters_total` (counters): Tracks resolved `itag 140` cache efficiency and `RockFFPlayer` concurrent probe coalescing.
- `ytlite_rss_cache_hits_total` / `ytlite_rss_fetches_total` (counters) + `ytlite_rss_latency_ms` (histogram/last): Tracks YouTube Atom RSS speed (~50ms target).
- `ytlite_extract_latency_ms` (last/avg) + `ytlite_stream_retries_total` / `ytlite_short_read_aborts_total` (counters): Monitors `yt-dlp` + `deno` extraction overhead and googlevideo CDN stream stability on CT 510 (3 GiB RAM budget).
- `ytlite_blocks_filtered_total` (counter): Tracks tracks excluded by per-user `user_media_blocks` before queueing.
- `ytlite_denials_member` / `ytlite_denials_disabled` (counters): Tracks fail-closed `unified_membership` and disabled-feature voice turn denials.
