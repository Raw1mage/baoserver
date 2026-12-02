# Tasks: baoserver_web-portal

## 0. Specification & Architecture Alignment (Owner: ◆baoserver_web-portal Spec Lead)

- [x] 0.1 Confirm DD-8 open questions with user (`pkcs12`: reverse-proxy port/SNI, frontend stack, Phase 2 invite vs open registration, Companion Daemon packaging) — artifact: design.md

## 1. Phase 1 — Single-Owner LAN MVP on CT 510 (Owner: ◆baoserver_web-portal Backend Worker)

- [x] 1.1 Implement SQLite WAL connection pool, migration runner, and PostgreSQL-portable query adapter — artifact: baoserver/portal/db.py
- [x] 1.2 Implement password hashing (`Argon2id`/`scrypt`), sliding-window login rate limits, `HttpOnly+SameSite+Secure` opaque sessions, and `X-CSRF-Token` validation — artifact: baoserver/portal/auth.py, baoserver/portal/sessions.py
- [x] 1.3 Implement privacy-aware `HistoryStore` (opt-out toggle, keyword search, single-turn delete, clear) and per-device `DeviceTelemetry` snapshots — artifact: baoserver/portal/history.py, baoserver/portal/telemetry.py
- [x] 1.4 Implement `SettingsStore` live per-device config overrides (`tts_voice`, `tts_speed`, `system_prompt`, `default_county`, `save_history`) and wire into `nlu.py` / `h2asr.py` without TOML restarts — artifact: baoserver/portal/settings.py
- [x] 1.5 Implement `PortalRouter` REST + HTML/JS management portal (`/portal/*` login, dashboard, live settings, history browser) with strict CSP headers — artifact: baoserver/portal/web_app.py

## 2. Phase 2 — Multi-User Membership, Voice Pairing & BYOK Isolation (Owner: ◆baoserver_web-portal Security Worker)

- [ ] 2.1 Replace global `DEVICE_ID = "bao-01"` with per-request `devid` extraction from `h2asr` `user_semantics.deviceid` and multi-tenant `DeviceRegistry` — artifact: baoserver/portal/devices.py
- [ ] 2.2 Implement zero-ADB 6-digit TTS voice pairing (`issue_voice_code`, 5m TTL, 5-attempt cap, atomic `claim_device_code`, anti-hijack lock, unbind) — artifact: baoserver/portal/pairing.py
- [ ] 2.3 Implement AES-256-GCM BYOK secret encryption bound to `0640` `/etc/baoserver/portal-master.key` — artifact: baoserver/portal/crypto.py
- [ ] 2.4 Implement fail-closed D-13 `QuotaGuard` guaranteeing non-host tenants cannot route to host `cmsgw` / `raw.example.com` quota — artifact: baoserver/portal/quota.py

## 3. Phase 3 — Zero-ADB Control Channel, Revival Wizard & Hardening (Owner: ◆baoserver_web-portal Systems Worker)

- [ ] 3.1 Implement outbound TLS WebSocket / HTTP/2 long-poll `CompanionHub` and persistent server-backed `AlarmScheduler` — artifact: baoserver/control/ws_hub.py, baoserver/control/alarms.py
- [ ] 3.2 Implement lightweight speaker `bao-companion` daemon (`tts_push`, `volume_set`, `bt_toggle`, `alarm_fire`, heartbeats) — artifact: device/companion/bao_companion.py
- [ ] 3.3 Implement self-hosted `ts.asr.ainirobot.com:8003 /asr/api/v1/policy` endpoint — artifact: baoserver/edge/policy_stub.py
- [ ] 3.4 Implement One-Click Revival Wizard (`discover.py` LAN `:9876` + `provision.py` fail-closed backup/CA/hosts/iptables/Companion bootstrap + pairing trigger) — artifact: onboarding/wizard/discover.py, onboarding/wizard/provision.py

## 4. Verification & Acceptance (Owner: ◆baoserver_web-portal QA)

- [ ] 4.1 Verify security & isolation test vectors (`TV-1..TV-8`: IDOR, CSRF, pairing anti-hijack, D-13 BYOK isolation, history opt-out, NAT WSS push, wizard rollback) — artifact: test-vectors.json
- [ ] 4.2 Verify `leak_guard.py`, `baoserver` unit tests, and live LAN MVP smoke on CT 510 + physical speaker (requires G-DEV for any speaker write) — artifact: observability.md
