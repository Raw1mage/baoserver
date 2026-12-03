# Spec: baoserver/ytlite-control

## Purpose

Define verifiable functional, security, multi-tenant, hot-reload, observability, and backward-compatibility requirements for the `baoserver` Web Portal `ytlite` External Media Integration Control Plane (`idef0.json` `A1..A5`, `grafcet.json` `S0..S2`).

## Requirements

### Requirement: Owner-Only Access Control & Role Separation (`A1`)

Only users whose verified `users.role == "owner"` may view `/portal/ytlite`, see the topbar `ytlite 媒體` navigation link, or invoke any `/api/portal/admin/ytlite/*` API endpoint.

#### Scenario: Member Role Denied Fail-Closed
- **WHEN** an authenticated `member` account requests `GET /portal/ytlite` or any `/api/portal/admin/ytlite/*` route
- **THEN** `_render_shell` omits the `ytlite 媒體` link from navigation for `member`, and every `/portal/ytlite` / `/api/portal/admin/ytlite/*` endpoint returns HTTP `403` with error code `PORTAL_OWNER_REQUIRED` and zero configuration/token disclosure.

#### Scenario: CSRF & CSP Strict Enforcement
- **WHEN** a state-changing request (`PUT`, `PATCH`, `POST`, `DELETE`) hits `/api/portal/admin/ytlite/*` without a valid session cookie or matching `X-CSRF-Token` header
- **THEN** the server rejects the request with `401 PORTAL_AUTH_INVALID` or `403 PORTAL_CSRF_INVALID` before reading/modifying SQLite or invoking `ytlite` upstream.
- **AND** `/portal/ytlite` HTML and client JS (`app.js`) comply with `_CSP_HEADER` (`script-src 'self'`, zero inline `<script>`, zero `innerHTML`/`outerHTML`).

### Requirement: Layered Configuration Precedence & Bounds Validation (`A2`)

Effective `ytlite` runtime configuration SHALL merge `baoserver.toml [ytlite]` defaults with persisted SQLite overrides (`ytlite_settings` in schema `v5`) and reject out-of-range or SSRF-unsafe URLs before persistence.

#### Scenario: Metadata-Host SSRF Blocked While LAN HTTP Allowed
- **WHEN** an `owner` submits `base_url` or `public_base_url`
- **THEN** valid `http://` or `https://` LAN addresses (e.g., `http://192.168.50.41:1214`, `http://192.168.50.12`) are accepted, whereas embedded credentials (`user:pass@`), non-HTTP schemes, or metadata hosts (`169.254.169.254`, `metadata.google.internal`, link-local IPv4) fail with HTTP `400 PORTAL_INVALID_INPUT`.

#### Scenario: Strict Parameter Bounds Enforced
- **WHEN** an `owner` updates tunable runtime parameters
- **THEN** validation enforces: `timeout_s` in `[2.0, 30.0]`, `search_limit` integer in `[1, 20]`, `queue_ttl_s` integer in `[300, 86400]`, `min_duration_s` & `max_duration_s` integers in `[0, 86400]` with `min_duration_s <= max_duration_s` whenever `max_duration_s > 0`, `member_access` in `{"owner_only", "all_users"}`, and `probe_rate_limit_rpm` in `[1, 60]`.

#### Scenario: Backward Compatibility Without Portal
- **WHEN** `[portal].enabled = false` or `ytlite_settings` contains no overrides
- **THEN** `baoserver` behaves identically to pre-control-plane commit `5da4d21` using `baoserver.toml [ytlite]` values and passes all existing `test_ytlite_media.py` tests unchanged.

### Requirement: Service Bearer Token Encryption & Non-Disclosure (`A2`, `A3`)

Service Bearer tokens supporting CT 105 `ytlite` authentication SHALL support `file` mode (`token_file`) and `portal_encrypted` mode (AES-256-GCM via `ByokCrypto`), and SHALL never be returned in plaintext, logged, or exposed in error messages.

#### Scenario: Encrypted Override & Revert to File Mode
- **WHEN** an `owner` saves a Portal override Bearer token
- **THEN** `ByokCrypto` encrypts the token with `/etc/baoserver/portal-master.key` using `AAD = b"system:ytlite_token"`, stores `(nonce_b64, ciphertext_b64, token_masked)` in `ytlite_settings`, sets `token_mode = "portal_encrypted"`, and returns only `token_masked` (never plaintext); choosing revert-to-file clears ciphertext/nonce and restores `token_mode = "file"` reading `token_file`.
- **AND** if `portal.master_key_file` is absent or unsafe when attempting `portal_encrypted`, the server fails closed with HTTP `500 SECRET_MASTER_KEY_UNSAFE`.

#### Scenario: Secret Redaction on Upstream Errors
- **WHEN** `YtliteClient` or admin probe encounters HTTP 4xx/5xx, socket errors, or upstream detail text
- **THEN** `_scrub_secret` / `redact_secret` replaces any active file or encrypted token with `<REDACTED>` before returning JSON, logging JSONL, or writing `ytlite_audit_log`.

