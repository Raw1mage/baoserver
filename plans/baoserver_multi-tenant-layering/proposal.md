# Proposal: baoserver_multi-tenant-layering

## Why

- `baoserver`'s current configuration and runtime (`baoserver/core/config.py`, `baoserver/portal/quota.py`, `baoserver/portal/db.py`, `baoserver/edge/nlu.py`) hardcode a single user's (`raw`'s) GCP project (`project-79748e66-c07c-48d1-b0b`), `cmsgw` client (`gemini-cli-subscription-raw-sob-com-tw--b0b`), and ed25519 key (`/etc/baoserver/cmsgw-ed25519.key`) as server-wide host defaults, gated by a per-user `host_quota_entitled` boolean on `users`.
- This conflates four distinct responsibility layers—Host Infrastructure, Web Admin Governance, User Credential/Media Vault, and Per-Bao-Box Controls—creating cross-tenant key-leak/entitlement coupling and forcing admins to manage tenant credentials in host TOML.
- Additionally, `baoserver/edge/nlu.py` (`dispatch_turn`) currently runs `PORTAL.resolve_llm_execution(...)` before deterministic zero-LLM device rules (`parse_device_command`, `match_taipei_time_fast_path`), causing non-BYOK users to receive `QUOTA_BYOK_REQUIRED` (and 502 TTS silence when `tts_provider` is not `sherpa_local`) even for local speaker commands such as volume or clock queries.
- Per `pkcs12`'s full-scope ruling, this plan delivers both Phase 1 (4-layer multi-tenant isolation + Zero-AI + `sherpa_local` default) and real-time Aliyun MQTT TLSv1.2 downlink control (`:1883` broker + Portal remote panel), while tracking the concurrent cross-repo `gemini_cli_pool` dependency in `opencode`.

## Original Requirement Wording (Baseline)

- "User `pkcs12` criticized that `baoserver`'s current design hardcodes a per-box/per-user (`raw`'s) GCP/cmsgw key inside the admin/server config instead of properly layering responsibilities from a multi-user perspective using `plan-builder`."
- "全包一次做到位: Phase 1 + MQTT 即時遙控 + 同步向 opencode 提單擴充 gemini_cli_pool"

## Requirement Revision History

- 2026-12-04: initial draft created via `plan-init.ts`, IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0` + `G5`) modeled and rendered before prose.
- 2026-12-04: `pkcs12` locked all 4 `DD-9` rulings and expanded active scope to FULL SCOPE (inline encrypted Ed25519 PEM, read-only prior-owner `turn_history` retention, `sherpa_local` default for new boxes, `:1883` Aliyun MQTT TLSv1.2 downlink & Portal remote panel, and `OPENCODE-ext-client-gemini-cli-pool` cross-repo dependency).

## Effective Requirement Description

1. **Layer 1 — Host Infrastructure (`A1`)**: `baoserver.toml` and `systemd` own ONLY listeners (`443/80/8003/8888/8443` + `:1883` TLSv1.2 MQTT), TLS certs (including `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` SAN), CT 509 `trusted_proxy_ips`, `public_origin`, shared media dir, local offline ML runtimes (`sensevoice_local`, `sherpa_vits` `vits-icefall-zh-aishell3`, `yt-dlp`/`deno`), SQLite DB path + master KEK path, and health/logging. Tenant/box GCP/cmsgw keys and `host_quota_entitled` are forbidden in global defaults.
2. **Layer 2 — Web Portal Admin Governance (`A2`)**: `role=owner` admin owns ONLY user invite/enable/disable governance, `ytlite_entitled`, session revocation, public ingress diagnostics (`/portal/ytlite`, `/healthz`), and read-only host infra status. `host_quota_entitled` is retired.
3. **Layer 3 — User Account Vault & Ownership (`A3`)**: SQLite `v7` `user_credentials` multi-slot AES-256-GCM vault scoped to `user_id` across `cmsgw_relay` (inline encrypted Ed25519 PEM; `pinned` vs opt-in `gemini_cli_pool` backed by `opencode` `OPENCODE-ext-client-gemini-cli-pool`), `gcp_vertex`, `gemini_ai_studio`, `openai`, `openai_compat`. Zero cross-tenant fallback. On `devid` transfer, prior owner's `turn_history` is retained read-only under prior `owner_user_id` + binding period isolation. Includes zero-downtime CT 510 migration of `raw`'s slot bound to `000000000000001`.
4. **Layer 4 — Per-Bao-Box Frontend Config, Zero-AI & Real-Time Remote Control (`A4`)**: Expose every per-box setting in `/portal/`: AI slot selector (including `"none"` Zero-AI mode), model override, `system_prompt`, `max_history_turns`, `save_history`, `default_county`, `locale`; TTS routing (default `sherpa_local` free CPU TTS with Trad->Simp normalization, or owner's own cloud TTS slot), `tts_voice`, `tts_speed`; individually toggleable Zero-AI local controls (Volume, Clock 24h/12h, Bluetooth, Playback, Sleep Timer, SQLite `box_alarms`/`box_timers`); DND quiet hours (`doNotDisturbConfig`); and a real-time MQTT remote control panel (play/pause, next/prev, volume, mic mute/unmute, push alarm CRUD, TTS broadcast) with MQTT online status badge.
5. **Layer 5 — Live Voice Turn & MQTT Downlink Pipeline (`A5`)**: Execute deterministic zero-LLM NLU router (`nlu.py` / `rules.py`) BEFORE cloud LLM quota check; route system/local TTS replies safely to `sherpa_local`; serve `BizSpeaker/pushServiceRegister` (`stubs.py`) and a pure-Python TLSv1.2 MQTT v3.1.1 broker on `:1883` (`baoserver/edge/mqtt_broker.py`) with Aliyun `hmacsha1` CONNECT auth and `PushProtocol` downlink to `/<productKey>/<deviceName>/data`.

## Scope

### IN
- Functional IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0`, `G5`) models + rendered SVGs.
- SQLite `v6 -> v7` schema migration specification (`data-schema.json`) including `user_credentials`, `box_alarms`, `box_timers`, `mqtt_devices`, and `device_settings` extensions.
- Multi-slot vault, per-box policy, Zero-AI execution order, `sherpa_local` default + fallback, CT 510 migration runbook, and `:1883` Aliyun MQTT TLSv1.2 broker + Portal remote control UI/APIs.
- Cross-repo dependency tracking for `OPENCODE-ext-client-gemini-cli-pool`.

