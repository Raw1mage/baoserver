# Design: baoserver_standalone-media

## Context

Following `pkcs12`'s architectural pivot away from cross-site OAuth2 SSO (`plans/baoserver_unified-membership/`, now archived), `baoserver` will operate as a **Standalone All-in-One Media & Voice Portal** published at `https://baoserver.example.com/`.

Grounded state of the current codebase:
- `baoserver/portal/sessions.py:76-81` (`request_is_https`) trusts `X-Forwarded-Proto` unconditionally from any sender, and `baoserver/portal/web_app.py:1044-1052` passes raw `self.client_address[0]` without verifying a trusted reverse proxy allowlist.
- `baoserver/portal/web_app.py` is `1110` LOC (`PortalRouter` UI/API routes + `serve_portal` / `PortalHandler` HTTP server plumbing at lines `997-1110`), exceeding the `1000`-LOC module ceiling and requiring extraction of HTTP server plumbing (`split: baoserver/portal/web_app.py`).
- `baoserver/portal/db.py:148-156` & `578-662` currently runs `schema_migrations` up to `v5` (`ytlite_settings`, `ytlite_audit_log`), with `users` carrying `role`, `host_quota_entitled`, and `disabled_at`, but lacks `ytlite_entitled` and per-user media preference tables.
- `baoserver/core/config.py:671-688` unconditionally checks and requires `ytlite.token_file` whenever `cfg.ytlite.enabled` is true, assuming CT 105 HTTP dependency even when running locally standalone.
- `baoserver/providers/media/ytlite.py`, `baoserver/core/media_queue.py`, `baoserver/agent/ytlite_tool.py`, `baoserver/agent/llm_direct.py`, `baoserver/edge/nlu.py`, `baoserver/portal/ytlite_admin.py`, `baoserver/portal/ytlite_coordinator.py`, and `baoserver/main.py` already implement the clean `MediaTrack`, `UpstreamAudioStream`, `YtliteError`, `YtliteTurnPolicy`, `MediaQueueManager`, and `/ainirobot/yt/{token}.m4a` seams.

## Goals / Non-Goals

**Goals**
- Eliminate CT 105 `ytlite`, Docker, Postgres, and Google OAuth (`gauth`) runtime dependencies by embedding pure-Python YouTube search (`yt-dlp`), channel Atom RSS (`feeds/videos.xml`), `itag 140` resolution (`yt-dlp` + static `deno`), and RFC 9110 Range proxy directly into `baoserver` (`A3`).
- Harden public HTTPS ingress (`https://baoserver.example.com/`) via CT 509 (`192.168.50.89`) trusted proxy validation, dual-mode cookies, and `web_app.py` split into `http_server.py` (`A1`).
- Deliver `v6` schema migration, owner-only `/portal/users` governance with strict D-13 (`host_quota_entitled` vs `ytlite_entitled`) isolation, and user-facing `/portal/media` customization for channels, keyword topics, and blocklists (`A2`).
- Personalize voice media turns with ~50ms Atom RSS favorite-channel resolution, topic expansion, and mandatory pre-queue blocklist filtering (`A4`).
- Expose `engine_mode` live hot-reload switching and `yt-dlp`/`deno`/RSS/cache probe telemetry in `/portal/ytlite` (`A5`).

**Non-Goals**
- Any OAuth2 authorization server, JWKS endpoint, cross-site SSO cookie sharing, or Google Account linking.
- Exposing `/ainirobot/*` speaker LAN endpoints to public Cloudflare/nginx traffic.
- Installing Docker, PostgreSQL, or extra heavy background daemons on CT 510 (4 vCPU, 3 GiB RAM).

## Architecture Overview (Derived 1:1 from `idef0.json` & `grafcet.json`)

