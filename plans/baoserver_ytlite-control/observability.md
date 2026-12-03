# Observability: baoserver/ytlite-control

## Events

All JSONL log events (`baoserver/portal/ytlite_admin.py` + `runtime.py` + `nlu.py`) pass every string field through `_scrub_secret` / `redact_secret` and omit plaintext Bearer tokens:

- `portal.ytlite.config_updated`: Emitted on `PUT`/`PATCH` settings save with `{actor_user_id, changed_keys, token_mode, enabled, member_access}`.
- `portal.ytlite.config_reset`: Emitted on revert to TOML defaults with `{actor_user_id, reverted_to_toml: true}`.
- `portal.ytlite.token_rotated`: Emitted when `portal_encrypted` override token is saved or reverted to `file`, carrying ONLY `{actor_user_id, token_mode, token_masked}`.
- `portal.ytlite.probe`: Emitted on `POST /api/portal/admin/ytlite/test` with `{actor_user_id, query, ok, http_status, latency_ms, result_count, stream_checked, error_code}`.
- `portal.ytlite.queue_cleared`: Emitted on per-device or global queue clear with `{actor_user_id, devid_or_all, cleared_queues, cleared_tokens}`.
- `ytlite.voice.denied`: Emitted fail-closed when `play_audio_program`, nav, or `auto_next` is blocked by runtime `enabled=false` or `member_access='owner_only'` (`{devid, owner_role, reason}`).
- `ytlite.proxy.stream`: Existing/extended structured proxy log recording `{method, video_id, status, range, bytes_or_len, latency_ms, error_code}` (zero token bytes).

## Metrics

Thread-safe in-memory counters + last-status snapshots exposed on `GET /api/portal/admin/ytlite/status` (`YtliteRuntimeTelemetryAndQueues`):

- `ytlite_searches_total{status="ok|error"}`: Cumulative upstream `/api/audio/search` attempts and failures.
- `ytlite_streams_total{status="ok|error|killed_503"}`: Cumulative `/ainirobot/yt/<token>.m4a` `GET`/`HEAD` requests including runtime kill-switch `503` blocks.
- `ytlite_policy_denials_total{reason="disabled|member_owner_only"}`: Voice turn & queue nav refusals triggered without upstream traffic.
- `ytlite_active_queues` & `ytlite_active_tokens`: Live `MediaQueueManager` occupancy gauges updated synchronously under `RLock`.
- `ytlite_last_search_latency_ms` & `ytlite_last_stream_status`: Last observed timestamps (`UTC ISO-8601`), latency, and redacted error code for Portal Health Banner display.
