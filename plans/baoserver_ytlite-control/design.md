# Design: baoserver/ytlite-control

## Context

`baoserver` (`5da4d21`) integrates external LAN audio search and Range-proxied M4A streaming from `CT 105` (`ytlite`, default `http://192.168.50.41:1214`) across multiple runtime layers:
- `baoserver/core/config.py:290-298`: `YtliteConfig` (`enabled`, `base_url`, `token_file`, `public_base_url`, `timeout_s`, `search_limit`, `queue_ttl_s`) read once at process boot, with `check_secret_file(cfg.ytlite.token_file, required=True)` gated on `cfg.ytlite.enabled` (`config.py:640-642`).
- `baoserver/providers/media/ytlite.py:116-352`: `YtliteClient` initializes static connection target (`base_url`, `token_file`, `timeout_s`, `search_limit`) and caches `token_file` by `(mtime_ns, size)`, skipping `liveNow=true` items in `search()`.
- `baoserver/core/media_queue.py:32-182`: `MediaQueueManager` stores `_queues: dict[str, _DeviceQueue]` and `_tokens: dict[str, _TokenEntry]` under `threading.RLock()` with fixed `ttl_s`, `max_devices=256`, `max_tokens=4096`.
- `baoserver/main.py:55-107, 240-264`: `ytlite_media_proxy` reads module globals `YTLITE_CLIENT` and `MEDIA_QUEUE`, returning `503` when `None`, `404` on unknown/expired token, and proxying `GET`/`HEAD` `Range` requests to `YtliteClient.open_audio_stream`.
- `baoserver/agent/llm_direct.py:617-763, 802-816`: `DirectGeminiAgent` checks fixed boolean `self.ytlite_enabled` at startup to include `PLAY_AUDIO_PROGRAM_DECLARATION` and `YTLITE_PROMPT_INSTRUCTION`.
- `baoserver/edge/nlu.py:132-144, 212-340`: Uses module globals `MEDIA_QUEUE` and `YTLITE_PUBLIC_BASE_URL` for `auto_next` and voice queue navigation (`下一首`/`上一首`).
- `baoserver/portal/`: Phase 1 + Phase 2 + In-Place Transfer (SQLite WAL schema `v4`) provide `PortalDatabase` (`db.py`), `ByokCrypto` (`crypto.py`), `SessionStore` with `SessionContext.role` (`owner` | `member`), `PortalRouter` (`web_app.py`, owner-only `/api/portal/admin/invites`), and `PortalRuntime` (`runtime.py`).

## Goals / Non-Goals

**Goals**
- Introduce clean **System Admin vs Device User separation**: an `owner`-only `/portal/ytlite` UI page & APIs completely hidden from `member` users (`403 PORTAL_OWNER_REQUIRED`).
- Support **zero-restart atomic hot-reload** across `YtliteClient`, `MediaQueueManager`, `/ainirobot/yt/<token>.m4a`, `llm_direct.py`, and `nlu.py`, even if `baoserver.toml` booted with `[ytlite].enabled = false`.
- Provide **layered precedence** (`baoserver.toml [ytlite]` defaults -> SQLite `v5` overrides) with one-click reset and full backward compatibility when `[portal].enabled = false`.
- Keep Service Bearer Tokens strictly confidential (`file` mode or AES-256-GCM `portal_encrypted` mode via `ByokCrypto`), never returning plaintext secrets or logging raw tokens.
- Add live upstream test probing (search + optional `itag 140` `HEAD`), runtime telemetry counters/last-status snapshots, search filtering (`skip_live`, duration bounds), `member_access` policy enforcement, and live per-device queue inspection/clear controls.

**Non-Goals**
- Modifying CT 105 (`ytlite`) codebase, API contract, or CT 105 token management from `baoserver`.
- Modifying speaker firmware / APK (`xiaobaoTWSpeaker.apk`) or `/etc/baoserver/baoserver.toml` at runtime (Portal writes only to SQLite `portal.db`).
- Allowing `member` accounts to override system-wide `ytlite` endpoint URLs or Service Bearer tokens.

## Decisions

### Functional-to-Module Architecture (`idef0.json` `A1..A5`)

```mermaid
flowchart LR
  U["Owner Browser (/portal/ytlite)"] -->|Session + owner + X-CSRF-Token| A1["A1 PortalRouter & app.js"]
  A1 -->|Validated Config / Key| A2["A2 YtliteSettingsStore & SQLite v5"]
  A2 -->|AES-GCM + EffectiveYtliteConfig| A3["A3 YtliteRuntimeCoordinator"]
  A3 -->|enabled + member_access| A4["A4 llm_direct.py & nlu.py"]
  A3 -->|M4A Proxy 200/206 or 503| S["Speaker /ainirobot/yt/*.m4a"]
  A4 -->|Queue Updates| A5["A5 MediaQueue & Runtime Telemetry"]
  A1 -->|Probe & Queue Admin| A5
```

