# Proposal: baoserver_web-portal

## Why

- `baoserver` currently runs headless on CT 510 (`192.168.50.12`) with all settings statically baked into `/etc/baoserver/baoserver.toml`, a single global `DEVICE_ID = "bao-01"` in `baoserver/edge/nlu.py`, ephemeral in-memory `TurnStore` state in `baoserver/core/turns.py`, and manual ADB sessions (`192.168.50.64:9876`) required for device maintenance.
- Opening `baoserver` beyond the host's personal LAN to arbitrary client homes requires three missing pillars: (1) a secure Web management portal for device status, settings, BYOK provider keys, and persistent conversation history; (2) multi-user membership and hijack-resistant device pairing (`user_id ↔ devid`) without ADB; and (3) a NAT-traversing remote control and one-time LAN onboarding design that works behind consumer NAT routers without manual ADB.

## Original Requirement Wording (Baseline)

- "你可以開plan-builder來設計後臺網站了。" (`2026-12-03 00:53 +08`)
- Scope from user:
  1. Open a frontend Web management portal for `baoserver` with user login to manage Baobao speakers (system settings, conversation history, device status).
  2. Design a multi-user membership + device pairing mechanism because `baoserver` may be opened publicly to all Baobao speaker users in the future.
  3. Explicitly design how remote device control & onboarding work in arbitrary client homes without relying on ADB.

## Requirement Revision History

- 2026-12-02: initial draft created via plan-init.ts (`plans/baoserver_web-portal/`).

## Effective Requirement Description

1. Provide a browser-based management portal (`/portal/*` + API) authenticated with Argon2id/scrypt passwords, `HttpOnly+SameSite+Secure` cookie sessions, CSRF protection, rate limiting, and strict `user_id` tenant scoping across all device, settings, control, and history operations.
2. Persist conversation transcripts, replies, tool calls, and turn latencies in SQLite (WAL mode, structured for future PostgreSQL migration) with tenant-isolated search, single-turn delete, full history clear, and a per-device/per-user privacy opt-out toggle ("do not save history").
3. Replace hardcoded `DEVICE_ID = "bao-01"` with per-request `devid` extraction (`h2asr` `user_semantics.deviceid`, `/intent/invoke`, Companion auth) and implement a zero-ADB 6-digit TTS voice pairing workflow (`user_id ↔ devid`) with 5-minute TTL, attempt caps, and hijack prevention.
4. Support per-user/per-device runtime settings (TTS voice/speed, system prompt/persona, default weather county, LLM/TTS provider selection) and AES-256-GCM envelope-encrypted BYOK API keys while enforcing strict D-13 quota isolation so public tenants never consume the host's personal `cmsgw` / `raw.example.com` quota.
5. Split zero-ADB client-home operation into **Layer A** (outbound TLS WebSocket / HTTP/2 long-poll Companion Daemon for Web push TTS, remote volume/Bluetooth, real alarms/timers, and heartbeats across consumer NAT) and **Layer B** (One-Click Revival Wizard for one-time LAN `:9876` onboarding: golden backup, CA, hosts redirect, `oem-iptables-init.sh`, Companion Daemon, and self-hosted `ts.asr.ainirobot.com:8003/asr/api/v1/policy`).

## Scope

### IN
- `software` lifecycle specification package under `plans/baoserver_web-portal/` (`idef0.json` + SVG, `grafcet.json` + SVGs, `spec.md`, `design.md`, `sequence.json`, `data-schema.json`, `test-vectors.json`, `errors.md`, `observability.md`, `tasks.md`, `handoff.md`).
- Phased engineering design covering Phase 1 (CT 510 single-owner Web portal + SQLite history + live settings), Phase 2 (multi-user accounts + voice pairing + BYOK encryption + D-13 quota boundary), and Phase 3 (Companion Daemon outbound NAT control + Revival Wizard + `ts.asr` policy stub).

### OUT
- Product source code implementation (`baoserver/portal/`, `baoserver/control/`, `device/companion/`, `onboarding/wizard/`), CT 510 edits, physical speaker writes, and `git commit` (all deferred until Phase 1 implementation dispatch after user review of open questions).
- Replacing or modifying the stock `com.cmcm.xiaobao.speaker.taiwan` APK binary (`DD-13` / stock signer constraint remains intact).