```mermaid
flowchart LR
    EXT["Cloudflare DNS-only (baoserver.example.com)"] --> CT509["CT 509 edge-nginx (192.168.50.89)"]
    CT509 --> A1["A1 Public Ingress, Proxy & Split (proxy.py, http_server.py)"]
    A1 --> A2["A2 Schema v6, /portal/users & /portal/media (db.py, auth.py, media_prefs.py)"]
    A2 --> A4["A4 Personalized Voice Turn & Entitlement (ytlite_tool.py, llm_direct.py, nlu.py)"]
    A3["A3 Standalone Audio Core (yt-dlp, deno, rss_channels.py, range_proxy.py)"] --> A4
    A3 --> SPK["Speaker LAN /ainirobot/yt/{token}.m4a"]
    A5["A5 Hot-Reload & Live Telemetry (ytlite_admin.py, ytlite_coordinator.py)"] --> A3
    A4 --> A5
```

- Monolith cleanup scope (`< 900 LOC` ceiling targets): `split: baoserver/portal/web_app.py` (to `http_server.py`), `split: baoserver/agent/llm_direct.py` (tool/prompt builders), and `split: baoserver/portal/static/app.js` (shared SPA/API helpers).

## Decisions

### Open Design Decisions (For `pkcs12` Sign-Off Before Implementation)

- **DD-1: Default `engine_mode` on rollout**
  - **Option A (Recommended)**: `"standalone"` — pure All-in-One `yt-dlp` + `deno` + Atom RSS inside `baoserver` with zero runtime dependency on CT 105 `ytlite`; operators can still switch to `"hybrid"` or `"external_ytlite"` live in `/portal/ytlite` without restart.
  - **Option B**: `"hybrid"` — try `standalone` first and automatically fall back to configured CT 105 `external_ytlite` / `invidious_api_url` on extraction failure.
  - **Option C**: `"external_ytlite"` — preserve CT 105 HTTP client as default and switch manually in UI after CT 510 validation.

- **DD-2: YouTube Anti-Bot / PO-Token Contingency**
  - **Option A (Recommended)**: Ship `yt-dlp>=2026.11.23` + static `/usr/local/bin/deno` now, plus an optional `invidious_api_url` / `external_ytlite` fallback field in `/portal/ytlite` (zero extra daemon on CT 510, keeping memory well within 3 GiB).
  - **Option B**: Bundle a `bgutil-ytdlp-pot-provider` sidecar service directly on CT 510 upfront.

- **DD-3: Per-User Media Preferences UI Placement**
  - **Option A (Recommended)**: Dedicated topbar tab `媒體偏好` (`/portal/media`) visible to entitled authenticated users (`owner` and `member`), cleanly separating device/LLM/TTS settings from YouTube channels, topics, and blocklists.
  - **Option B**: Embed as an expandable subsection inside `/portal/settings`.

### Locked Architectural Decisions

- **DD-4: Dual-Mode Public Ingress & LAN HTTP Fallback (Locked per `pkcs12` & `wuyangadmin`)**:
  `PortalConfig` adds `trusted_proxy_ips = ["192.168.50.89"]`, `public_origin = "https://baoserver.example.com"`, and `default_ytlite_entitled = True`. `proxy.py` resolves `client_ip` (rightmost non-trusted address in `X-Forwarded-For`, fallback `X-Real-IP`) and `effective_proto` (`X-Forwarded-Proto`) **only** when `remote_ip in trusted_proxy_ips`. `__Host-bao_sid` / `__Host-bao_pre_csrf` cookies emit on HTTPS; `bao_sid` / `bao_pre_csrf` emit on LAN HTTP when `allow_insecure_http_dev = True`. `baoserver_unified-membership` cross-site OAuth2 SSO is permanently retired.

- **DD-5: Schema `v5 -> v6` & Strict D-13 Isolation (Locked per `pkcs12`)**:
  `db.py:_apply_v6_migration` adds `users.ytlite_entitled INTEGER NOT NULL DEFAULT 1` (`default_ytlite_entitled` for new invited members) and three `user_id`-owned tables (`user_media_channels`, `user_media_topics`, `user_media_blocks`). `AuthService` and `/portal/users` govern `ytlite_entitled` and `host_quota_entitled` orthogonally: granting media never unlocks host LLM/TTS quota, and vice versa. Disabling a user atomically deletes active `sessions` rows and blocks login/API/speaker turns; a last-owner guard prevents disabling or demoting the final active `owner`.

