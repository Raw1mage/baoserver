# Tasks: baoserver_standalone-media

## A1. Public Ingress, Trusted Proxy & Web Server Split (Owner: ◆baoserver_standalone-media Proxy/HTTP Worker)

- [x] 1.1 Extend `PortalConfig` (`trusted_proxy_ips`, `public_origin`, `default_ytlite_entitled`) and `YtliteConfig` (`engine_mode`, `invidious_api_url`, `deno_bin`, `ytdlp_cache_ttl_s`, `rss_cache_ttl_s`, `rss_timeout_s`), skipping `ytlite.token_file` requirement in `standalone` mode — artifact: baoserver/core/config.py
- [x] 1.2 Implement fail-closed CT 509 (`192.168.50.89`) trusted proxy extraction (`ClientOriginContext`, rightmost-untrusted XFF, spoof guard) and dual-mode `__Host-bao_sid` / `bao_sid` cookies — artifact: baoserver/portal/proxy.py, baoserver/portal/sessions.py
- [x] 1.3 Extract `ThreadingHTTPServer`, TLS wrapper, CSP/security headers, and `PortalHandler` out of `web_app.py` — split: baoserver/portal/web_app.py into baoserver/portal/http_server.py keeping `web_app.py` below 900 LOC — artifact: baoserver/portal/http_server.py, baoserver/portal/web_app.py
- [x] 1.4 Author unit tests covering untrusted LAN spoof rejection, CT 509 XFF rightmost-untrusted resolution, dual-mode cookies, and `standalone` config load without `token_file` — artifact: baoserver/tests/test_portal_proxy_split.py

## A2. Schema v6, Owner User Governance & Per-User Media Preferences (Owner: ◆baoserver_standalone-media Data/Portal Worker)

- [x] 2.1 Implement idempotent SQLite `v5 -> v6` migration adding `users.ytlite_entitled DEFAULT 1` and `user_media_channels`, `user_media_topics`, and `user_media_blocks` tables with indexes — artifact: baoserver/portal/db.py
- [x] 2.2 Extend `AuthService` & `UserRecord` with `ytlite_entitled`, independent D-13 `host_quota_entitled` toggle, last-owner protection, and atomic session revocation when disabling an account — artifact: baoserver/portal/auth.py
- [x] 2.3 Build owner-only `/portal/users` SSR page, `/api/portal/admin/users/*` REST endpoints (`403` for `member`, CSRF-protected), and DOM-only frontend JS — artifact: baoserver/portal/users_routes.py, baoserver/portal/static/users.js
- [x] 2.4 Build `MediaPrefsStore` (quotas, `@handle`/URL/`UC...` validators), user-scoped `/portal/media` SSR + `/api/portal/media/*` routes + Atom RSS preview, DOM-only `media_prefs.js`, and SPA router dispatch — artifact: baoserver/portal/media_prefs.py, baoserver/portal/media_prefs_routes.py, baoserver/portal/static/media_prefs.js, baoserver/portal/static/app.js
- [x] 2.5 Author unit tests for `v6` migration idempotency, D-13 isolation, last-owner guard, session revocation, cross-tenant `/portal/media` `404` isolation, and zero-`innerHTML` checks — artifact: baoserver/tests/test_v6_users_media_prefs.py

## A3. Standalone Pure-Python Audio Core (Owner: ◆baoserver_standalone-media Audio Core Worker)

- [x] 3.1 Implement `range_proxy.py`: RFC 9110 `parse_range()`, 8 MiB `UPSTREAM_CHUNK` loop with 64 KiB `READ_CHUNK`, pre-header first-segment open, `206 Content-Range` verification, short-read abort, per-`videoId` coalescing lock, TTL cache (`min(ttl, expire-300)`), and single `403`/`410` cache-invalidation retry — artifact: baoserver/providers/media/range_proxy.py
- [x] 3.2 Implement `rss_channels.py`: safe YouTube Atom XML client (`feeds/videos.xml?channel_id=UC...`, XXE/DOCTYPE rejection, 5m TTL cache, ~50ms feed fetch) + `yt-dlp` `@handle`/URL resolution to `UC...` — artifact: baoserver/providers/media/rss_channels.py
- [x] 3.3 Implement `StandaloneMediaClient` (`yt-dlp` `extract_flat` search + `format="140"` extract with `/usr/local/bin/deno`) and `MediaRouterClient` (`standalone` | `hybrid` | `external_ytlite`) wired cleanly into `main.py` and `media_queue.py` — artifact: baoserver/providers/media/standalone.py, baoserver/providers/media/ytlite.py, baoserver/providers/media/__init__.py, baoserver/core/media_queue.py, baoserver/main.py
- [x] 3.4 Author offline unit tests for Range `200`/`206`/`416`, 2x parallel `RockFFPlayer` `bytes=0-` coalescing, `403`/`410` single retry, short-read abort, Atom RSS parsing & XXE rejection, and `engine_mode` routing — artifact: baoserver/tests/test_standalone_media_core.py

## A4. Personalized Voice Turn Resolution & Unified Entitlement Policy (Owner: ◆baoserver_standalone-media Agent/Policy Worker)

- [x] 4.1 Wire `PortalRuntime` & `YtliteRuntimeCoordinator.evaluate_device_policy()` (`unified_membership` fail-closed check on `disabled_at IS NULL && ytlite_entitled == 1` + cached owner media prefs snapshot) — artifact: baoserver/portal/runtime.py, baoserver/portal/ytlite_coordinator.py
- [x] 4.2 Update `llm_direct.py`, `ytlite_tool.py`, and `nlu.py` to inject compact favorite channel/topic hints, fast-path matching channel aliases via ~50ms Atom RSS, expand topic presets, and strip `user_media_blocks` pre-queue (extract tool/prompt declarations out of `llm_direct.py` — split: baoserver/agent/llm_direct.py below 900 LOC) — artifact: baoserver/agent/llm_direct.py, baoserver/agent/ytlite_tool.py, baoserver/edge/nlu.py
- [x] 4.3 Author unit tests for `unified_membership` denials, favorite-channel RSS fast-path, topic query/duration expansion, and blocked-channel/keyword filtering — artifact: baoserver/tests/test_personalized_voice_media.py

## A5. Hot-Reload Admin Controls, Diagnostics & Verification (Owner: ◆baoserver_standalone-media Diagnostics/QA)

- [x] 5.1 Extend `ytlite_admin.py`, `ytlite_coordinator.py`, `ytlite_routes.py`, `ytlite.js`, and SPA router dispatch (extract shared page/API helpers out of `app.js` — split: baoserver/portal/static/app.js below 900 LOC) with live `engine_mode` switching, SSRF-checked `invidious_api_url` fallback, `yt-dlp`/`deno`/Atom RSS diagnostics, and cache/coalesce telemetry — artifact: baoserver/portal/ytlite_admin.py, baoserver/portal/ytlite_coordinator.py, baoserver/portal/ytlite_routes.py, baoserver/portal/static/ytlite.js, baoserver/portal/static/app.js
- [x] 5.2 Run full pytest suite, `leak_guard.py`, `plan-validate.ts --placeholders block`, and `specbase_plan_check` verifying zero `web_app.py` monolith blockers — artifact: design.md
- [x] 5.3 Produce CT 510 provisioning checklist (`yt-dlp>=2026.11.23` in `/opt/baoserver/venv`, static `/usr/local/bin/deno`) and CT 509 `wuyangadmin` BRNS rollout spec — artifact: handoff.md
