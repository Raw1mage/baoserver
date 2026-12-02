# Design: baoserver_web-portal

## Context

Today `baoserver` serves voice traffic cleanly for a single household speaker (`192.168.50.64`) on CT 510 (`192.168.50.12`):
- **Edge & NLU**: `baoserver/edge/h2asr.py`, `nlu.py`, `h2tts.py`, `http1.py`, `mux.py`, `stubs.py` emulate the six `*.ainirobot.com` hosts over TLS SNI/ALPN (`443`, `80`, `8888`, `8003`). However, `nlu.py` hardcodes a single global `DEVICE_ID = "bao-01"` even though the stock speaker already transmits its unique hardware `"deviceid"` inside `h2asr` `user_semantics`.
- **Configuration & Quotas**: `baoserver/core/config.py` reads static TOML (`/etc/baoserver/baoserver.toml`), and `baoserver/agent/llm_direct.py` + `providers/tts/vertex_gemini.py` dispatch to the host owner's `cmsgw` Wave 1A Vertex relay (`pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"`), protected by standing ruling **D-13** and `check_secret_file` (`0640`).
- **History & Ops**: `baoserver/core/turns.py` keeps only bounded volatile memory (`TurnStore`) and `baoserver/ops/health.py` exposes localhost-only `127.0.0.1:8121/healthz|readyz`.
- **Device Access & Hardware Reality (`docs/device-access.md`)**: The speaker runs ARMv7 Android 5.1.1 (`com.cmcm.xiaobao.speaker.taiwan`, stock non-AOSP signer, Permissive SELinux, `/system` `ro`), exposes unauthenticated TCP ADB `:9876` on boot via `/system/bin/bcinit.sh`, requires Replica CA + `/system/etc/hosts` + `/system/bin/oem-iptables-init.sh` (`M7`) for IPv4-only self-healing, and natively supports voice-turn-triggered `general_command` directives (`volume_*`, `bt_*`, `play/pause/stop`) plus `h2tts` playback — but lacks a native arbitrary server-push downlink for Web-initiated TTS, persistent alarms, or remote diagnostics across home NATs.

Opening `baoserver` to a Web portal and eventually to arbitrary public households requires preserving zero regression on the sub-second voice pipeline (`final_time_out = 12000` ms) while adding multi-tenant isolation, zero-ADB pairing, encrypted BYOK, persistent history, and NAT-safe remote control derived from the IDEF0 (`idef0.json`) and GRAFCET (`grafcet.json`) models.

## Goals / Non-Goals

**Goals**
- Deliver a responsive Web portal (`/portal/*`) with secure login, device status dashboard, live per-device system settings, and searchable/deletable privacy-aware conversation history.
- Support multi-user accounts and hijack-resistant **zero-ADB 6-digit TTS voice pairing** (`user_id ↔ devid`).
- Enforce **strict D-13 quota & credential isolation** with AES-256-GCM encrypted BYOK keys so public users never touch host `cmsgw` quota.
- Design **two-layer zero-ADB operation** for client homes behind consumer NAT: Layer A everyday outbound WSS Companion control (`bao-companion` + `CompanionHub` + `AlarmScheduler`) and Layer B one-time LAN `:9876` Revival Wizard + self-hosted `/asr/api/v1/policy`.
- Stage rollout cleanly across **Phase 1 (CT 510 LAN MVP)** → **Phase 2 (Multi-Tenant + Voice Pairing + BYOK)** → **Phase 3 (Companion Daemon + Revival Wizard + Public Hardening)**.

**Non-Goals**
- Repackaging or resigning `xiaobaoTWSpeaker.apk` (incompatible with platform key / stock partition assumptions, DD-13).
- Pure router-DNS takeover without CA installation (blocked by Android TLS hostname & CA chain verification).
- Inbound port-forwarding / UPnP / manual ADB CLI requirements on client household routers.

## Decisions

### Architecture Topology

```mermaid
flowchart LR
  U["User Browser (TLS /portal/*)"] -->|Session Cookie + X-CSRF-Token| A1["A1 PortalRouter & Auth"]
  A1 -->|Tenant user_id| A2["A2 Pairing & Devices"]
  A1 -->|Tenant user_id| A3["A3 Settings & BYOK AES-GCM"]
  A1 -->|Tenant user_id| A4["A4 SQLite WAL History & Telemetry"]
  S["Baobao Speaker (devid)"] -->|h2asr / intent / h2tts| A2
  S <-->|Outbound TLS WSS /control/ws (NAT-safe)| A5["A5 CompanionHub & Alarms"]
  W["One-Click Revival Wizard (LAN :9876 once)"] -->|Backup + CA + hosts + iptables + Companion| S
  A3 -->|QuotaGuard D-13| P["Host cmsgw OR Tenant BYOK"]
```