- **DD-6: Standalone Pure-Python Audio Proxy & Cache Bounds (`ytlite ff66f10` Invariants)**:
  `range_proxy.py` ports CT 105's proven `audio_api.py:199-454` resilience: RFC 9110 `parse_range()` (`200`/`206`/`416`), 8 MiB `UPSTREAM_CHUNK` outer segment loop with 64 KiB `READ_CHUNK` inner streaming, opening the first upstream segment **before** flushing HTTP response headers (so upstream timeouts/errors emit clean `502`/`504`), verifying upstream `206 Content-Range`, aborting cleanly on short reads, shielded teardown on client disconnect, per-`videoId` `threading.Lock()` coalescing (essential when `RockFFPlayer` sends two concurrent `Range: bytes=0-` probes), TTL cache bounded by `min(ytdlp_cache_ttl_s, url_expire - 300)`, and single `403`/`410` cache-invalidation + re-resolve retry (checking matching content total size).

- **DD-7: Personalized Voice Turn Pipeline & Zero-Auth Atom RSS (~50ms)**:
  `rss_channels.py` queries `https://www.youtube.com/feeds/videos.xml?channel_id={UC...}` (`UC[A-Za-z0-9_-]{22}` validated) with DOCTYPE/ENTITY rejection (XXE guard) and 5-min in-memory TTL cache. In `ytlite_tool.py`, matching a pinned/favorite channel alias triggers Atom RSS latest episodes directly (~50ms); matching a topic expands `query_text` + per-topic `skip_live`/`min_duration_s`/`max_duration_s`; every candidate `MediaTrack` list is filtered against the speaker owner's `user_media_blocks` before `media_queue.set_queue()`.

- **DD-8: CT 509 (`wuyangadmin`) Companion Rollout Contract (Cross-Repo Handoff)**:
  A separate `[BRNS-DISPATCH]` to `wuyangadmin` upon implementation provisions CT 509 `edge-nginx` server block (`baoserver.example.com` -> `proxy_pass http://192.168.50.12:8443`), HTTP-01 Let's Encrypt certificate, `client_max_body_size 2m`, auth endpoint `limit_req`, and host-only HSTS (`max-age=31536000` without `includeSubDomains`). `/ainirobot/*` and `:8121` remain strictly unexposed externally.

## Risks / Trade-offs

- **YouTube bot-detection / PO-token changes on CT 510 IP** — mitigation: `standalone.py` supports live `"hybrid"` / `invidious_api_url` / `"external_ytlite"` hot-swap in `/portal/ytlite` without daemon restart, plus `DD-2` preserves clean contingency hook.
- **Peak memory spikes from concurrent `yt-dlp` + `deno` subprocess/extract calls on CT 510 (3 GiB RAM)** — mitigation: per-`videoId` lock coalescing prevents parallel `RockFFPlayer` probes from spawning duplicate resolvers; 10-min resolved URL cache + 5-min RSS cache minimize invocations; `/portal/ytlite` probe endpoint enforces sliding-window RPM rate limit.
- **Unauthenticated Atom RSS XML DoS/XXE** — mitigation: `rss_channels.py` enforces strict `UC[A-Za-z0-9_-]{22}` format, 1 MiB response read cap, rejects any `<!DOCTYPE` or `<!ENTITY` before `ElementTree.fromstring()`, and caches parse errors briefly or surfaces clean `rss_parse_error`.
- **Untrusted proxy header spoofing from LAN** — mitigation: `proxy.py` checks `peer_ip in trusted_proxy_ips` before inspecting forwarding headers; untrusted peers cannot spoof HTTPS (`Secure` cookie bypass) or rate-limit IP buckets (`X-Forwarded-For`).
- **`web_app.py` monolith growth (`1110` LOC)** — mitigation: Task `1.3` (`split: baoserver/portal/web_app.py`) extracts HTTP server lifecycle into `baoserver/portal/http_server.py` before adding new user/media routes (`users_routes.py`, `media_prefs_routes.py` remain standalone modules).

## Critical Files

