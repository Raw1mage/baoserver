# Spec: baoserver_standalone-media

## Purpose

This specification defines the Standalone All-in-One `baoserver` media architecture (`https://baoserver.example.com/`) cleanly replacing cross-site OAuth2 SSO and CT 105 `ytlite` dependencies. It guarantees trusted-proxy isolation behind CT 509, independent owner user governance (`v6` schema with strict D-13 quota/media separation), per-user YouTube customization (Atom RSS favorite channels, topic presets, blocklists), a pure-Python `yt-dlp` + `deno` + RFC 9110 8 MiB Range proxy streaming core, and live hot-reload diagnostics.

## Requirements

### Requirement: Trusted Proxy Verification, Dual-Mode Cookies & Web Server Split (A1)

The system SHALL honor `X-Forwarded-Proto`, rightmost-untrusted `X-Forwarded-For`, and `X-Real-IP` headers **only** when the peer socket `remote_ip` matches `portal.trusted_proxy_ips`, SHALL issue `__Host-bao_sid` / `__Host-bao_pre_csrf` cookies with `Secure` over verified HTTPS and `bao_sid` / `bao_pre_csrf` over LAN HTTP when `allow_insecure_http_dev = true`, SHALL separate `ThreadingHTTPServer`/TLS/CSP server wiring into `baoserver/portal/http_server.py` keeping `baoserver/portal/web_app.py` below 900 LOC, and SHALL NOT require `ytlite.token_file` when `engine_mode == "standalone"`.

#### Scenario: Spoofed forwarded headers from an untrusted LAN host are rejected
- **WHEN** a peer at `192.168.50.55` sends `X-Forwarded-Proto: https` and `X-Forwarded-For: 203.0.113.9` while `trusted_proxy_ips = ["192.168.50.89"]`
- **THEN** `proxy.resolve_client_context()` ignores the spoofed headers, sets `client_ip = "192.168.50.55"`, and treats the request scheme according to the direct socket (`is_tls_conn`).

#### Scenario: Trusted CT 509 reverse proxy forwards public HTTPS traffic cleanly
- **WHEN** `192.168.50.89` forwards `X-Forwarded-Proto: https` and `X-Forwarded-For: 198.51.100.42, 192.168.50.89`
- **THEN** `resolve_client_context()` returns `client_ip = "198.51.100.42"` and `is_https = True`, emitting `__Host-bao_sid` with `Secure; HttpOnly; SameSite=Lax; Path=/`.

### Requirement: Schema v6 Migration, Owner User Governance & D-13 Isolation (A2)

The database migration `v5 -> v6` SHALL idempotently add `users.ytlite_entitled INTEGER NOT NULL DEFAULT 1` and create `user_media_channels`, `user_media_topics`, and `user_media_blocks` tables. Owner-only `/portal/users` and `/api/portal/admin/users/*` endpoints SHALL return `403 PORTAL_OWNER_REQUIRED` for `member` users, SHALL enforce last-owner protection, SHALL atomically revoke active sessions when disabling a user, and SHALL keep `ytlite_entitled` and `host_quota_entitled` strictly orthogonal (D-13).

#### Scenario: Member attempts to access `/portal/users` or modify another user's entitlements
- **WHEN** a `member` session sends `GET /portal/users` or `PATCH /api/portal/admin/users/{target_id}`
- **THEN** the server rejects the request with `403 PORTAL_OWNER_REQUIRED` before reading or mutating any user rows.

#### Scenario: Owner toggles `ytlite_entitled` without mutating host LLM/TTS quota
- **WHEN** an `owner` sets `{"ytlite_entitled": false}` for a member whose `host_quota_entitled` is `true`
- **THEN** only `ytlite_entitled` updates to `0` while `host_quota_entitled` stays `1`, and disabling the user atomically deletes all active `sessions` for that `user_id`.

### Requirement: Per-User Media Preferences Customization (`/portal/media`) (A2)

