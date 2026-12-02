# Spec: baoserver_web-portal

## Purpose

Provide a multi-tenant, security-hardened Web management portal, zero-ADB 6-digit voice pairing mechanism, encrypted BYOK runtime isolation (preserving D-13), persistent SQLite conversation history with privacy controls, outbound NAT-traversing speaker control, and one-time client-home Revival onboarding so `baoserver` can operate both privately on CT 510 and publicly across arbitrary household networks without ongoing ADB access.

## Requirements

### Requirement: Tenant-Isolated Authentication and Session Security

The portal SHALL authenticate users with memory-hard password hashes (Argon2id preferred; stdlib `hashlib.scrypt` acceptable fallback when C-extension policy prohibits `argon2-cffi`), issue opaque server-backed `HttpOnly`, `SameSite=Lax`, `Secure` session cookies, validate CSRF tokens on every state-changing request, rate-limit authentication attempts, and scope every device/settings/history/control query by the authenticated `user_id` unless the caller holds explicit `owner` admin scope on host-owned diagnostics.

#### Scenario: Cross-tenant IDOR attempt on device settings or history

- **WHEN** authenticated User B submits `GET /api/portal/devices/{devid_of_A}/history` or `PATCH /api/portal/devices/{devid_of_A}/settings`
- **THEN** the portal SHALL reject the request with HTTP `403 Forbidden` (`PORTAL_TENANT_FORBIDDEN`), return zero rows/fields belonging to User A, and record an audit event.

#### Scenario: Missing or mismatched CSRF token on mutation

- **WHEN** a browser session submits `POST /api/portal/pair/claim` or `DELETE /api/portal/history/{turn_id}` without a matching `X-CSRF-Token` header
- **THEN** the portal SHALL reject the request with HTTP `403 Forbidden` (`PORTAL_CSRF_INVALID`) and perform zero database writes.

### Requirement: Hardware Device Identity Extraction and Zero-ADB Voice Pairing

The speech edge (`h2asr`, `/intent/invoke`, and Companion handshake) SHALL extract the speaker hardware `devid` (falling back to configured `default_id` only in single-owner legacy compatibility mode on CT 510 LAN), and `PairingService` SHALL implement a 6-digit numeric voice pairing flow (`ttl_s = 300`, `max_attempts = 5`) that atomically binds `(user_id, devid)` while blocking unauthorized takeover of an already-bound active speaker.

#### Scenario: Unbound speaker voice pairing and Web claim

- **WHEN** an unbound speaker (`devid = "000000000000001"`) speaks `"配對"` (or triggers the post-onboarding pairing prompt), `PairingService` generates a CSPRNG 6-digit code hashed in SQLite (`expires_at = now + 300s`) and returns TTS audio reading the 6 digits aloud, and an authenticated Web user submits that code within 5 minutes and within 5 attempts
- **THEN** the server SHALL atomically bind `devid` to `user_id`, mark the pairing challenge consumed, emit a confirmation announcement/telemetry update, and immediately enable Web management for that speaker.

#### Scenario: Anti-hijack guard on already-owned speaker

- **WHEN** a speaker already bound to User A has an active owner record (`owner_user_id != null` and `unbind_required = true`) and User B attempts to claim it without User A unbinding or completing a verified physical factory/wizard reset challenge
- **THEN** `PairingService` SHALL reject the transfer with `PAIR_DEVICE_ALREADY_OWNED` and emit a security alert to User A's audit trail.

### Requirement: Per-Device Settings, Envelope-Encrypted BYOK Keys, and D-13 Quota Isolation

`SettingsStore` SHALL resolve effective runtime preferences (`tts_voice`, `tts_speed`, `system_prompt`, `default_county`, `llm_provider`, `tts_provider`, `save_history`) per `(user_id, devid)` without requiring TOML restarts, `SecretCipher` SHALL envelope-encrypt stored BYOK API keys with AES-256-GCM under a `0640` host master key, and `QuotaGuard` SHALL guarantee that public/multi-tenant users NEVER fall back to the host owner's `cmsgw` / `raw.example.com` quota (standing ruling D-13).

#### Scenario: Public tenant lacks BYOK key during voice turn

- **WHEN** a speaker owned by a non-host public tenant (`host_quota_entitled = false`) initiates an LLM or cloud TTS voice turn without a valid encrypted BYOK key configured for that tenant/device
- **THEN** `QuotaGuard` SHALL fail closed with `QUOTA_BYOK_REQUIRED`, NEVER dispatch to the host `cmsgw` (`pinned_account_id`), and instruct the speaker via localized TTS to configure a provider key in the Web portal.