| IDEF0 Activity | Responsibility | Module Anchors | GRAFCET Steps |
|---|---|---|---|
| `A1` Enforce Owner RBAC & Admin UI | `/portal/ytlite` SSR shell, owner nav visibility, RBAC `403`, CSRF, rate limit, zero-`innerHTML` UI | `baoserver/portal/ytlite_routes.py` (+ hook in `web_app.py`), `static/ytlite.js`, `static/style.css` | `S0`, `S1.S10`, `S1.S12`, `S1.S19` |
| `A2` Manage Config & Encrypted Token | SQLite `v4 -> v5`, SSRF/bound validation, TOML+SQLite merge, AES-256-GCM token storage, audit log | `baoserver/portal/db.py`, `baoserver/portal/ytlite_admin.py` | `S1.S11.S110`, `S1.S11.S111` |
| `A3` Reload Runtime Client & Proxy | Hot-swap effective config snapshot, dual token resolver, live/duration filter, `503` proxy gate | `baoserver/core/config.py`, `baoserver/providers/media/ytlite.py`, `baoserver/main.py` | `S1.S11.S111`, `S2.S20` |
| `A4` Enforce Voice Turn Media Policy | Per-turn `enabled` & `member_access` check in `ytlite_tool` (`llm_direct`) & `nlu` with fail-closed spoken refusal | `baoserver/agent/ytlite_tool.py` (+ hook in `llm_direct.py`), `baoserver/edge/nlu.py` | `S2.S20`, `S2.S21`, `S2.S29` |
| `A5` Run Probes, Telemetry & Queues | Rate-limited search/`HEAD` probe, latency/error counters, active device queue list & clear | `baoserver/core/media_queue.py`, `baoserver/portal/runtime.py` | `S1.S11.S112`, `S3` |

### Open Design Decisions (`DD-1`..`DD-3` — Require `pkcs12` Sign-Off Before Implementation)

- **DD-1 (Open — `pkcs12` Sign-Off): Default `member_access` Policy (`"owner_only"` vs `"all_users"`)**
  - *Context*: Invited `member` accounts have `host_quota_entitled = 0` (D-13 BYOK isolation for LLM/TTS), while `ytlite` runs on owner's LAN host CT 105 (`192.168.50.41:1214`).
  - *Options*:
    1. **`"owner_only"` (Recommended)**: Only speakers owned by `users.role == "owner"` (or `legacy_mode == 1` in Phase 1) may use `ytlite` search/playback by default; `member` accounts receive fail-closed spoken notice unless owner explicitly enables `"all_users"` in `/portal/ytlite`.
    2. **`"all_users"`**: Any bound household speaker (including `member` accounts like `Raw`) can stream `ytlite` once `ytlite.enabled = true`.
  - *Impact*: Runtime UI lets owner switch between both values anytime; DD-1 selects the out-of-the-box default when `ytlite_settings` has no explicit override.

- **DD-2 (Open — `pkcs12` Sign-Off): Admin API Route Naming (`/api/portal/admin/ytlite/*` vs `/api/portal/ytlite/*`)**
  - *Context*: Existing owner-only endpoints in `baoserver/portal/web_app.py:729` live under `/api/portal/admin/*` (e.g., `/api/portal/admin/invites`). The control plane dispatch notes both `/api/portal/admin/ytlite/test` and `/api/portal/ytlite/probe`.
  - *Options*:
    1. **`/api/portal/admin/ytlite/*` canonical + `/api/portal/admin/ytlite/test` (`probe` alias) (Recommended)**: Matches existing `/api/portal/admin/invites` convention cleanly and groups all owner-only admin routes under `/api/portal/admin/*`.
    2. **`/api/portal/ytlite/*` canonical**: Shorter prefix (with `/api/portal/ytlite/probe` as primary probe URL).
  - *Impact*: Backend router & `app.js` tests bind identically once locked. Note both paths can share the same handler cleanly if desired, or pick one canonical prefix to keep surface minimal.

- **DD-3 (Open — `pkcs12` Sign-Off): Active Queue Behavior on Hot Kill-Switch & Default Probe Depth**
  - *Context*: When `enabled` switches `true -> false`, or when owner triggers a connection probe:
  - *Options*:
    1. **Queue behavior on kill-switch**: **(A — Recommended)** Keep in-memory queue metadata visible in Admin Queue Inspector while immediately returning HTTP `503` on `/ainirobot/yt/*.m4a`, hiding `play_audio_program`, and blocking `auto_next`/nav (`clear` remains explicit or opt-in toggle); vs **(B)** Automatically wipe `MediaQueueManager.clear_all()` whenever `enabled` transitions to `false`.
    2. **Probe depth**: **(A — Recommended)** Search `GET /api/audio/search` plus optional `check_stream: true` toggle executing `HEAD /api/audio/{videoId}` (`itag 140` header/content-length check) on first non-live hit; vs **(B)** Search-only without `HEAD`.