### Functional-to-Module Map (Derived from IDEF0 `A1..A6`)
| Activity | Responsibility | Module Anchors (`module_contract`) | GRAFCET Steps |
|---|---|---|---|
| `A1` Web Auth & Tenant Portal | Passwords, sessions, CSRF, CSP, RBAC, UI router | `baoserver/portal/auth.py`, `sessions.py`, `web_app.py` | `S0`, `S1`, `S2.S20`, `S99` |
| `A2` Voice Pairing & Device Registry | Hardware `devid` extraction, 6-digit TTS code, atomic bind/unbind | `baoserver/portal/devices.py`, `pairing.py` | `S1.S12`, `S1.S13` |
| `A3` Settings, BYOK & Quota Isolation | Live policy resolution, AES-GCM BYOK encryption, D-13 boundary | `baoserver/portal/crypto.py`, `settings.py`, `quota.py` | `S2.S21`, `S2.S29` |
| `A4` History Store & Telemetry | SQLite WAL (PG-portable), search/delete/opt-out, P50/P95 health | `baoserver/portal/db.py`, `history.py`, `telemetry.py` | `S2.S23`, `S3` |
| `A5` Zero-ADB Control Channel (Layer A) | Outbound WSS/long-poll hub, persistent alarms, speaker daemon | `baoserver/control/ws_hub.py`, `alarms.py`, `device/companion/bao_companion.py` | `S2.S22` |
| `A6` Client-Home Onboarding Wizard (Layer B) | One-time LAN `:9876` wizard + self-hosted `/asr/api/v1/policy` | `onboarding/wizard/discover.py`, `provision.py`, `baoserver/edge/policy_stub.py` | `S1.S10`, `S1.S11`, `S1.S19` |

- **DD-1: Web Auth, Session Cookies, CSRF, and Tenant Isolation (`A1`)**
  - Password hashing uses **Argon2id** (via `argon2-cffi` if approved, or Python stdlib `hashlib.scrypt(n=2**14, r=8, p=1)` zero-dependency baseline in Phase 1).
  - Browser sessions are **server-backed opaque 256-bit tokens** stored hashed (`SHA-256`) in SQLite `sessions` table and delivered in `Set-Cookie: bao_sid=...; HttpOnly; SameSite=Lax; Secure; Path=/` (HTTPS terminated at CT 510 reverse proxy; `Secure` toggled only on explicit local HTTP dev mode).
  - State-changing endpoints (`POST`/`PATCH`/`DELETE`) verify a double-submit / session-bound `X-CSRF-Token` header, enforce strict JSON `Content-Type`, apply sliding-window rate limits per IP + username (`5 failed logins / 5 min`), emit CSP headers (`default-src 'self'; script-src 'self'; object-src 'none'`), and bind every query to `WHERE user_id = ?` (zero IDOR).
  - Alternative rejected: stateless JWT in `localStorage` (vulnerable to XSS exfiltration and impossible to revoke immediately on device hijack or password reset).

- **DD-2: Persistent SQLite WAL Storage with PostgreSQL-Portable Schema (`A4`)**
  - Database lives at `/var/lib/baoserver/portal.db` (`0640 baoserver:baoserver`) in **SQLite WAL mode** (`PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`) wrapped behind a small Repository facade (`baoserver/portal/db.py`) using strictly parameterized queries (`?` placeholders wrapped in a dialect adapter so Phase 3 PostgreSQL migration only swaps SQLite/psycopg connection + placeholder syntax).
  - `HistoryStore` records `(turn_id, user_id, devid, sid, source, transcript, reply_text, domain, intent, tool_calls_json, stt_ms, llm_ms, tts_ms, total_ms, created_at)` ONLY when `EffectiveDevicePolicy.save_history == True`. If the user toggles `"do not save history"`, transcript/reply text never touch disk (only anonymous counts and `last_turn_at` telemetry update).
  - Users can search history (`LIKE` / optional SQLite FTS5), delete a single `turn_id` (`AND user_id = ?`), or clear all history for a device.

