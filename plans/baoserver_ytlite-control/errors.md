# Errors: baoserver/ytlite-control

## Outcome Codomain

Every functional module (`A1..A5`) declares the complete outcome codomain it can emit (`ok`, `failed`, `not-run`, `empty`, `indeterminate`) and names its emission site. Indeterminate in-progress states carry monotonic UTC freshness timestamps.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| A1 Enforce Owner RBAC & Admin UI | `admin_served` | ok | Owner session + CSRF verified; `/portal/ytlite` or admin JSON returned | `baoserver/portal/web_app.py:PortalRouter._handle_ytlite_admin` |
| A1 Enforce Owner RBAC & Admin UI | `rbac_or_csrf_denied` | failed | Non-owner (`PORTAL_OWNER_REQUIRED` 403), bad CSRF, unauthenticated (401), or probe 429 | `baoserver/portal/web_app.py:PortalRouter._require_owner` |
| A1 Enforce Owner RBAC & Admin UI | `portal_disabled_skipped` | not-run | `[portal].enabled = false` bypasses PortalRouter HTTP server entirely | `baoserver/main.py:main` |
| A1 Enforce Owner RBAC & Admin UI | `nav_hidden_for_member` | empty | Topbar nav omits `ytlite 媒體` link for `member` role (`[]` admin items) | `baoserver/portal/web_app.py:_render_shell` |
| A1 Enforce Owner RBAC & Admin UI | n/a (synchronous RBAC + CSRF gate) | indeterminate | Auth & role evaluation resolves synchronously per HTTP request | n/a (deterministic RBAC check) |
| A2 Manage Config & Encrypted Token | `config_committed` | ok | Validated overrides / AES-256-GCM token persisted in SQLite v5 + audit row written | `baoserver/portal/ytlite_admin.py:YtliteSettingsStore.update` |
| A2 Manage Config & Encrypted Token | `validation_or_crypto_error` | failed | SSRF metadata host blocked, range error (`PORTAL_INVALID_INPUT`), or `SECRET_MASTER_KEY_UNSAFE` | `baoserver/portal/ytlite_admin.py:validate_ytlite_config` |
| A2 Manage Config & Encrypted Token | `toml_defaults_retained` | not-run | No SQLite overrides present; TOML baseline values inherited unchanged | `baoserver/portal/ytlite_admin.py:YtliteSettingsStore.resolve` |
| A2 Manage Config & Encrypted Token | `empty_audit_history` | empty | Zero `ytlite_audit_log` entries recorded yet (`[]`) | `baoserver/portal/ytlite_admin.py:YtliteSettingsStore.list_audit` |
| A2 Manage Config & Encrypted Token | n/a (ACID WAL transaction) | indeterminate | Single SQLite transaction commits or rolls back synchronously | n/a (ACID SQLite WAL) |
| A3 Reload Runtime Client & Proxy | `snapshot_active` | ok | `EffectiveYtliteConfig` & stream proxy serving 200/206 `audio/mp4` streams | `baoserver/providers/media/ytlite.py:YtliteClient` & `baoserver/main.py:ytlite_media_proxy` |
| A3 Reload Runtime Client & Proxy | `upstream_or_config_failed` | failed | Upstream timeout/4xx/5xx, bad token file permission (`503`), or kill-switch disabled (`503`) | `baoserver/providers/media/ytlite.py:YtliteClient` & `baoserver/main.py:ytlite_media_proxy` |
| A3 Reload Runtime Client & Proxy | `legacy_static_mode` | not-run | Coordinator inactive when `[portal].enabled = false`; legacy boot-time `cfg.ytlite` used | `baoserver/main.py:main` |
| A3 Reload Runtime Client & Proxy | `filtered_zero_tracks` | empty | Upstream search returned 0 playable hits after `skip_live` & duration bounds | `baoserver/providers/media/ytlite.py:YtliteClient.search` |
| A3 Reload Runtime Client & Proxy | n/a (atomic RLock swap) | indeterminate | Snapshot swap runs synchronously under `threading.RLock()` | n/a (atomic pointer swap) |
| A4 Enforce Voice Turn Media Policy | `playback_dispatched` | ok | Owner/permitted speaker played search hit, queued nav track, or `auto_next` | `baoserver/agent/llm_direct.py:DirectGeminiAgent._execute_play_audio_program` |
| A4 Enforce Voice Turn Media Policy | `policy_refused` | failed | Runtime disabled or `member_access='owner_only'` denied `member` speaker (`0` upstream calls) | `baoserver/agent/llm_direct.py` & `baoserver/edge/nlu.py` |
| A4 Enforce Voice Turn Media Policy | `non_media_turn_skipped` | not-run | Turn did not invoke `play_audio_program`, nav phrases, or `auto_next` | `baoserver/edge/nlu.py:dispatch_turn` |
| A4 Enforce Voice Turn Media Policy | `queue_boundary_empty` | empty | `下一首`/`上一首` reached end/start of queue or `auto_next` had no next track | `baoserver/edge/nlu.py:_queue_nav_reply` |
| A4 Enforce Voice Turn Media Policy | n/a (turn-local decision) | indeterminate | Policy checks evaluate deterministically at turn entry | n/a (per-turn evaluation) |
| A5 Run Probes, Telemetry & Queues | `probe_or_clear_ok` | ok | Live probe completed or device/global queues cleared with sanitized telemetry updated | `baoserver/portal/runtime.py:YtliteControlFacade` |
| A5 Run Probes, Telemetry & Queues | `probe_failed` | failed | Upstream unreachable/timeout/auth failure (secrets scrubbed) or probe rate-limited (`429`) | `baoserver/portal/runtime.py:YtliteControlFacade.probe` |
| A5 Run Probes, Telemetry & Queues | `stream_head_skipped` | not-run | Probe ran search-only (`check_stream=false` or 0 non-live tracks returned) | `baoserver/portal/runtime.py:YtliteControlFacade.probe` |
| A5 Run Probes, Telemetry & Queues | `no_active_queues` | empty | Zero active device queues or zero live M4A tokens (`queues=[]`) | `baoserver/core/media_queue.py:MediaQueueManager.list_queues` |
| A5 Run Probes, Telemetry & Queues | `probe_in_flight` (monotone `started_at`) | indeterminate | Search/`HEAD` probe request awaiting CT 105 response up to `timeout_s` | `baoserver/portal/runtime.py:YtliteControlFacade.probe` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PORTAL_OWNER_REQUIRED` | Non-owner (`member`) requests `/portal/ytlite` or `/api/portal/admin/ytlite/*` | HTTP `403 Forbidden` | Sign in with an `owner` account; topbar link stays hidden for `member` |
| `PORTAL_CSRF_INVALID` | Missing or mismatched `X-CSRF-Token` on mutation endpoint | HTTP `403 Forbidden` | Reload `/portal/ytlite` to refresh session CSRF token |
| `PORTAL_INVALID_INPUT` | Out-of-bounds parameter, invalid `member_access`, embedded URL creds, or SSRF metadata host | HTTP `400 Bad Request` | Fix offending field bounds or target URL (`169.254.169.254` / metadata hosts blocked) |
| `PORTAL_RATE_LIMITED` | Admin `POST .../test` probe exceeded sliding-window `probe_rate_limit_rpm` | HTTP `429 Too Many Requests` + `Retry-After` | Wait `Retry-After` seconds before re-probing CT 105 |
| `SECRET_MASTER_KEY_UNSAFE` | Saving or decrypting `portal_encrypted` token while `/etc/baoserver/portal-master.key` is missing or unsafe | HTTP `500 Internal Server Error` | Provision `0640 root:baoserver` master key or revert `token_mode` to `file` |
| `YTLITE_DISABLED` (`503`) | `/ainirobot/yt/<tok>.m4a` or tool executed while runtime `enabled=false` | HTTP `503` / spoken notice | Toggle `ytlite` back `enabled=true` in `/portal/ytlite` |
| `YTLITE_MEMBER_DENIED` | Bound `member` speaker calls `ytlite` while `member_access='owner_only'` | Spoken refusal (`抱歉，此音箱目前未開放媒體串流功能...`) | Owner switches `member_access` to `all_users` in `/portal/ytlite` if intended |
| `YTLITE_PROBE_UPSTREAM_ERROR` | CT 105 returns 401/5xx/timeout/invalid JSON during admin probe (secret scrubbed) | HTTP `502`/`504` diagnostic payload (inside `200` test report or typed error) | Verify CT 105 `:1214` reachability and token match between `/etc/baoserver/ytlite.token` and CT 105 |
