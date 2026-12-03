# Proposal: baoserver_standalone-media

## Why

- `pkcs12` pivoted away from cross-site OAuth2 SSO (`baoserver_unified-membership`, archived) to a clean **Standalone All-in-One `baoserver`** published at `https://baoserver.example.com/`.
- Eliminating CT 105 (`ytlite` web UI, Docker, Postgres, and Google OAuth `gauth`) removes multi-container operational fragility, cross-origin auth complexity, and Google OAuth credential coupling while keeping anonymous YouTube playback and public multi-tenant user access intact.
- Exposing `baoserver` behind CT 509 (`edge-nginx`, `192.168.50.89`) requires fail-closed trusted-proxy enforcement (preventing `X-Forwarded-Proto`/`X-Forwarded-For` spoofing from LAN clients), owner-controlled user governance (`/portal/users`), per-user YouTube customization (`/portal/media`: favorite channels via YouTube Atom RSS, keyword topics, and blocklists for both `owner` and `member` accounts), and a pure-Python audio extraction + Range proxy core (`yt-dlp` + static `deno` + `range_proxy.py`).

## Original Requirement Wording (Baseline)

- "Pivot away from cross-site OAuth2 SSO (`baoserver_unified-membership`) to Standalone All-in-One `baoserver` (`https://baoserver.example.com/`): NO `ytlite` web frontend, NO `gauth` / Google OAuth, NO OAuth2 IdP / JWKS / cross-site SSO; embed ONLY audio search, channel-feed & `itag 140` M4A streaming core directly inside `baoserver` (zero runtime dependency on CT 105 `ytlite`, Docker, or Postgres); add per-user Favorite YouTube Channels, Keyword/Topic presets, and Blocked channels/keywords customization inside `baoserver` Web Portal (for BOTH `owner` and `member` accounts); retain public release hardening (`https://baoserver.example.com/` dual-mode + CT 509 `192.168.50.89` trusted proxy) & owner `/portal/users` governance (`ytlite_entitled = 1` default, D-13 BYOK isolation)."

## Requirement Revision History

- 2026-12-03: Archived `plans/baoserver_unified-membership/` per `pkcs12` architecture pivot to Standalone All-in-One `baoserver` (`baoserver/standalone-media`).
- 2026-12-03: Grounded requirements against verified CT 105 audio proxy invariants (`ytlite` `ff66f10`), CT 509 `edge-nginx` topology (`wuyangadmin`), and current `baoserver` codebase (`config.py`, `db.py` v5, `auth.py`, `sessions.py`, `web_app.py`, `runtime.py`, `ytlite_*`, `providers/media/ytlite.py`, `agent/ytlite_tool.py`, `main.py`).

## Effective Requirement Description