### Requirement: Persistent Privacy-Aware Conversation History and Device Dashboard

`PortalDatabase` SHALL persist tenant-scoped conversation turns (transcript, reply text, `domain`/`intent`, sanitized `tool_calls_json`, per-stage `stt_ms`/`llm_ms`/`tts_ms`/`total_ms`) in SQLite WAL using parameterized SQL structured for future PostgreSQL migration, support keyword search, single-turn delete, and full device clear, and honor the per-device/per-user `"do not save history"` opt-out toggle before any turn row is inserted.

#### Scenario: History opt-out prevents transcript storage

- **WHEN** a speaker processes a voice turn while its resolved `EffectiveDevicePolicy.save_history` is `false`
- **THEN** `HistoryStore` SHALL NOT insert transcript or reply text into `turn_history`, updating only aggregate anonymous turn counters and device `last_turn_at` telemetry.

### Requirement: Layer A Outbound Zero-ADB Remote Control Channel

For arbitrary client homes behind consumer NAT, `bao-companion` running on the speaker SHALL establish an outbound TLS WebSocket (with HTTP/2 long-poll fallback) to `CompanionHub` authenticated by per-device credentials (`devid` + bearer/mTLS token), enabling Web-initiated push TTS announcements, remote volume/Bluetooth controls, persistent server-scheduled alarms/timers (`AlarmScheduler`), and liveness heartbeats without inbound router ports or ADB.

#### Scenario: Web push TTS announcement behind home NAT

- **WHEN** an authenticated owner clicks "發送廣播" in the portal for a speaker sitting behind residential CGNAT
- **THEN** `CompanionHub` verifies tenant ownership of `devid`, pushes a signed `tts_push` frame over the active outbound WSS session, and `bao-companion` synthesizes/fetches the Opus/audio stream and plays it on the speaker, returning an ACK telemetry frame within 3 seconds.

### Requirement: Layer B One-Time Revival Onboarding Wizard and Self-Hosted Policy Endpoint

To eliminate manual CLI ADB in client homes, a standalone `onboarding/wizard` helper SHALL discover factory speakers on the user's local subnet via `bcinit.sh` TCP ADB (`:9876`), capture a golden backup, deploy the replica CA, `/system/etc/hosts` redirect, dual-layer `oem-iptables-init.sh` failsafe, and `bao-companion` bootstrap token, trigger voice pairing, and permanently cease requiring ADB; meanwhile `baoserver/edge/policy_stub.py` SHALL serve `ts.asr.ainirobot.com:8003 /asr/api/v1/policy` locally so vendor cloud shutdown causes zero disruption.

#### Scenario: Fresh speaker onboarding without manual user ADB commands

- **WHEN** a client user connects a factory Baobao speaker to home Wi-Fi and runs the One-Click Revival Wizard on a laptop/phone on the same LAN
- **THEN** the wizard auto-discovers `<speaker-ip>:9876`, writes verified golden backups to device failover storage, provisions CA + hosts + IPv4 failsafe + Companion Daemon with fail-closed rollback on error, triggers the spoken 6-digit pairing code, and exits without requiring the user to ever run `adb` manually again.

## Acceptance Checks

- [ ] `plans/baoserver_web-portal/` passes `bun "$PLAN_BUILDER/plan-validate.ts" ... --target-state planned --placeholders block` with zero blockers.
- [ ] Security design enforces Argon2id/scrypt hashing, `HttpOnly+SameSite+Secure` sessions, CSRF validation, zero IDOR tenant scoping, CSP headers, parameterized SQL, and AES-256-GCM BYOK secret encryption at rest.
- [ ] D-13 isolation is explicitly enforced in both `QuotaGuard` contract (`errors.md`) and `test-vectors.json`: zero code path leaks host `cmsgw` quota to public tenants.
- [ ] Both Layer A (everyday NAT-traversing Companion WSS control) and Layer B (one-time LAN `:9876` Revival Wizard + `/asr/api/v1/policy` self-hosting) are completely specified with failure/rollback semantics.
- [ ] Phased tasks (`tasks.md`) cleanly partition Phase 1 (LAN MVP), Phase 2 (Multi-Tenant + Voice Pairing + BYOK), and Phase 3 (Zero-ADB Companion + Wizard + Public Proxy) with verifiable `artifact:` targets.