## Non-Goals

- Bypassing TLS verification on the speaker via pure router DNS spoofing (cannot satisfy Android system CA check on `*.ainirobot.com`).
- Exposing public tenants to the host owner's personal `cmsgw` / Vertex `raw.example.com` subscription quota.
- Requiring users behind consumer NAT routers to open inbound firewall ports or manually run `adb` CLI commands after initial wizard onboarding.

## Constraints

- Honor existing `baoserver` latency budget (`final_time_out = 12000` ms, `send_margin_ms = 1200` ms), wire compatibility (`h2asr`, `/intent/invoke`, `h2tts`, `general_command`), and `baoserver.core.config.check_secret_file` (`0640` / non-world-readable secrets).
- Honor standing ruling **D-13**: host `cmsgw` (`pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"`) must remain strictly isolated to authorized host/owner scope; public tenants must bring BYOK credentials.
- Speaker hardware is ARMv7 Android 5.1.1 with limited toolbox binaries (`docs/device-access.md` §2.5), Permissive SELinux, `/system` `ro`, and persistent `oem-iptables-init.sh` IPv4-only self-healing (`M7`).
- Follow `plan-builder` IDEF0-first + GRAFCET + Outcome Codomain (`errors.md`) + `module_contract` rules.

## What Changes

- Defines a modular multi-tenant Web portal layer (`baoserver/portal/`), outbound NAT-traversing control hub + alarm scheduler (`baoserver/control/` + `device/companion/`), self-hosted ASR policy endpoint (`baoserver/edge/policy_stub.py`), and one-time LAN Revival Wizard (`onboarding/wizard/`).
- Replaces global single-device assumptions in `baoserver/edge/nlu.py` and TOML-only tuning in `baoserver/core/config.py` with DB-backed per-device policy resolution keyed by `devid`.

## Capabilities

### New Capabilities
- `portal-auth`: Argon2id/scrypt authentication, `HttpOnly+SameSite+Secure` cookie sessions, CSRF verification, rate limits, and RBAC tenant enforcement.
- `voice-pairing`: Hardware `devid` extraction, 6-digit TTL-bounded TTS pairing code generation, hijack-safe atomic claim, and device nickname/unbind lifecycle.
- `byok-settings-quota`: Envelope-encrypted per-user/device provider keys, live voice/prompt/weather tuning, and fail-closed D-13 quota isolation.
- `history-telemetry`: SQLite WAL (PostgreSQL-portable) turn persistence, search/delete/opt-out, and per-device online/latency dashboard.
- `companion-control`: Outbound TLS WebSocket/long-poll Companion Daemon + `CompanionHub` + persistent `AlarmScheduler` for zero-ADB NAT remote control.
- `revival-onboarding`: One-Click Revival Wizard for LAN `:9876` discovery, golden backup, CA/hosts/iptables/Companion provisioning, plus self-hosted `ts.asr.ainirobot.com:8003/asr/api/v1/policy`.

### Modified Capabilities
- `nlu-dispatch`: Extends `baoserver/edge/h2asr.py`, `baoserver/edge/nlu.py`, `baoserver/edge/h2tts.py`, and `baoserver/core/conversation.py` to resolve `EffectiveDevicePolicy`, isolated provider credentials, pairing speech intent, and privacy-gated turn persistence per `devid`.

## Impact

- Target repository modules (future implementation phases): `baoserver/portal/*`, `baoserver/control/*`, `baoserver/edge/policy_stub.py`, `baoserver/edge/h2asr.py`, `baoserver/edge/nlu.py`, `baoserver/main.py`, `device/companion/bao_companion.py`, `onboarding/wizard/*`.
- CT 510 operations: adds `/var/lib/baoserver/portal.db` (SQLite WAL), `/etc/baoserver/portal-master.key` (`0640 root:baoserver`), and reverse-proxy route for HTTPS Web UI + WSS control endpoint alongside speaker ports `443/80/8888/8003`.