- **DD-3: Real `devid` Extraction & Hijack-Safe 6-Digit Voice Pairing (`A2`)**
  - `baoserver/edge/h2asr.py` currently parses `hdr` / packet headers; `devices.py` extracts `user_semantics` JSON -> `deviceid` (e.g., `"000000000000001"`), `client_id`, and `union_access_token` cleanly into `TurnRequest.device.id` (`nlu.dispatch_turn`), falling back to `cfg.device.default_id` only if `legacy_single_device = true` in Phase 1.
  - **Voice Pairing Flow (Zero ADB)**:
    1. Unbound speaker connects and user says `"配對"` / `"綁定裝置"` (or speaker boots freshly onboarded via Layer B).
    2. `PairingService.issue_voice_code(devid)` generates a CSPRNG 6-digit numeric code, stores `HMAC-SHA256(code)` in `pairing_codes` (`ttl_s = 300`, `attempts = 0`, `max_attempts = 5`, max `3 codes / 15 min` per `devid`), and returns a spoken TTS reply: `"您的裝置配對碼是 4-8-2-9-1-3，五分鐘內有效，請在網頁輸入。"`.
    3. Logged-in user enters the 6-digit code in `/portal/devices/pair`.
    4. **Anti-hijack guard**: `claim_device_code` runs inside a single `BEGIN IMMEDIATE` transaction checking `code_hash`, `expires_at > now`, `attempts < 5`, and verifying `devices.owner_user_id IS NULL`. If a speaker already has an active `owner_user_id`, claiming fails closed with `PAIR_DEVICE_ALREADY_OWNED` until the existing owner explicitly clicks Unbind (or completes a verified physical recovery reset via Layer B Revival Wizard). Multi-device per user (`1 user → N speakers`) is supported natively.

