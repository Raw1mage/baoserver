# Observability: baoserver_web-portal

## Events

All portal, pairing, BYOK quota, and control-channel events emit scrubbed JSONL lines (plaintext passwords, BYOK keys, session tokens, and 6-digit pairing codes are NEVER logged).

- `portal.auth.login_ok` / `portal.auth.login_failed`: emitted by `auth.py` on every login attempt (`username_hash`, `remote_subnet`, `reason`).
- `portal.security.idor_blocked` / `portal.security.csrf_rejected`: emitted by `sessions.py` / `web_app.py` with `user_id`, `target_devid`, and `route`.
- `portal.pairing.code_issued` / `portal.pairing.claimed` / `portal.pairing.hijack_blocked`: emitted by `pairing.py` with `devid`, `user_id`, and `ttl_s` (code digits redacted).
- `portal.quota.byok_resolved` / `portal.quota.d13_blocked`: emitted by `quota.py` confirming tenant isolation (`user_id`, `devid`, `provider_kind`, `host_quota_entitled`).
- `portal.history.saved` / `portal.history.opt_out_skipped` / `portal.history.deleted`: emitted by `history.py` with `devid`, `turn_id`, and stage latencies (`stt_ms`, `llm_ms`, `tts_ms`, `total_ms`).
- `control.companion.connected` / `control.companion.disconnected` / `control.companion.command_acked`: emitted by `ws_hub.py` on WSS lifecycle and remote command completion.
- `control.alarm.fired`: emitted by `alarms.py` with `alarm_id`, `devid`, and delivery status.
- `onboarding.wizard.completed` / `onboarding.wizard.rolled_back`: emitted by `onboarding/wizard/provision.py` with pre/post MD5 checksums and rollback status.

## Metrics

- `baoserver_portal_sessions_active`: gauge of non-expired, non-revoked sessions in SQLite `sessions`.
- `baoserver_auth_failures_total{reason}`: counter of failed logins, CSRF mismatches, and rate-limit hits.
- `baoserver_pairing_claims_total{outcome}`: counter (`bound`, `expired`, `attempt_cap`, `hijack_blocked`).
- `baoserver_quota_d13_blocks_total`: counter of non-host turns halted at `QuotaGuard` without touching `cmsgw`.
- `baoserver_turn_latency_ms{devid,stage}`: rolling P50/P95 latency gauges (`stt`, `llm`, `tts`, `total`) exposed in `/api/portal/devices/{devid}/status`.
- `baoserver_companion_connected_devices`: gauge of speakers holding an active outbound TLS WSS session in `CompanionHub`.
- `baoserver_companion_command_rtt_ms`: histogram/summary of Web push TTS & remote control ACK round-trip latency.