### Locked Architecture Decisions (`DD-4`..`DD-7`)

- **DD-4: Owner-Only RBAC & Zero-`innerHTML` Frontend (`A1`)**
  - `_PROTECTED_HTML_PATHS` adds `"/portal/ytlite"`. `_render_shell(..., role=ctx.role)` adds `("ytlite", "/portal/ytlite", "ytlite 媒體")` to topbar links ONLY when `role == "owner"`.
  - `_require_owner(ctx)` verifies `ctx.role == "owner"` else raises `PortalForbiddenError("PORTAL_OWNER_REQUIRED", ...)` (HTTP `403`), applied on both `GET /portal/ytlite` and every admin API route before reading config/telemetry.
  - All API mutations enforce existing `verify_csrf(ctx, headers)` + JSON `Content-Type: application/json`. Probe endpoint uses dedicated `ytlite_probe_limiter` (default `10 / 60s`, configurable `1..60 rpm` via runtime `probe_rate_limit_rpm` or bounded sliding window).
  - Frontend `initYtlitePage()` in dedicated ES module `baoserver/portal/static/ytlite.js` (registered in `web_app.py` `_ALLOWED_STATIC` and initialized from `app.js`) uses strictly `document.createElement` and `.textContent` — zero `innerHTML`/`insertAdjacentHTML`. All route handlers live in `baoserver/portal/ytlite_routes.py` cleanly keeping `web_app.py` and `app.js` free of monolith growth (`MONOLITH_CEILING_EXCEEDED`).

- **DD-5: Layered Precedence, Validation & Token Security (`A2`)**
  - Schema `v4 -> v5` in `baoserver/portal/db.py` creates `ytlite_settings` (single-row keyed by `settings_key = 'default'`) and `ytlite_audit_log`.
  - Precedence rules:
    1. Baseline defaults from `YtliteConfig` in `baoserver/core/config.py` (parsed from `[ytlite]` in `baoserver.toml`).
    2. Sparse JSON overrides in `ytlite_settings.config_json` applied selectively on top of TOML baseline (`portal_overrides` tracking which keys are overridden vs inherited).
    3. `DELETE /api/portal/admin/ytlite/config` (or `"reset_to_toml": true`) clears SQLite overrides and reverts `token_mode` to `"file"`, restoring exact `baoserver.toml [ytlite]` state.
  - URL validation reuses `_is_blocked_metadata_host` from `baoserver/portal/crypto.py`: permits LAN IPs (`192.168.50.41`, `192.168.50.12`) and valid HTTP/HTTPS URLs; rejects metadata endpoints (`169.254.169.254`, `fd00:ec2::254`, `metadata.google.internal`, `metadata.goog`), link-local IPv4, non-HTTP schemes, and embedded `user:pass@`.
  - Token handling:
    - `token_mode = "file"`: calls `check_secret_file(cfg.ytlite.token_file, required=False)` on status view (reports `file_exists`, `file_mode_ok`, `token_masked` derived safely without revealing plaintext; when missing/invalid and `enabled=true`, prevents activating broken file token unless valid).
    - `token_mode = "portal_encrypted"`: encrypts new single-line token (`8..512` chars, no `\r`/`\n`) via `ByokCrypto.encrypt_secret(user_id="system", provider_id="ytlite_token", plaintext=tok)` -> `AAD = b"system:ytlite_token"`, storing `nonce_b64`, `ciphertext_b64`, `token_masked = mask_api_key(tok)`.

