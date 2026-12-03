# Errors: baoserver_standalone-media

## Outcome Codomain

Every IDEF0 activity module (`A1..A5`) declares the complete set of states it can produce (`ok`, `failed`, `empty`, `not-run`, `indeterminate`), naming exact emission sites.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `A1` | `200/302` | ok | Trusted proxy headers resolved (`proxy.py`) or direct peer verified; dual-mode cookie attributes bound and HTTP response flushed (`http_server.py`) | `baoserver/portal/proxy.py:resolve_client_context`, `baoserver/portal/http_server.py:PortalHandler._write_response` |
| `A1` | `400/413/415/ConfigError` | failed | Malformed HTTP framing, oversized request body (`>65536`), unsupported media type (`http_server.py`), or invalid TOML `[portal]`/`[ytlite]` config | `baoserver/portal/http_server.py:PortalHandler._dispatch`, `baoserver/core/config.py:load_config` |
| `A1` | `via_trusted_proxy=false` | empty | Peer sent forwarded headers from an untrusted IP; spoofed headers stripped and empty proxy metadata returned cleanly | `baoserver/portal/proxy.py:resolve_client_context` |
| `A1` | `allow_insecure_http_dev=false / portal_disabled` | not-run | Portal runs HTTPS-only or `portal.enabled=false`; HTTP dev cookie fallback or Portal HTTP thread is skipped | `baoserver/portal/web_app.py:PortalRouter._cookie_secure`, `baoserver/main.py:main` |
| `A1` | `n/a (deterministic socket+config decision)` | indeterminate | Peer IP membership in `trusted_proxy_ips` and TLS boolean resolve deterministically | `n/a (deterministic socket+config decision)` |
| `A2` | `200/201` | ok | Schema `v6` migrated (`db.py`), user flags toggled with D-13 isolation, disabled sessions revoked (`auth.py`), or user-scoped channel/topic/block saved | `baoserver/portal/db.py:run_migrations`, `baoserver/portal/users_routes.py:handle_users_api`, `baoserver/portal/media_prefs_routes.py:handle_media_prefs_api` |
| `A2` | `400/403/404/409` | failed | `member` caller rejected (`PORTAL_OWNER_REQUIRED`), last active owner protected, invalid `UC...`/`@handle`/block rule, quota limit reached, or cross-user row miss | `baoserver/portal/users_routes.py:require_owner`, `baoserver/portal/auth.py:AuthService.set_user_disabled`, `baoserver/portal/media_prefs.py:MediaPrefsStore` |
| `A2` | `[]` | empty | Authenticated user has zero saved channels, topics, or block rules; returns empty lists cleanly | `baoserver/portal/media_prefs.py:MediaPrefsStore.list_preferences` |
| `A2` | `cur_ver >= 6` | not-run | SQLite `schema_migrations` already at version `>= 6`; `_apply_v6_migration` skipped idempotently | `baoserver/portal/db.py:run_migrations` |
| `A2` | `n/a (ACID SQLite transaction)` | indeterminate | SQLite `BEGIN IMMEDIATE` transactions either commit all statements or roll back atomically | `n/a (ACID SQLite transaction)` |
| `A3` | `200/206` | ok | Search/RSS returned valid `MediaTrack` list, or `RangeAudioProxy` opened first 8 MiB segment before headers and streamed complete bytes | `baoserver/providers/media/standalone.py:MediaRouterClient`, `baoserver/providers/media/range_proxy.py:RangeAudioProxy.open_audio_stream` |
| `A3` | `416/502/503/504/YtliteError` | failed | Unsatisfiable Range, unsafe Atom XML (`rss_unsafe_xml`), missing `deno`/`yt-dlp`, upstream `403`/`410` after single retry, timeout, or short-read abort | `baoserver/providers/media/range_proxy.py:RangeAudioProxy`, `baoserver/providers/media/rss_channels.py:RssChannelClient`, `baoserver/main.py:ytlite_media_proxy` |
| `A3` | `[]` | empty | Search or Atom RSS query executed cleanly with zero non-live matching tracks within duration bounds | `baoserver/providers/media/standalone.py:StandaloneMediaClient.search`, `baoserver/providers/media/rss_channels.py:RssChannelClient.fetch_channel_videos` |
| `A3` | `503 YTLITE_DISABLED` | not-run | Media subsystem disabled (`enabled=false`) or `standalone` extraction skipped under `engine_mode=external_ytlite` | `baoserver/main.py:ytlite_media_proxy`, `baoserver/providers/media/standalone.py:MediaRouterClient` |
| `A3` | `n/a (pre-header open + EOF length check)` | indeterminate | First segment must return exact `200`/`206` before headers commit, and short reads fail explicitly | `n/a (pre-header open + EOF length check)` |
| `A4` | `play_audio` | ok | Entitled non-disabled speaker queued tracks (via RSS fast-path or search, blocklist-filtered) and returned LAN `.m4a` URL | `baoserver/agent/ytlite_tool.py:execute_play_audio_program`, `baoserver/edge/nlu.py:_queue_nav_reply` |
| `A4` | `refusal_text` | failed | Upstream/extractor failure, `live_only`, or all candidate results stripped by `user_media_blocks` (`media_all_blocked`) | `baoserver/agent/ytlite_tool.py:execute_play_audio_program` |
| `A4` | `no_results / end_of_queue` | empty | Valid search yielded zero playable results, or `next_track`/`prev_track` reached queue boundary | `baoserver/edge/nlu.py:_queue_nav_reply`, `baoserver/agent/ytlite_tool.py:execute_play_audio_program` |
| `A4` | `access_allowed=false` | not-run | Device unbound, owner disabled (`disabled_at != NULL`), `ytlite_entitled=0`, or `auto_next=false`; voice call blocked before invoking `yt-dlp` | `baoserver/portal/ytlite_coordinator.py:YtliteRuntimeCoordinator.evaluate_device_policy` |
| `A4` | `n/a (fail-closed boolean gate)` | indeterminate | Missing device owner or policy hook always resolves fail-closed (`access_allowed=false`) | `n/a (fail-closed boolean gate)` |
| `A5` | `200` | ok | Config hot-reload committed to SQLite and applied atomically, or rate-limited probe returned diagnostics JSON with secrets scrubbed | `baoserver/portal/ytlite_coordinator.py:YtliteRuntimeCoordinator.update_and_reload`, `baoserver/portal/ytlite_coordinator.py:YtliteRuntimeCoordinator.run_probe` |
| `A5` | `400/403/429/502/503` | failed | Invalid bounds/`engine_mode`/SSRF URL (`PORTAL_INVALID_INPUT`), non-owner (`PORTAL_OWNER_REQUIRED`), probe rate limit exceeded (`PORTAL_RATE_LIMITED`), or broken binary/feed | `baoserver/portal/ytlite_admin.py:validate_ytlite_config`, `baoserver/portal/ytlite_coordinator.py:YtliteRuntimeCoordinator._consume_probe_slot` |
| `A5` | `queues=[] / audit=[]` | empty | Zero active device queues or empty `ytlite_audit_log` returned cleanly | `baoserver/portal/ytlite_coordinator.py:get_status`, `baoserver/portal/ytlite_admin.py:YtliteSettingsStore.list_audit` |
| `A5` | `none` | not-run | Request path outside `/portal/ytlite` & `/api/portal/admin/ytlite/*` skipped (`None`) or `reset` noop when overrides empty | `baoserver/portal/ytlite_routes.py:handle_ytlite_api` |
| `A5` | `n/a (synchronous RLock state + probe)` | indeterminate | Coordinator config snapshot and probe diagnostic flags resolve deterministically | `n/a (synchronous RLock state + probe)` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PORTAL_OWNER_REQUIRED` | Non-`owner` session hits `/portal/users`, `/api/portal/admin/users/*`, `/portal/ytlite`, or `/api/portal/admin/ytlite/*` | HTTP `403` JSON `{ok:false, error:{code}}` / SSR `403` | Log in with an `owner` account; members only access `/portal/`, `/portal/settings`, `/portal/history`, and `/portal/media`. |
| `PORTAL_LAST_OWNER_PROTECTED` | Owner attempts to disable or demote the sole remaining active `owner` | HTTP `409` JSON error | Create/enable a second `owner` account before disabling this account. |
| `PORTAL_USER_DISABLED` | Session or login attempt targets an account with `disabled_at IS NOT NULL` | HTTP `401/403` + voice turn refusal | Owner re-enables the user in `/portal/users`. |
| `PORTAL_QUOTA_LIMIT` | User exceeds media preference row limits (50 channels, 50 topics, or 100 blocks) | HTTP `400` JSON error | Remove unused channels, topics, or block rules in `/portal/media` before adding new entries. |
| `PORTAL_INVALID_INPUT` | Invalid `engine_mode`, out-of-range integer/float, malformed `UC...` channel ID, or SSRF metadata IP in `invidious_api_url` / `base_url` | HTTP `400` JSON error | Correct parameter bounds or provide a non-metadata `http(s)://` URL. |
| `PORTAL_RATE_LIMITED` | Owner `/api/portal/admin/ytlite/probe` or channel resolve exceeds per-minute window | HTTP `429` + `Retry-After` header | Wait `retry_after` seconds before retrying probe/resolve. |
| `YTLITE_DISABLED` | Media subsystem disabled (`enabled=false`) during `/ainirobot/yt/{token}.m4a` request | HTTP `503` JSON `{code:"503", error:"YTLITE_DISABLED"}` | Owner enables media control switch in `/portal/ytlite` (hot-reloads without restart). |
| `deno_missing` | Configured `ytlite.deno_bin` missing or non-executable in `standalone` mode | `YtliteError("deno_missing", 503)` / probe status | Install static `deno` binary to `/usr/local/bin/deno` (`chmod 0755`) or adjust `deno_bin` in `/portal/ytlite`. |
| `ytdlp_missing` | `yt_dlp` module unimportable in Python venv | `YtliteError("ytdlp_missing", 503)` / probe status | Install `yt-dlp>=2026.11.23` into `/opt/baoserver/venv` or temporarily switch `engine_mode` to `external_ytlite`. |
| `range_unsatisfiable` | Speaker requests `Range` outside `[0, total_size - 1]` | HTTP `416` + `Content-Range: bytes */{total}` | Client resets playback offset to `0` (`bytes=0-`). |
| `upstream_short_read` | CDN TCP stream closes before delivering promised segment `Content-Length` | Stream abort (connection closed) after partial payload; logged telemetry | Speaker restarts stream; CDN cache invalidated if persistent. |
| `upstream_forbidden` | Signed CDN URL returns `403` or `410` after single cache-invalidation re-resolve retry | HTTP `502` JSON before headers flush (when segment 0 fails) | Check YouTube PO-token/IP reputation; switch `/portal/ytlite` `engine_mode` to `hybrid` + `invidious_api_url` / CT 105 fallback. |
| `rss_unsafe_xml` | Atom feed HTTP body exceeds 1 MiB or contains `<!DOCTYPE`/`<!ENTITY` declarations | `YtliteError("rss_unsafe_xml", 502)` | Reject response immediately; inspect outbound DNS/network integrity. |
| `media_all_blocked` | Every candidate track returned by RSS/search matched the owner's `user_media_blocks` | Voice reply: 「抱歉，符合的內容已被您的媒體封鎖清單過濾。」 | Adjust block keywords/channels in `/portal/media` or request a different query. |
| `member_entitlement_denied` | Device owner has `ytlite_entitled=0` or `disabled_at IS NOT NULL` under `unified_membership` | Voice denial telemetry (`denials_member`) + spoken refusal | Owner enables `ytlite_entitled` for that account in `/portal/users`. |