- **DD-4: Per-Device Settings, Envelope-Encrypted BYOK & D-13 Quota Isolation (`A3`)**
  - Live voice settings (`tts_voice`, `tts_speed`, `system_prompt`, `default_county`, `llm_provider`, `llm_model`, `tts_provider`, `save_history`) resolve dynamically at the start of every `h2asr`/`nlu` turn (`SettingsStore.resolve_effective(devid)`), eliminating manual CT 510 TOML edits + daemon restarts.
  - **BYOK Envelope Encryption**: Host generates a 32-byte master key at `/etc/baoserver/portal-master.key` (`0640 root:baoserver`, validated by `check_secret_file` at startup). User-submitted API keys (Gemini AI Studio / OpenAI / Anthropic / custom OpenAI-compatible `base_url`) are encrypted via **AES-256-GCM** with `AAD = f"{user_id}:{provider_id}"` and stored in `provider_credentials`. Plaintext keys are never logged, never returned to the browser after save (masked prefix/last-4 only), and decrypted ephemerally in memory during turn dispatch.
  - **D-13 Hard Boundary**: Only accounts with explicit `host_quota_entitled = true` (initially only the host's own owner account; default `false` for all registrations) may route to CT 510's `cmsgw` (`pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"`). Any other tenant/device without a valid BYOK credential fails closed immediately with `QUOTA_BYOK_REQUIRED` and speaks a localized prompt asking the user to configure their API key in the portal.

- **DD-5: Layer A — Everyday Zero-ADB Remote Control Across Consumer NAT (`A5`)**
  - **Why stock APK alone cannot cover Web-initiated remote control**:
    - Voice-initiated commands (`volume_set`, `bt_open/close`, `play/pause/stop`) already ride in `baoserver/core/mapper.py` as stock `general_command` responses with zero APK change or ADB.
    - However, **browser-initiated** actions (push TTS announcement from Web UI, remote volume/Bluetooth control, real persistent alarms/timers firing while speaker is idle, remote health check/log snapshot) require server-to-speaker push. The stock APK relies on closed Xiaomi MiPush / hardcoded vendor sockets (`110.40.16.*`) and provides no documented HTTP/push webhook to play arbitrary `baoserver` TTS on demand.
  - **Design**: Deploy a tiny **Companion Daemon (`bao-companion`)** on the speaker (installed once during Layer B onboarding, supervised cleanly without modifying `xiaobaoTWSpeaker.apk`).
    - `bao-companion` initiates an **outbound TLS WebSocket** (`wss://<portal-domain>/control/ws`, with **HTTP/2 long-poll fallback** `POST /control/poll` if a home firewall inspects/drops WS upgrades) authenticated by a per-device 256-bit bearer token (or optional client certificate).
    - Because the TCP connection is **speaker-initiated outbound**, it traverses residential NAT, CGNAT, and double-NAT routers cleanly with **zero inbound ports** and **zero ongoing ADB**.
    - Supported control frames (`data-schema.json`): `tts_push` (download/stream Opus/MP3 from `/ainirobot/...` or inline short audio and play via Android `MediaPlayer`/`am`/local audio service), `volume_set`, `bt_toggle`, `alarm_fire` (driven by server-side `AlarmScheduler` checking `alarms` table), `ping/telemetry` (Wi-Fi RSSI, IPv4-only self-heal status, disk/process health), and `re_pair` (triggers 6-digit TTS code playback).
    - **Trade-off**: `bao-companion` runs alongside the stock APK rather than replacing it; local audio focus/TTS playback hooks require Phase 3 on-device verification (`M`-ledger test on the speaker) to confirm zero audio-channel conflict with `:asr`/`:media`.

- **DD-6: Layer B — One-Time Client-Home Onboarding Without Manual ADB (`A6`)**
  - **Why pure router DNS is insufficient**: Even if a household user overrides `*.ainirobot.com` on their home router DNS, the stock APK verifies TLS certificates against Android's `/system/etc/security/cacerts/` store for HTTPS hosts (`jp-ovs`, `jp-passport`, `jp-xiaobaoapispeaker`, `jp-h2asr`). Without installing the operator/portal CA into Android system trust, HTTPS fails immediately (`ERR_SSL` / `#021215`). Additionally, routers pushing IPv6 RAs trigger Android IPv6/NAT64 DNS bypass unless `oem-iptables-init.sh` (or router mitigation) is present.
  - **Design — "One-Click Revival Wizard" (`onboarding/wizard/`)**:
    - Factory Baobao speakers already ship with `/system/bin/bcinit.sh` opening TCP ADB on port `:9876` once joined to home Wi-Fi (using the standard Baobao Wi-Fi setup flow).
    - A cross-platform desktop/mobile Revival Wizard helper (run by the user once on their home Wi-Fi) automates every step fail-closed:
      1. **Discover**: Scans the local `/24` subnet for port `9876` + verifies `ro.product.model` / stock APK checksum (`discover.py`).
      2. **Golden Backup**: Pulls/backs up stock `/system/etc/hosts` and `asr_prefer.xml` to `/data/local/baobao-failover/orig/` with MD5 readback.
      3. **Provision**: Remounts `/system` `rw`, installs the public portal CA + `/system/etc/hosts` mapping the 6 `*.ainirobot.com` hosts AND `ts.asr.ainirobot.com` to the public `baoserver` domain/anycast IP, deploys the dual-layer self-healing `/system/bin/oem-iptables-init.sh` (`M7` pattern, automatically disabling on gateway failure), remounts `/system` `ro`, and installs `bao-companion` + a single-use device bootstrap token fetched from `/api/portal/devices/bootstrap`.
      4. **Pair & Retire ADB**: Reboots/restarts cleanly, confirms outbound `bao-companion` WSS handshake + `ts.asr.ainirobot.com:8003/asr/api/v1/policy` response (`baoserver/edge/policy_stub.py`), triggers the 6-digit voice pairing code, and hands off to the browser UI. **ADB `:9876` is never touched again.**
  - **Self-Hosting `ts.asr.ainirobot.com:8003/asr/api/v1/policy`**: Included in `baoserver/edge/policy_stub.py` (Phase 3) returning static valid JSON policy on port `8003`/`443` so vendor cloud shutdown of `ts.asr.ainirobot.com` cannot break newly onboarded household speakers.

- **DD-7: Phased Delivery Roadmap**
  - **Phase 1 — Single-Owner LAN MVP (CT 510)**:
    - SQLite WAL database (`db.py`), single-owner auth + sessions + CSRF (`auth.py`, `sessions.py`), device dashboard (`telemetry.py`), live per-device settings (`settings.py`), persistent history search/delete/opt-out (`history.py`), and responsive Web portal (`/portal/*`). `legacy_single_device = true` defaults to CT 510 speaker while already extracting `devid`.
  - **Phase 2 — Multi-User Membership, Zero-ADB Voice Pairing & Encrypted BYOK**:
    - Public user registration/roles (`owner` vs `member`), hardware `devid` multi-tenant routing (`devices.py`), 6-digit TTS voice pairing + anti-hijack guard (`pairing.py`), AES-256-GCM BYOK secret storage (`crypto.py`), and hard D-13 `QuotaGuard` (`quota.py`) blocking public access to `cmsgw`.
  - **Phase 3 — Public Zero-ADB Control, Companion Daemon, Revival Wizard & Hardening**:
    - Speaker `bao-companion` + `CompanionHub` outbound WSS/long-poll (`ws_hub.py`) + persistent `AlarmScheduler` (`alarms.py`), Web push TTS + remote volume/BT toggles, One-Click Revival Wizard (`onboarding/wizard/`), self-hosted `/asr/api/v1/policy` (`policy_stub.py`), reverse-proxy rate-limiting/TLS automation, and optional PostgreSQL adapter cutover.

- **DD-8: Open Questions Requiring User Alignment Before Phase 1 Coding**
  1. **Reverse Proxy & Portal URL Exposure**: On CT 510, `baoserver` currently binds `0.0.0.0:{443,80,8888,8003}` directly for `*.ainirobot.com` speaker SNIs. Should the Web portal share port `443` via a separate portal SNI/hostname (e.g., `bao-admin.local` / `portal.<domain>`) OR sit behind a dedicated port/Caddy instance on CT 510 (e.g. `:8443` LAN / Caddy front-door reverse proxy)?
  2. **Frontend Stack Complexity**: Should Phase 1 UI use **server-rendered HTML + vanilla ES modules / Pico/minimal CSS served directly by Python** (zero Node/npm build dependency on CT 510, instant deploy via git pull) or a **React/Vite SPA** built separately?
  3. **User Registration & Default Quota Mode for Friends/Family vs Public**: Should Phase 2 registration default to **invite-code / admin-approval** first (e.g. friends & family), and should Phase 1–2 support `"scrypt"` zero-dependency hashing first or add `argon2-cffi` via `scan_dependencies`?
  4. **Companion Daemon Packaging on Android 5.1.1 (Phase 3)**: Preference between a lightweight **static Go/Rust binary** launched by `baoserver` failover hook (tiny ~4–8 MB standalone binary, zero Python/JVM overhead on speaker) vs a **companion helper APK** installed once alongside `xiaobaoTWSpeaker.apk` (direct Android `AudioManager`/`MediaPlayer`/`BluetoothAdapter` APIs without shell `service call`)?

## Risks / Trade-offs

- **SQLite write contention under concurrent voice + Web UI load** — mitigation: enable `WAL` mode, `synchronous=NORMAL`, short transactions (`BEGIN IMMEDIATE` only around atomic claims/writes), and isolate read queries behind `PortalDatabase` so Phase 3 PostgreSQL swap needs zero business-logic edits.
- **Public host CA private key safety in Layer B Revival Wizard** — mitigation: the public Replica CA only signs the 6 `*.ainirobot.com` leaf hostnames; the CA private key stays exclusively on the offline build/PKI host (never shipped in the wizard or portal). For public deployments, the wizard pushes ONLY the public CA certificate `.0` file + leaf-signed endpoints.
- **Speaker audio focus collision between `bao-companion` push TTS and stock `:media`/`:asr`** — mitigation: Phase 3 `bao-companion` queries wake/recognition state and pauses/ducks via Android audio focus / `STREAM_TTS` before playing pushed TTS, verified on real hardware before public release.
- **Brute-force guessing of 6-digit pairing codes** — mitigation: 6 digits = 1,000,000 space, combined with `5` max attempts per code + `5` minute TTL + per-IP & per-account claim throttling (`<= 10 claims / 15 min`), yielding `< 0.0005%` per-window guess probability.
- **BYOK key exfiltration risk if SQLite DB is leaked** — mitigation: encrypt keys using AES-256-GCM bound to `/etc/baoserver/portal-master.key` (`0640 root:baoserver`, stored outside SQLite DB and outside git), never return plaintext keys after write, and validate master key permissions via `check_secret_file`.

## Critical Files

- `plans/baoserver_web-portal/idef0.json` (+ `idef0.A0.svg`) — SSOT functional decomposition (`A1..A6`) and `module_contract` code map.
- `plans/baoserver_web-portal/grafcet.json` (+ `grafcet.svg`, `grafcet.S1.svg`, `grafcet.S2.svg`) — runtime behavioral state machine for onboarding, pairing, auth, isolated voice turns, and remote control.
- `baoserver/core/config.py` — existing TOML + `check_secret_file` (`0640`) security guard reused for `portal-master.key` and portal config.
- `baoserver/edge/h2asr.py` & `baoserver/edge/nlu.py` — existing voice edge entrypoints where `devid` extraction, policy resolution, voice pairing intent, and turn logging hook in.
- `baoserver/core/conversation.py` & `baoserver/core/turns.py` — existing deadline (`12000` ms) and turn contracts extended with per-tenant BYOK credential context and persistent history hook.
- `baoserver/agent/llm_direct.py` & `baoserver/providers/tts/vertex_gemini.py` — existing LLM/TTS adapters receiving isolated `QuotaGuard` credentials (`D-13` enforcement).
- `docs/device-access.md` & `scripts/device/oem-iptables-init.sh` — proven device failover conventions (`M1..M7`) reused by Layer B Revival Wizard.