- **DD-6: Thread-Safe Hot-Reload Coordinator & Legacy Preservation (`A3`, `A4`, `A5`)**
  - Introduce `YtliteRuntimeCoordinator` (or `PortalRuntime.ytlite_coordinator` integrated into `YtliteClient` + `MediaQueueManager`):
    - Holds immutable `EffectiveYtliteConfig` snapshot + `YtliteClient` instance + `MediaQueueManager` reference under `threading.RLock()`.
    - Even if `[ytlite].enabled = false` in `baoserver.toml` at startup, `main.py` allocates `MediaQueueManager` lazily or always attaches the coordinator when `[portal].enabled = true`, so flipping `enabled = true` in `/portal/ytlite` immediately activates `/ainirobot/yt/<token>.m4a`, `llm_direct.py`, and `nlu.py` with zero daemon restart!
    - When `portal_runtime is None` (`[portal].enabled = false`), `main.py`, `llm_direct.py`, `nlu.py`, and `YtliteClient` follow the exact existing static `cfg.ytlite` path (100% legacy compatibility).
  - `DirectGeminiAgent` keeps optional `ytlite_policy_fn: Callable[[TurnRequest], tuple[bool, bool, str]] | None` (returning `(enabled, access_allowed, refusal_text)`) and `ytlite_client_getter` so `_vertex_function_declarations`, `_build_system_prompt`, and `_execute_play_audio_program` read live state per turn without breaking direct unit test constructors (`test_ytlite_media.py`).
  - `nlu.py` checks coordinator state before `MEDIA_QUEUE.next_track` / `prev_track` / `auto_next`: if disabled or `member_access` denies `eff_device_id`, `auto_next` returns silent `end_session` and explicit nav turns return localized refusal `"抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。"`.

- **DD-7: Phased Delivery Plan**
  - **Phase 1 — DB Schema `v5`, Config Extensions & Encrypted Admin Store (`A2`)**: `config.py` optional defaults, `db.py` `v5` migration, `ytlite_admin.py` layered store + SSRF/bounds + `ByokCrypto` token handling + audit log.
  - **Phase 2 — Thread-Safe Hot-Reload Runtime, Client Filters & Queue Inspector (`A3`, `A4`, `A5`)**: `YtliteClient` reload/filter/dual-token support, `MediaQueueManager` list/clear/TTL/stats, `YtliteRuntimeCoordinator` telemetry & probe execution, `main.py` / `llm_direct.py` / `nlu.py` runtime gating.
  - **Phase 3 — Owner-Only Portal UI, RBAC Routes & Regression Suite (`A1`)**: `ytlite_routes.py` + minimal delegation in `web_app.py` (`/portal/ytlite` + `/api/portal/admin/ytlite/*` + owner-gated topbar nav), `static/ytlite.js` / `style.css` (`?v=5`), comprehensive `baoserver/tests/test_portal_ytlite_control.py` + `leak_guard.py` + full test suite.

## Risks / Trade-offs

- **Booting with `[ytlite].enabled = false` and enabling at runtime in Portal**: Previously `MediaQueueManager` was only constructed at boot when `cfg.ytlite.enabled` was true (`main.py:245-252`). *Mitigation*: When `cfg.portal.enabled = true`, `main.py` always constructs `MediaQueueManager` + `YtliteRuntimeCoordinator` (inactive if `enabled=false`), gated dynamically by `coordinator.is_enabled()`, while `cfg.portal.enabled = false` preserves exact `None` boot behavior.
- **Probe abuse / upstream CT 105 overload or token leakage in errors**: *Mitigation*: Sliding-window rate limit (`ytlite_probe_limiter`, default `10/min`), bounded `timeout_s <= 30s`, max probe response read `2 MiB`, and mandatory `_scrub_secret` on all exception/status strings before HTTP response or audit persistence.
- **Master key absent when `token_mode == "portal_encrypted"`**: *Mitigation*: Fail closed with `500 SECRET_MASTER_KEY_UNSAFE` when saving encrypted token without valid `portal-master.key`, while still allowing `token_mode == "file"` and non-secret parameter updates if key is not configured in minimal dev environments.

## Critical Files

- `plans/baoserver_ytlite-control/idef0.json` (+ `idef0.A0.svg`) — SSOT functional decomposition (`A1..A5`) and module anchors.
- `plans/baoserver_ytlite-control/grafcet.json` (+ `grafcet*.svg`) — Hierarchical state machine (`S0`, `S1`, `S1.S11`, `S2`).
- `baoserver/core/config.py` — `YtliteConfig` defaults & TOML loader (`lines 290-298, 592-614, 640-642`).
- `baoserver/providers/media/ytlite.py` — `YtliteClient`, `_scrub_secret`, `search()`, `open_audio_stream()`.
- `baoserver/core/media_queue.py` — `MediaQueueManager` queue/token map & `RLock`.
- `baoserver/main.py` — `ytlite_media_proxy` (`lines 55-107`) & startup wiring (`lines 240-322`).
- `baoserver/agent/llm_direct.py` — `DirectGeminiAgent` `play_audio_program` declaration & execution (`lines 691-816`).
- `baoserver/edge/nlu.py` — `dispatch_turn` queue navigation & `auto_next` handlers (`lines 212-340`).
- `baoserver/portal/db.py`, `crypto.py`, `runtime.py`, `web_app.py`, `static/app.js`, `static/style.css` — Portal DB `v5`, AES-GCM cipher, RBAC routes & frontend.