1. **A1 Public Ingress, Trusted Proxy & Web App Split**:
   - Trust `X-Forwarded-Proto`, rightmost-untrusted `X-Forwarded-For`, and `X-Real-IP` **only** when the peer socket `remote_ip` belongs to `portal.trusted_proxy_ips` (default `["192.168.50.89"]`). Ignore/strip spoofed forwarding headers from untrusted peers.
   - Dual-mode Portal origin support: `https://baoserver.example.com` uses `__Host-bao_sid` / `__Host-bao_pre_csrf` (`Secure; HttpOnly; SameSite=Lax; Path=/`) while LAN HTTP `http://192.168.50.12:8443` retains `bao_sid` / `bao_pre_csrf` when `allow_insecure_http_dev = true`.
   - Execute `split: baoserver/portal/web_app.py` by extracting `ThreadingHTTPServer`, TLS wrapper, and CSP/security headers into `baoserver/portal/http_server.py`, reducing `web_app.py` below 900 LOC.
   - Document companion CT 509 `wuyangadmin` nginx vhost contract (`proxy_pass http://192.168.50.12:8443`, Let's Encrypt HTTP-01, `client_max_body_size 2m`, auth `limit_req`, host-only HSTS).
2. **A2 Schema `v5 -> v6`, Owner User Governance & Per-User Media Preferences**:
   - Idempotent SQLite migration `v6`: add `users.ytlite_entitled INTEGER NOT NULL DEFAULT 1` and create `user_media_channels`, `user_media_topics`, and `user_media_blocks` tables (CASCADE delete on `users.user_id`).
   - Owner-only `/portal/users` UI and `/api/portal/admin/users/*` endpoints (CSRF-protected, 403 for `member`): list accounts, toggle `ytlite_entitled` and `host_quota_entitled` independently (strict D-13 isolation), disable/enable users (atomically revoking all sessions + last-owner guard).
   - User-scoped `/portal/media` UI and `/api/portal/media/*` APIs (for entitled `owner` and `member` users, strictly scoped by `ctx.user_id`, zero `innerHTML`): add/pin/delete favorite YouTube channels (by `@handle`, URL, `UC...` ID, or search + one-click Atom RSS latest episodes preview), topic presets (`query_text`, `skip_live`, duration bounds), and blocked channels/keywords.
3. **A3 Standalone Pure-Python Audio Core (`yt-dlp` + `deno` + Atom RSS + Ported Range Proxy)**:
   - Implement `range_proxy.py`: RFC 9110 `parse_range()`, 8 MiB `UPSTREAM_CHUNK` loop with 64 KiB `READ_CHUNK`, pre-header first-segment open (clean `502`/`504` on upstream failure), exact `206 Content-Range` verification, short-read abort, shielded teardown, per-`videoId` coalescing lock (handling parallel `RockFFPlayer` `Range: bytes=0-` requests), TTL URL cache (`min(600s, expire - 300s)`), and single `403`/`410` re-resolve retry.
   - Implement `rss_channels.py`: zero-auth YouTube Atom XML (`https://www.youtube.com/feeds/videos.xml?channel_id={UC...}`, ~50ms) with safe XML parsing, 5-min TTL cache, latest 15 videos, plus `yt-dlp` `@handle`/URL resolution to `UC...`.
   - Implement `standalone.py`: `StandaloneMediaClient` (`yt-dlp` `extract_flat` search & `format="140"` audio URL extraction using `/usr/local/bin/deno`) and `MediaRouterClient` supporting hot-reloadable `engine_mode` (`"standalone" | "hybrid" | "external_ytlite"`), requiring zero CT 105 `token_file` in `standalone` mode.
4. **A4 Personalized Voice Turn Resolution & Unified Entitlement Policy**:
   - Extend `evaluate_device_policy()` (`unified_membership` mode): fail-closed if device owner is disabled or `ytlite_entitled == 0`; preserve strict D-13 separation from `host_quota_entitled`.
   - Inject owner's compact Favorite Channels and Keyword Topics into `llm_direct.py` system context; fast-path matching channel aliases via Atom RSS (~50ms), expand matching topics with per-topic filters, and enforce `user_media_blocks` filtering before queueing tracks on `/ainirobot/yt/{token}.m4a`.
5. **A5 Diagnostics, Provisioning & Live Telemetry**:
   - Extend `/portal/ytlite` admin UI & APIs with `engine_mode` switch, optional `invidious_api_url` fallback, `yt-dlp` version, `deno` binary check, Atom RSS feed probe latency, cold/warm `itag 140` probe timing, and cache/coalesce hit telemetry.

## Scope

### IN
- `baoserver/core/config.py`, `media_queue.py`, `main.py`
- `baoserver/portal/{proxy.py,sessions.py,http_server.py,web_app.py,db.py,auth.py,users_routes.py,media_prefs.py,media_prefs_routes.py,runtime.py,ytlite_admin.py,ytlite_coordinator.py,ytlite_routes.py}`
- `baoserver/portal/static/{app.js,users.js,media_prefs.js,ytlite.js,style.css}`
- `baoserver/providers/media/{range_proxy.py,rss_channels.py,standalone.py,ytlite.py,__init__.py}`
- `baoserver/agent/{ytlite_tool.py,llm_direct.py}`, `baoserver/edge/nlu.py`
- Cross-repo rollout specification for CT 509 (`wuyangadmin`) nginx vhost + CT 510 `yt-dlp`/`deno` provisioning

### OUT
- External `ytlite` web UI, Docker containers, PostgreSQL, YouTube companion service, or Google OAuth (`gauth`) / OAuth2 IdP / JWKS SSO endpoints
- Editing product code, committing git changes, graduating plans, or mutating CT 510 / CT 105 / CT 509 / speaker during this planning phase

## Non-Goals

- Exposing `/ainirobot/*` or `:8121` playback ports to the public internet (LAN speaker playback stays on `http://192.168.50.12` exclusively)
- Sharing or coupling `host_quota_entitled` (LLM/TTS quota) with `ytlite_entitled` (media streaming access)
- Adding video transcoding or local MP4/M4A disk caching on CT 510

## Constraints

- CT 510 compute budget: 4 vCPU, 3 GiB RAM, no Docker, no Postgres (`yt-dlp` cold resolve ~50–150 MB transient RAM with per-`videoId` coalescing)
- Speaker constraint: `RockFFPlayer` sends dual parallel `Range: bytes=0-` HTTP requests and connects only to LAN HTTP `/ainirobot/yt/{token}.m4a`
- Security baseline: strict CSP `'self'`, zero `innerHTML` in portal JS, CSRF validation on all state-changing Portal routes, SSRF URL blocking on external fallback URLs, safe XML parsing (no XXE) on YouTube Atom feeds, zero secrets in logs/DB responses
- Single source of architectural truth: `idef0.json` + `grafcet.json` (`A1..A5`)

## What Changes

- Portal HTTP server extracted from `web_app.py` into `http_server.py`; `proxy.py` added for CT 509 trusted proxy parsing
- SQLite `portal.db` bumped `v5 -> v6` with `users.ytlite_entitled` and 3 per-user media preference tables
- New `/portal/users` (owner-only governance) and `/portal/media` (per-user favorites/topics/blocks) UI + APIs
- New pure-Python audio core (`range_proxy.py`, `rss_channels.py`, `standalone.py`) wired into `main.py` and `/portal/ytlite`
- Personalized turn channel/topic resolution & blocklist enforcement in `ytlite_tool.py` / `llm_direct.py` / `nlu.py`

## Capabilities

### New Capabilities
- `trusted-proxy-dual-origin`: Fail-closed `192.168.50.89` proxy resolution enabling public `https://baoserver.example.com` + LAN HTTP dual-mode cookies
- `owner-user-governance`: `/portal/users` independent toggle of `ytlite_entitled` / `host_quota_entitled`, account disable + atomic session revocation
- `per-user-media-prefs`: `/portal/media` favorite channels (Atom RSS ~50ms), keyword topics, and channel/keyword blocklists scoped per user
- `standalone-audio-core`: Pure-Python `yt-dlp` + static `deno` + Atom RSS + 8 MiB RFC 9110 Range proxy with per-`videoId` coalescing and `403`/`410` single-retry

### Modified Capabilities
- `portal-config-validation`: `token_file` / `base_url` become optional when `engine_mode == "standalone"`
- `voice-media-turn`: `play_audio_program` and queue navigation enforce `unified_membership`, match user favorites/topics, and filter blocks before queueing

## Impact

- Zero runtime dependency on CT 105 `ytlite` in default `"standalone"` mode while preserving optional `"hybrid"` / `"external_ytlite"` fallback
- Improves voice channel playback latency (~50ms Atom RSS vs ~2.5s text search) and isolates `web_app.py` below 900 LOC
- Backward-compatible SQLite `v6` migration preserves all existing `owner`/`member` accounts, devices, BYOK credentials, and turn history