### OUT
- Modifying any product source code under `baoserver/`, CT 510 host files, or physical Baobao speaker devices during this planning pass.

## Non-Goals

- Building a billing/metering gateway for multi-tenant cloud API usage.
- Implementing `opencode`-side `gemini_cli_pool` inside `baoserver` (owned by `opencode ★main` via `OPENCODE-ext-client-gemini-cli-pool`).

## Constraints

- Strict D-13 zero-leak invariant: zero cross-tenant credential fallback, zero plaintext secrets in logs/responses/errors, Ed25519 PEM encrypted inline in AES-256-GCM.
- Backward-compatible `v6 -> v7` SQLite migration on CT 510 without breaking `raw`'s live `000000000000001` speaker.
- `sherpa_local` (`vits-icefall-zh-aishell3`) MUST be the default for newly paired boxes and remain zero-cloud-cost.

## What Changes

- Retire `host_quota_entitled` and remove tenant/box `cmsgw`/`gcp` defaults from `baoserver.toml` (`BaoConfig`).
- Upgrade Portal SQLite schema from `v6` to `v7` with `user_credentials`, `box_alarms`, `box_timers`, `mqtt_devices`, and `device_settings` extensions.
- Reorder `baoserver/edge/nlu.py` (`dispatch_turn`) so deterministic zero-LLM rules run before cloud LLM quota resolution, and route system/local TTS replies to `sherpa_local`.
- Add `baoserver/edge/mqtt_broker.py` (`:1883` TLSv1.2 MQTT v3.1.1 broker), `BizSpeaker/pushServiceRegister` (`stubs.py`), and `/portal/` real-time remote control panel.

## Capabilities

### New Capabilities
- `multi-slot-credential-vault`: `user_id`-scoped named AES-256-GCM slots (`cmsgw_relay` with inline encrypted Ed25519 PEM, `gcp_vertex`, `gemini_ai_studio`, `openai`, `openai_compat`) with `pinned` vs opt-in `gemini_cli_pool` modes.
- `zero-ai-box-console`: Per-`devid` frontend toggles for Volume, Clock (24h/12h), Bluetooth, Playback, Sleep Timer, and SQLite-persisted `box_alarms`/`box_timers`.
- `aliyun-mqtt-downlink-broker`: Pure-Python TLSv1.2 MQTT v3.1.1 broker on `:1883`, `BizSpeaker/pushServiceRegister`, `PushProtocol` publishing (`InverseControlManager`, `PushAlertProcessor`, `doNotDisturbConfig`, TTS broadcast), and Portal remote control UI.
- `free-local-tts-routing`: Default `sherpa_local` (`vits-icefall-zh-aishell3`) per-box selection and safe local fallback for system/quota/local-command replies.

### Modified Capabilities
- `host-config-loader`: Own `:1883` MQTT TLS listener + SAN cert config; reject/forbid tenant-scoped `cmsgw`/`gcp` defaults in `baoserver.toml`.
- `admin-governance`: Restrict `/api/portal/admin/users*` to user invite/enable/disable, `ytlite_entitled`, session revocation, and infra status; reject `host_quota_entitled`.
- `turn-dispatch-pipeline`: Execute `parse_device_command` / `match_taipei_time_fast_path` before `resolve_llm_execution`; retain prior owner `turn_history` read-only on `devid` transfer.

## Impact

- Affected modules: `baoserver/core/{config,rules,mapper}.py`, `baoserver/portal/{db,auth,crypto,quota,settings,runtime,users_routes,web_app,devices}.py`, `baoserver/edge/{nlu,h2tts,stubs,mqtt_broker}.py`, `baoserver/providers/tts/__init__.py`.
- Affected deployment: CT 510 `/etc/baoserver/baoserver.toml`, Portal SQLite DB (`v6 -> v7`), `:1883` TLS listener + SAN cert, and speaker DNS/`/system/etc/hosts` routing `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` -> CT 510.
- Cross-repo dependency: `OPENCODE-ext-client-gemini-cli-pool` (`opencode ★main`).
