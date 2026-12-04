# Specification: baoserver_multi-tenant-layering

## Purpose

Establish a strict 4-layer multi-tenant responsibility boundary (plus Layer 5 live voice & MQTT downlink pipeline) in `baoserver` so that host infrastructure, admin governance, user credential/media vaults, and per-box AI/TTS/Zero-AI/MQTT remote controls are cleanly separated with zero cross-tenant key leakage, deterministic Zero-AI speaker operation, and real-time MQTT downlink control.

## Requirements

### Requirement: Layer 1 Host Infrastructure Zero-Tenant-Keys
`baoserver/core/config.py` and `baoserver.toml` SHALL own only host-level listeners (`443`, `80`, `8003`, `8888`, `8443`, and `:1883` TLSv1.2 MQTT), TLS certificates (including `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` SAN), `portal.trusted_proxy_ips`, `portal.public_origin`, shared media directory, local ML runtimes (`sensevoice_local`, `sherpa_vits` `vits-icefall-zh-aishell3`, `yt-dlp`/`deno`), SQLite DB path, master KEK path, and health/logging configuration. Host defaults MUST NOT store tenant/box GCP or `cmsgw` credentials (`pinned_account_id`, `gcp.project`, `cmsgw.client_id`, `ed25519_key_file`) or enable cross-tenant `host_quota_entitled` sharing.

#### Scenario: Host startup with clean multi-tenant TOML
- **WHEN** `load_config()` loads a multi-tenant `baoserver.toml` without `[cmsgw]` or `[gcp]` tenant credentials
- **THEN** `baoserver` starts all HTTP/HTTPS listeners, `:1883` TLSv1.2 MQTT broker, and local ML workers (`sensevoice_local`, `sherpa_vits`) cleanly without requiring any host-level cloud API key.

### Requirement: Layer 2 Web Portal Admin Governance Decoupling
`role=owner` admin endpoints (`baoserver/portal/users_routes.py`, `auth.py`, `sessions.py`, `ytlite_admin.py`) SHALL govern only user invites, enable/disable status, `ytlite_entitled`, session revocation, public ingress diagnostics (`/portal/ytlite`, `/healthz`), and read-only host infrastructure status. `host_quota_entitled` MUST be retired from admin user management.

#### Scenario: Admin patches user governance flags
- **WHEN** an `owner` admin sends `PATCH /api/portal/admin/users/{user_id}` with `host_quota_entitled`
- **THEN** the API rejects the retired field with `400 PORTAL_INVALID_INPUT` and never grants access to another user's credentials.

### Requirement: Layer 3 Multi-Slot User Credential Vault & Read-Only Transfer Isolation
Each user SHALL manage their own AES-256-GCM encrypted named credential slots in SQLite `v7` `user_credentials` across `cmsgw_relay` (Ed25519 private key PEM stored AES-256-GCM encrypted **inline** in `ciphertext_b64`; `pinned` vs opt-in `gemini_cli_pool` backed by `opencode` `OPENCODE-ext-client-gemini-cli-pool`), `gcp_vertex`, `gemini_ai_studio`, `openai`, and `openai_compat`. Paired devices (`devid`) MUST resolve credentials exclusively from their `owner_user_id`'s vault with zero cross-tenant fallback. On `devid` ownership transfer, prior owner's `turn_history` MUST be retained read-only under prior `owner_user_id` + binding period isolation and remain invisible to the new owner.

#### Scenario: Newly paired user without credentials and prior-owner transfer
- **WHEN** `member_b` logs in and pairs box `dev-b` (previously owned by `raw`)
- **THEN** `dev-b` has zero access to `raw`'s slot, `member_b` sees zero of `raw`'s `turn_history`, and `raw` retains read-only access to `raw`'s own historical turns for `dev-b`.

