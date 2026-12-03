# Proposal: baoserver/ytlite-control

## Why

`baoserver` (`5da4d21`, CT 510 `192.168.50.12`) already integrates with the external `ytlite` LAN audio service (`CT 105`, `192.168.50.41:1214`) through static TOML (`[ytlite]` in `baoserver/core/config.py`), `YtliteClient` (`baoserver/providers/media/ytlite.py`), `MediaQueueManager` (`baoserver/core/media_queue.py`), LLM tool `play_audio_program` (`baoserver/agent/llm_direct.py`), voice queue navigation / `auto_next` (`baoserver/edge/nlu.py`), and the Range-aware `/ainirobot/yt/<token>.m4a` proxy (`baoserver/main.py`).

However, managing this external collaboration currently has five operational gaps:

1. **No runtime control plane or hot kill switch**: Turning `ytlite` on/off, changing endpoints (`base_url`, `public_base_url`), tuning timeouts/limits/TTL, or rotating the Service Bearer Token requires SSH + manual TOML edits + restarting `baoserver.service`, interrupting live household speakers.
2. **No role separation between System Admin and Device Users**: Inviting household/external `member` accounts (with `host_quota_entitled = 0`) exposes them to the host's `ytlite` LAN service unless a multi-tenant gate distinguishes `owner` vs `member` speakers cleanly.
3. **No UI-level connectivity & stream diagnostics**: Operators cannot verify `CT 510 <-> CT 105` health, auth validity, search results, or `itag 140` stream readiness from the Portal without CLI `curl` probes (while keeping bearer tokens redacted).
4. **No visibility or emergency stop for active queues**: Per-device playback queues (`MediaQueueManager`) hold opaque tokens and multi-track lists in memory with no live admin inspection or safe stop/clear endpoint.
5. **No filtering/playback safety knobs**: Filtering live streams (`skip_live`), duration bounds (`min_duration_s`, `max_duration_s`), and disabling `auto_next` callbacks currently cannot be tuned dynamically.

## What Changes

Add an **`owner`-only Web Portal `ytlite` Control Plane** and thread-safe runtime hot-reload coordinator on top of existing `baoserver` (`5da4d21`, schema `v4 -> v5`):

- **Role-separated Web UI & API (`/portal/ytlite`, `/api/portal/admin/ytlite/*`)**: New topbar entry `ytlite 媒體` visible ONLY when `role == "owner"`. All backend endpoints enforce `role == "owner"` (`403 PORTAL_OWNER_REQUIRED` for `member`), double-submit `X-CSRF-Token`, strict CSP (`default-src 'self'; script-src 'self'`), zero `innerHTML` DOM rendering, and sliding-window probe rate limits.
- **SQLite `v4 -> v5` persistence & layered precedence**: New `ytlite_settings` and `ytlite_audit_log` tables in `baoserver/portal/db.py`, resolving `baoserver.toml [ytlite]` defaults -> SQLite persisted overrides with atomic hot-reload into runtime components without restarting `baoserver.service`, while staying 100% backward-compatible when `[portal].enabled = false`.
- **Token confidentiality (`file` vs `portal_encrypted`)**: Supports existing `token_file` (`/etc/baoserver/ytlite.token`) OR AES-256-GCM encrypted Portal overrides (`ByokCrypto`, `AAD = system:ytlite_token`, `/etc/baoserver/portal-master.key`) with one-click revert to `file`, masked status/tail only, and zero plaintext secret readback or logging.
- **Controllable parameters with SSRF & numeric guards**: Runtime `enabled` kill switch, `base_url` & `public_base_url` (reusing `_is_blocked_metadata_host` while allowing LAN IPs + HTTP/HTTPS), `timeout_s` (`2.0..30.0`), `search_limit` (`1..20`), `queue_ttl_s` (`300..86400`), `skip_live`, `min_duration_s` / `max_duration_s`, `auto_next_enabled`, announcement formatting toggle, queue/token capacity bounds, and `member_access` (`owner_only` | `all_users`).
- **Live probe, telemetry & per-device queue controls**: Rate-limited search + optional `itag 140` `HEAD` probe (`POST /api/portal/admin/ytlite/test`, alias `.../probe`), thread-safe runtime metrics & last-status snapshots, and active queue listing + per-device / global clear actions.

## Capabilities

### New Capabilities
- `owner-ytlite-control-ui`: Owner-only SSR shell `/portal/ytlite`, vanilla ES module UI (`app.js`), and RBAC/CSRF-protected admin endpoints (`/api/portal/admin/ytlite/*`).
- `ytlite-hot-reload-layer`: Thread-safe `YtliteRuntimeCoordinator` propagating TOML+SQLite overrides, encrypted/file Bearer tokens, filters, and `MediaQueueManager` TTL without service restarts.
- `ytlite-multi-tenant-policy`: Fail-closed per-device `member_access` enforcement (`owner_only` vs `all_users`) in `llm_direct.py` and `nlu.py` with spoken refusal and zero upstream `ytlite` calls when denied.
- `ytlite-live-probe-and-queues`: Rate-limited connectivity/auth/itag-140 probe, runtime error/latency snapshots, active queue inspection, and safe queue clear endpoints with `ytlite_audit_log`.

### Modified Capabilities
- `portal-db-schema`: Idempotent migration `v4 -> v5` adding `ytlite_settings` and `ytlite_audit_log` while preserving existing Phase 1/2/inplace-transfer tables and rows.
- `portal-nav-rbac`: `_render_shell` conditionally renders the `ytlite 媒體` nav link only for `role == "owner"`.
- `ytlite-media-client-proxy`: `YtliteConfig`, `YtliteClient`, `MediaQueueManager`, and `main.py:ytlite_media_proxy` support atomic runtime snapshot reload, live/duration filtering, queue snapshot/clear, and instant `503` kill-switch gating.

## Impact

- **Database**: `/srv/baoserver/state/portal.db` migrates cleanly `v4 -> v5`; no changes to existing `users`, `sessions`, `devices`, `pairing_codes`, `device_settings`, `provider_credentials`, or `turn_history`.
- **Voice Pipeline (`h2asr` / `nlu` / `llm_direct` / `media`)**: In-memory lock-guarded lookup adds sub-millisecond overhead; `[portal].enabled = false` or TOML-only unit tests retain full backward compatibility (`test_ytlite_media.py`).
- **External Systems**: CT 105 (`ytlite`, `192.168.50.41:1214`) and physical speaker (`192.168.50.64`) require zero modifications; all admin probes originate from CT 510 (`baoserver`) with SSRF and rate-limit protection.
- **Documentation & Sign-Off**: Explicit open design decisions (`DD-1`, `DD-2`, `DD-3`) are documented in `design.md` for user approval prior to implementation.