Authenticated `owner` and `member` users SHALL manage their own favorite YouTube channels, keyword topics, and blocked channels/keywords strictly scoped to `ctx.user_id`, validated server-side with bounded quotas and zero `innerHTML` DOM rendering.

#### Scenario: Cross-user channel deletion is denied
- **WHEN** User A sends `DELETE /api/portal/media/channels/{channel_row_owned_by_user_b}` with a valid CSRF token
- **THEN** `MediaPrefsStore` filters by `(id, user_id = ctx.user_id)`, affects zero rows, and returns `404 PORTAL_NOT_FOUND` leaving User B's preferences untouched.

#### Scenario: Channel handle resolves to canonical `UC...` ID and previews Atom RSS
- **WHEN** a user submits `@taiwanbar` or a `youtube.com/@...` URL to `/api/portal/media/channels/resolve` and previews it
- **THEN** `rss_channels.py` resolves and validates `UC[A-Za-z0-9_-]{22}`, saves the favorite channel, and returns up to 15 recent videos parsed safely from YouTube Atom XML without executing DTD/ENTITY declarations.

### Requirement: Standalone Pure-Python Audio Core & RFC 9110 Range Proxy (A3)

The system SHALL provide a self-contained pure-Python media backend (`StandaloneMediaClient` using `yt-dlp` + static `/usr/local/bin/deno`, `RssChannelClient`, and `RangeAudioProxy`) compatible with `MediaTrack`, `UpstreamAudioStream`, `YtliteError`, `MediaQueueManager`, and `/ainirobot/yt/{token}.m4a`. It SHALL coalesce concurrent resolutions per `videoId`, buffer upstream segments in `8 MiB` ranges with `64 KiB` streaming chunks, open the first segment before committing HTTP headers, retry once on upstream `403`/`410` with cache invalidation, and support live `engine_mode` routing (`standalone` | `hybrid` | `external_ytlite`).

#### Scenario: Concurrent `RockFFPlayer` Range probes coalesce into a single `yt-dlp` resolve
- **WHEN** the speaker issues two parallel `GET /ainirobot/yt/{token}.m4a` requests with `Range: bytes=0-` for an uncached `videoId`
- **THEN** the per-`videoId` coalescing lock runs `yt-dlp` + `deno` extraction once, populates the TTL cache (`min(cache_ttl_s, expire - 300s)`), and both requests stream exact `206 Partial Content` `audio/mp4` bytes.

#### Scenario: Upstream CDN returns `403` on cached URL mid-session
- **WHEN** `range_proxy.py` encounters HTTP `403` or `410` when opening a segment from a cached googlevideo URL
- **THEN** it invalidates the cached URL for that `videoId`, re-resolves once via `yt-dlp`, verifies matching total content length, and streams transparently, OR emits `502`/`504` before headers if opening the first segment still fails.

### Requirement: Personalized Voice Turn Resolution & Unified Entitlement Policy (A4)

Voice turns (`llm_direct.py` + `ytlite_tool.py` + `nlu.py`) SHALL enforce `unified_membership` policy (`enabled && owner.disabled_at IS NULL && owner.ytlite_entitled == 1` fail-closed), SHALL fast-path matching favorite channels via ~50ms Atom RSS, SHALL expand favorite topics, and SHALL strip all tracks matching the owner's `user_media_blocks` before queueing.

#### Scenario: Favorite channel alias triggers fast Atom RSS and excludes blocked keywords
- **WHEN** an entitled user asks to play their pinned channel `"台灣吧"` and has `"業配"` in `user_media_blocks`
- **THEN** `execute_play_audio_program()` fetches the channel's Atom RSS feed directly (~50ms), removes any video whose title/author contains `"業配"`, queues the remaining tracks on `MediaQueueManager`, and returns `audio_url` pointing to `/ainirobot/yt/{token}.m4a`.