### Requirement: Atomic Hot-Reload Kill Switch & Runtime Filtering (`A3`, `A4`)

Configuration updates saved via the Portal SHALL apply atomically in-process to `YtliteClient`, `MediaQueueManager`, `/ainirobot/yt/<token>.m4a`, `llm_direct.py`, and `nlu.py` without restarting `baoserver.service`.

#### Scenario: Instant Runtime Disable & Proxy 503 Gate
- **WHEN** an `owner` toggles `enabled = false` in `/portal/ytlite`
- **THEN** subsequent voice turns immediately omit `play_audio_program` from LLM tool declarations & prompt instructions, refuse `下一首`/`上一首`/`auto_next` callbacks cleanly, and `/ainirobot/yt/<token>.m4a` returns HTTP `503` (`ytlite media proxy disabled`) without restarting `baoserver.service`.

#### Scenario: Live & Duration Filtering Applied on Search
- **WHEN** `YtliteClient.search(query)` executes under effective runtime config (`skip_live`, `min_duration_s`, `max_duration_s`)
- **THEN** live entries (`liveNow=true`) are skipped when `skip_live=true` (raising `live_only` if no playable entries remain), and tracks outside `[min_duration_s, max_duration_s]` are filtered out before queueing.

### Requirement: Multi-Tenant Voice Access Enforcement (`A4`)

When `member_access == "owner_only"`, speakers owned by `member` accounts or unbound public devices SHALL be denied `ytlite` voice playback fail-closed with zero upstream `ytlite` network requests.

#### Scenario: Member Speaker Denied Under owner_only Policy
- **WHEN** a speaker bound to a `member` user (`users.role == "member"`) requests audio playback or triggers queue navigation / `auto_next` while `member_access == "owner_only"`
- **THEN** `play_audio_program` is withheld (or if triggered via nav/fallback speaks `"抱歉，此音箱目前未開放媒體串流功能，請聯絡管理員。"`) and `YtliteClient.search` / `open_audio_stream` executes `0` upstream HTTP calls.

#### Scenario: Member Speaker Permitted Under all_users Policy
- **WHEN** `enabled == true` and `member_access == "all_users"`
- **THEN** speakers owned by `member` accounts can invoke `play_audio_program` and queue navigation subject to normal BYOK LLM/TTS quota (`QuotaGuard` D-13 remains strictly independent and enforced).

### Requirement: Live Probe, Telemetry & Active Queue Management (`A5`)

The Portal SHALL provide rate-limited live probe diagnostics, thread-safe runtime telemetry snapshots, per-device queue inspection, and safe queue clearing.

#### Scenario: Rate-Limited Search & Optional itag-140 HEAD Probe
- **WHEN** an `owner` triggers `POST /api/portal/admin/ytlite/test` (within sliding-window limit) with optional `{query, check_stream}`
- **THEN** the coordinator resolves the active token (file or encrypted override), performs a search against `base_url` (and optional `HEAD /api/audio/{videoId}` on the first non-live hit), and returns HTTP status, latency `ms`, result count, top-3 sanitized track summaries (`video_id`, `title`, `author`, `length_seconds`, `live_now`), stream headers if probed, and redacted error info.

#### Scenario: Queue Snapshot & Per-Device / Global Clear
- **WHEN** an `owner` inspects or clears active queues (`GET /api/portal/admin/ytlite/queues`, `POST /api/portal/admin/ytlite/queues/{devid}/clear`, `POST /api/portal/admin/ytlite/queues/clear`)
- **THEN** active device queues report `{devid, owner_username, track_count, current_index, current_title, tracks[], remaining_ttl_s}`, and clearing deletes queue entries + associated tokens atomically while recording an audit row in `ytlite_audit_log`.

## Acceptance Checks

- **Schema & Compatibility**: SQLite migration `v4 -> v5` runs idempotently on existing Phase 2/v4 DBs (`portal.db`) preserving all tables and data; `baoserver/tests/test_ytlite_media.py` passes with `[portal].enabled = false` and `true`.
- **RBAC & Security**: `member` HTTP requests to `/portal/ytlite` and `/api/portal/admin/ytlite/*` fail with `403 PORTAL_OWNER_REQUIRED`; CSRF missing returns `403 PORTAL_CSRF_INVALID`; no `innerHTML` in `app.js`; zero Bearer token strings appear in HTTP responses, logs, or audit entries; SSRF metadata hosts return `400`.
- **Hot-Reload & Policy**: Toggling `enabled`, changing `search_limit`/`queue_ttl_s`/`member_access`, or updating an encrypted token takes effect immediately on the next voice turn and `/ainirobot/yt/*.m4a` request without restarting `baoserver.service`.
- **Leak & Gate Verification**: `python3 scripts/replica/leak_guard.py` reports 0 hits; `plan-validate.ts --placeholders block` and `specbase_diagram_validate` pass with 0 errors and 0 warnings.