- `baoserver/core/config.py` — Add `[portal]` trusted proxy / `default_ytlite_entitled` and `[ytlite]` `engine_mode` / `deno_bin` / `invidious_api_url` / TTL fields; skip `token_file` requirement in `standalone` mode.
- `baoserver/portal/proxy.py` — New leaf module verifying `remote_ip in trusted_proxy_ips` and extracting safe client IP + effective scheme.
- `baoserver/portal/sessions.py` — Integrate `proxy.py` into `request_is_https()` and dual-mode `__Host-bao_sid` / `bao_sid` cookie naming.
- `baoserver/portal/http_server.py` — Extracted `ThreadingHTTPServer`, TLS context, CSP header emission, and `PortalHandler` from `web_app.py`.
- `baoserver/portal/web_app.py` — Slimmed `PortalRouter` SSR shell & navigation (`< 900` LOC after `http_server.py` split).
- `baoserver/portal/db.py` — Idempotent `v5 -> v6` SQLite migration (`users.ytlite_entitled`, `user_media_channels`, `user_media_topics`, `user_media_blocks`).
- `baoserver/portal/auth.py` — `UserRecord.ytlite_entitled`, user listing/toggling, last-owner protection, atomic session revocation on disable, and strict D-13 isolation.
- `baoserver/portal/users_routes.py` — Owner-only `/portal/users` SSR page and `/api/portal/admin/users/*` endpoints.
- `baoserver/portal/static/users.js` — Strict DOM-only frontend controller for `/portal/users`.
- `baoserver/portal/media_prefs.py` — Scoped `MediaPrefsStore` with quota bounds, `@handle`/URL/UC validators, and thread-safe owner lookup cache.
- `baoserver/portal/media_prefs_routes.py` — User-scoped `/portal/media` SSR page and `/api/portal/media/*` CRUD + Atom RSS preview endpoints.
- `baoserver/portal/static/media_prefs.js` — Strict DOM-only frontend controller for `/portal/media`.
- `baoserver/providers/media/range_proxy.py` — Ported RFC 9110 `parse_range`, 8 MiB chunk loop, pre-header open, per-`videoId` coalescing lock, TTL cache, and `403`/`410` single-retry.
- `baoserver/providers/media/rss_channels.py` — Safe YouTube Atom XML client + 5-min TTL cache + `yt-dlp` handle/`UC...` resolver.
- `baoserver/providers/media/standalone.py` — `StandaloneMediaClient` (`yt-dlp` + `deno`) and `MediaRouterClient` (`standalone` / `hybrid` / `external_ytlite`).
- `baoserver/providers/media/ytlite.py` — Shared `MediaTrack`, `UpstreamAudioStream`, `YtliteError`, and fallback HTTP client contracts.
- `baoserver/core/media_queue.py` — Per-device queue & `/ainirobot/yt/{token}.m4a` token mapping.
- `baoserver/main.py` — Instantiate `MediaRouterClient` without requiring CT 105 `token_file` in `standalone` mode; serve Range/HEAD streams.
- `baoserver/agent/ytlite_tool.py` — Unified entitlement check, RSS/topic turn fast-paths, and pre-queue blocklist filter.
- `baoserver/agent/llm_direct.py` — Inject owner's compact Favorite Channels & Topics into LLM context.
- `baoserver/edge/nlu.py` — Enforce `unified_membership` during `auto_next` and `next`/`prev` voice queue navigation.
- `baoserver/portal/runtime.py` — Provide speaker owner lookup (`disabled_at`, `ytlite_entitled`) and cached preference bundle to voice pipeline.
- `baoserver/portal/ytlite_admin.py` — Config validation, bounds, SSRF checks for `invidious_api_url`/`base_url`, and TOML+SQLite layer merge.
- `baoserver/portal/ytlite_coordinator.py` — Hot-reload orchestrator, fail-closed `unified_membership` policy, and `yt-dlp`/`deno`/RSS live probes.
- `baoserver/portal/ytlite_routes.py` — `/portal/ytlite` admin SSR & REST endpoints.
- `baoserver/portal/static/ytlite.js` — Admin controls for `engine_mode`, binary/RSS diagnostics, and standalone cache telemetry.
- `baoserver/portal/static/app.js` — Shared DOM/API helpers dispatching `/portal/users` and `/portal/media` initializers.