### Requirement: Hot-Reload `engine_mode` & Live Diagnostics Telemetry (A5)

`/portal/ytlite` SHALL allow `owner` accounts to hot-reload `engine_mode` (`standalone` | `hybrid` | `external_ytlite`), optional `invidious_api_url` SSRF-validated fallback, and cache/RSS TTL bounds without restarting `baoserver.service`, and probe `yt-dlp`, `deno`, Atom RSS latency, and `itag 140` streaming health under rate limits.

#### Scenario: Owner runs standalone probe and toggles `hybrid` fallback live
- **WHEN** an `owner` calls `POST /api/portal/admin/ytlite/probe` and `PATCH /api/portal/admin/ytlite/config` with `{"engine_mode": "hybrid"}`
- **THEN** `YtliteRuntimeCoordinator` switches live routing cleanly, audits the change (`ytlite_audit_log`), and returns `yt-dlp` version, `deno` binary readiness, Atom RSS latency ms, cold/warm extract timings, and active queue stats with zero secrets exposed.

## Acceptance Checks

- [ ] `ProxyTrustedHeaders`: Unit tests verify `192.168.50.89` forwards HTTPS client IP cleanly while untrusted LAN IPs cannot spoof `X-Forwarded-Proto` or `X-Forwarded-For` (`baoserver/portal/proxy.py`).
- [ ] `DualModeCookies`: `__Host-bao_sid` + `Secure` is emitted on HTTPS and `bao_sid` works on LAN HTTP dev (`baoserver/portal/sessions.py`).
- [ ] `WebAppSplit`: `baoserver/portal/http_server.py` owns `serve_portal` / `PortalHandler` and `wc -l baoserver/portal/web_app.py` is `< 900`.
- [ ] `SchemaV6Idempotent`: Fresh DB & existing `v5` DB both upgrade cleanly to `schema_migrations == [1, 2, 3, 4, 5, 6]`, retaining all users, devices, credentials, and turn history (`baoserver/portal/db.py`).
- [ ] `OwnerGovernanceD13`: `/portal/users` and `/api/portal/admin/users/*` return `403` for `member`, enforce last-owner guard, revoke sessions on disable, and isolate `ytlite_entitled` from `host_quota_entitled` (`baoserver/portal/users_routes.py`, `auth.py`).
- [ ] `PerUserMediaPrefs`: `/portal/media` and `/api/portal/media/*` isolate rows by `ctx.user_id`, validate `UC...` / `@handle` / URL / regex-free blocks, and use zero `innerHTML` (`baoserver/portal/media_prefs.py`, `media_prefs_routes.py`, `media_prefs.js`).
- [ ] `StandaloneRangeProxy`: RFC 9110 `200`/`206`/`416`, 8 MiB segment + 64 KiB read loop, pre-header open, short-read abort, per-`videoId` coalescing lock (2 parallel `bytes=0-` probes trigger 1 extract), and `403`/`410` single retry pass offline unit tests (`baoserver/providers/media/range_proxy.py`).
- [ ] `AtomRssSecurity`: `rss_channels.py` parses mock YouTube Atom XML, caches for 5m, and rejects malicious `<!DOCTYPE`/`<!ENTITY` XML payloads (`baoserver/providers/media/rss_channels.py`).
- [ ] `PersonalizedVoiceTurns`: Disabled or un-entitled owners receive refusal without invoking `yt-dlp`; favorite channels trigger RSS fast-path; blocked channels/keywords are stripped pre-queue (`baoserver/agent/ytlite_tool.py`, `nlu.py`).
- [ ] `HotReloadAndTelemetry`: `/portal/ytlite` switches `engine_mode` live (`standalone` | `hybrid` | `external_ytlite`), enforces SSRF blocking on `invidious_api_url` / `base_url`, reports `yt-dlp`/`deno`/RSS health without requiring `token_file` in `standalone` mode, and `leak_guard.py` reports 0 hits.