### Requirement: Layer 4 Per-Box Frontend Config, Default `sherpa_local` TTS & Zero-AI Control
Every per-`devid` setting SHALL be configurable in `/portal/`:
- AI routing: any of owner's `user_credentials` slots or `"none"` (Zero-AI mode), `llm_model`, `system_prompt`, `max_history_turns`, `save_history`, `default_county`, `locale`.
- TTS routing: newly paired boxes SHALL default to `tts_provider = "sherpa_local"` (free CPU `vits-icefall-zh-aishell3` with Traditional-to-Simplified normalization); owners may optionally switch to their own cloud TTS slot (`gemini_ai_studio`, `cmsgw_relay`, `gcp_vertex`), plus `tts_voice` and `tts_speed`.
- Zero-AI local device controls: individually toggleable per box for Volume, Clock/Date/Weekday (`match_taipei_time_fast_path`, 24h/12h toggle), Bluetooth, Playback, Sleep Timer, and SQLite-persisted `box_alarms` / `box_timers`, plus DND quiet hours (`doNotDisturbConfig`).

#### Scenario: Newly paired box defaults to `sherpa_local`
- **WHEN** a user pairs a new box with zero cloud API keys configured
- **THEN** `device_settings.tts_provider` defaults to `"sherpa_local"`, allowing immediate voice feedback and Zero-AI local controls without any cloud credential.

### Requirement: Layer 4/5 Aliyun MQTT TLSv1.2 Downlink & Portal Real-Time Remote Control
`baoserver` SHALL implement `POST /intent/invoke` (`BizSpeaker/pushServiceRegister` in `baoserver/edge/stubs.py`) returning per-device `AliyunPushConfig` (`product_key`, `device_name`, `device_secret`, `iot_id`, `sub_topic`, `success: true`), and a pure-Python TLSv1.2 MQTT v3.1.1 broker on `:1883` (`baoserver/edge/mqtt_broker.py`) verifying Aliyun `hmacsha1` CONNECT auth (`<deviceName>&<productKey>|securemode=2,signmethod=hmacsha1,timestamp=<ts>|`) and publishing `PushProtocol` JSON (`expiredDt` in seconds, `messageId`, `domain`, `intent`, `data`) to `/<productKey>/<deviceName>/data`. `/portal/` SHALL expose a real-time remote control panel with MQTT online badge for Play/Pause (`action=1/0`), Next/Prev (`4/5`), Volume Set/Up/Down (`2/14/15`), Mic Mute/Unmute (`7/6`), Push Alarm CRUD (`PushAlertProcessor` `set_alarm`/`modify_alarm`/`delete_alarm` synced with `box_alarms`), DND Quiet Hours (`doNotDisturbConfig`), and Proactive TTS Broadcast (`BizPush/speaker` / `action=13`).

#### Scenario: Portal sends real-time Mic Mute and Push Alarm over MQTT
- **WHEN** an authenticated box owner clicks Mic Mute (`action=7`) or saves an alarm in `/portal/` while the speaker has an active `:1883` MQTT session
- **THEN** `MqttDownlinkBroker` publishes the signed `PushProtocol` envelope to `/<productKey>/<deviceName>/data` and returns immediate delivery status to the Portal UI.

### Requirement: Layer 5 Deterministic Execution Order & Safe Local TTS Fallback
`baoserver/edge/nlu.py` (`dispatch_turn`) SHALL evaluate pairing, media queue navigation, and deterministic zero-LLM device rules (`parse_device_command`, `match_taipei_time_fast_path`, local alarm/timer handlers) BEFORE calling `resolve_llm_execution()`. System replies (pairing codes, quota denials, Zero-AI local confirmations) SHALL synthesize via `sherpa_local` whenever the box has no cloud TTS slot, avoiding `502 QUOTA_BYOK_REQUIRED` silence.

#### Scenario: Non-BYOK user adjusts volume by voice
- **WHEN** a user with zero cloud API keys says "音量調大兩格" to their paired box
- **THEN** `dispatch_turn` matches `volume_up` in `rules.py` before any LLM quota check, returns `IntentProtocol` `general_command`/`up_command` with `command_value=2`, and synthesizes any confirmation text via `sherpa_local`.

## Acceptance Checks

- `plan-validate.ts plans/baoserver_multi-tenant-layering --target-state planned` exits 0 with zero errors.
- `specbase_diagram_validate` passes for both `idef0.json` and `grafcet.json`, with rendered SVGs present in `plans/baoserver_multi-tenant-layering/`.
- Every requirement above maps 1:1 to a `DD-N` in `design.md`, a schema definition in `data-schema.json`, and concrete test vectors in `test-vectors.json`.
