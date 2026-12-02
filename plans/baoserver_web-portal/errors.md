# Errors: baoserver_web-portal

## Outcome Codomain

Every functional module (`A1..A6`) declares the complete outcome codomain it can leave behind (`ok`, `failed`, `not-run`, `empty`, `indeterminate`) and names the concrete emission site. In-progress states carry monotonic UTC freshness timestamps.

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| A1 Web Auth & Sessions | `authenticated` | ok | Password/cookie verified and CSRF bound to tenant `user_id` | `baoserver/portal/sessions.py:require_session` |
| A1 Web Auth & Sessions | `auth_rejected` | failed | Invalid password, expired/missing session, CSRF mismatch, or rate limit | `baoserver/portal/auth.py:AuthService.login` |
| A1 Web Auth & Sessions | `public_route_skipped` | not-run | Unauthenticated route (`/portal/login`, `/healthz`) bypassed session gate | `baoserver/portal/web_app.py:PortalRouter` |
| A1 Web Auth & Sessions | n/a (auth returns user identity or failure) | empty | An authentication check cannot succeed with zero identity | n/a (binary auth invariant) |
| A1 Web Auth & Sessions | n/a (synchronous verification) | indeterminate | Local hash + DB lookup always terminates deterministically | n/a (deterministic check) |
| A2 Voice Pairing | `bound` | ok | Atomic `user_id <-> devid` binding committed | `baoserver/portal/pairing.py:claim_device_code` |
| A2 Voice Pairing | `pair_rejected` | failed | Code expired, wrong code, attempt cap (`>=5`), or `PAIR_DEVICE_ALREADY_OWNED` | `baoserver/portal/pairing.py:claim_device_code` |
| A2 Voice Pairing | `already_bound_noop` | not-run | Incoming voice turn already had resolved `owner_user_id` | `baoserver/portal/devices.py:DeviceRegistry.resolve` |
| A2 Voice Pairing | `unbound_device_list` | empty | Logged-in user owns zero paired speakers yet (`[]`) | `baoserver/portal/devices.py:DeviceRegistry.list_for_user` |
| A2 Voice Pairing | `code_pending` (expires `expires_at`) | indeterminate | 6-digit TTS code spoken and awaiting Web claim within 300s TTL | `baoserver/portal/pairing.py:issue_voice_code` |
| A3 Settings, BYOK & Quota | `policy_resolved` | ok | Effective settings & decrypted BYOK (or authorized host quota) loaded | `baoserver/portal/quota.py:resolve_provider_credentials` |
| A3 Settings, BYOK & Quota | `quota_or_crypto_denied` | failed | `QUOTA_BYOK_REQUIRED` (D-13 block), bad master key mode, or GCM tag failure | `baoserver/portal/quota.py:QuotaGuard` |
| A3 Settings, BYOK & Quota | `rules_shortcut_no_llm` | not-run | Deterministic local rule handled turn without needing LLM credentials | `baoserver/edge/nlu.py:dispatch_turn` |
| A3 Settings, BYOK & Quota | `default_policy` | empty | New device has no custom overrides yet; defaults applied cleanly | `baoserver/portal/settings.py:SettingsStore.resolve_effective` |
| A3 Settings, BYOK & Quota | n/a (fail-closed quota invariant) | indeterminate | Credential resolution never returns ambiguous/half-entitled state | n/a (D-13 fail-closed) |
| A4 History & Telemetry | `persisted` | ok | Turn row committed in SQLite WAL or history query served | `baoserver/portal/history.py:HistoryStore.record_turn` |
| A4 History & Telemetry | `db_error` | failed | SQLite write failure, constraint violation, or tenant IDOR violation | `baoserver/portal/db.py:PortalDatabase` |
| A4 History & Telemetry | `opt_out_skipped` | not-run | `save_history=false` skipped text persistence intentionally | `baoserver/portal/history.py:HistoryStore.record_turn` |
| A4 History & Telemetry | `zero_history_rows` | empty | Search/filter query matched zero turns (`[]`) | `baoserver/portal/history.py:HistoryStore.search` |
| A4 History & Telemetry | n/a (synchronous WAL commit) | indeterminate | SQLite transactions complete or roll back synchronously | n/a (ACID WAL transaction) |
| A5 Zero-ADB Companion Control | `acked` | ok | Speaker executed command frame (`tts_push`, `alarm_fire`, `volume_set`) and ACKed | `baoserver/control/ws_hub.py:dispatch_remote_command` |
| A5 Zero-ADB Companion Control | `offline_or_timeout` | failed | Speaker WSS disconnected or ACK deadline exceeded (`CONTROL_DEVICE_OFFLINE`) | `baoserver/control/ws_hub.py:dispatch_remote_command` |
| A5 Zero-ADB Companion Control | `alarm_disarmed` | not-run | Cancelled/disabled alarm skipped by `AlarmScheduler` | `baoserver/control/alarms.py:AlarmScheduler` |
| A5 Zero-ADB Companion Control | `no_pending_commands` | empty | HTTP/2 long-poll window expired cleanly with zero queued commands | `baoserver/control/ws_hub.py:CompanionHub.poll` |
| A5 Zero-ADB Companion Control | `dispatched_awaiting_ack` (monotone `issued_at`) | indeterminate | Frame transmitted over WSS and awaiting speaker ACK | `baoserver/control/ws_hub.py:dispatch_remote_command` |
| A6 Onboarding Wizard | `provisioned` | ok | Golden backup + CA + hosts + iptables + Companion + `/policy` verified; ADB retired | `onboarding/wizard/provision.py:provision_speaker` |
| A6 Onboarding Wizard | `rolled_back` | failed | Preflight or post-write verification failed; speaker restored to golden backup | `onboarding/wizard/provision.py:provision_speaker` |
| A6 Onboarding Wizard | `already_provisioned` | not-run | Target speaker already passes CA/hosts/Companion verification | `onboarding/wizard/provision.py:provision_speaker` |
| A6 Onboarding Wizard | `no_lan_speakers_found` | empty | Subnet `:9876` discovery found zero compatible speakers | `onboarding/wizard/discover.py:discover_speakers` |
| A6 Onboarding Wizard | `reboot_wait` (monotone `started_at`) | indeterminate | Waiting up to 90s for speaker post-provision boot check | `onboarding/wizard/provision.py:provision_speaker` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `PORTAL_AUTH_INVALID` | Wrong username/password on `/api/portal/login` | HTTP `401 Unauthorized` | Re-enter credentials; wait for lockout window if `429` |
| `PORTAL_RATE_LIMITED` | Exceeded login (`5/5m`) or pairing (`10/15m`) attempt threshold | HTTP `429 Too Many Requests` + `Retry-After` | Retry after `Retry-After` seconds |
| `PORTAL_CSRF_INVALID` | Missing or mismatched `X-CSRF-Token` on mutation endpoint | HTTP `403 Forbidden` | Reload `/api/portal/me` to refresh session CSRF token and retry |
| `PORTAL_TENANT_FORBIDDEN` | Authenticated user accesses `devid` or `turn_id` owned by another `user_id` | HTTP `403 Forbidden` | Access only user-owned devices; check active session |
| `PAIR_CODE_EXPIRED` | Submitted 6-digit code past `300s` TTL | HTTP `410 Gone` | Ask speaker `"配對"` again to speak a fresh 6-digit code |
| `PAIR_ATTEMPTS_EXCEEDED` | `>= 5` failed claims against an active pairing challenge | HTTP `429 Too Many Requests` | Issue a new voice pairing code on the speaker |
| `PAIR_DEVICE_ALREADY_OWNED` | Attempting to claim `devid` with active `owner_user_id != null` | HTTP `409 Conflict` | Existing owner must unbind device in Portal UI (or run physical Revival reset) |
| `QUOTA_BYOK_REQUIRED` | Non-host tenant turn lacks valid encrypted BYOK key (`D-13` block) | HTTP `402` / spoken TTS guidance | Configure Gemini/OpenAI BYOK API key in Portal Settings |
| `SECRET_MASTER_KEY_UNSAFE` | `/etc/baoserver/portal-master.key` missing or world-accessible (`check_secret_file`) | Startup abort (exit non-zero) | Fix permissions to `0640 root:baoserver` and restart service |
| `CONTROL_DEVICE_OFFLINE` | Web push TTS or remote command sent while `bao-companion` is disconnected | HTTP `503 Service Unavailable` | Verify speaker Wi-Fi power/IPv4-only health; queued alarms wait until reconnect |
| `CONTROL_ACK_TIMEOUT` | Speaker did not acknowledge frame within deadline (`5000 ms`) | HTTP `504 Gateway Timeout` | Inspect `telemetry` heartbeat and retry command |
| `WIZARD_ADB_UNREACHABLE` | Factory speaker `:9876` not found or refused connection on home LAN | Wizard CLI/UI error | Confirm speaker joined same 2.4 GHz Wi-Fi and retry discovery |
| `WIZARD_VERIFY_FAILED` | Post-provision `/policy` or Companion TLS probe failed | Auto-rollback (`rolled_back`) | Wizard restores golden backup automatically; inspect `ProvisionReceipt` |
