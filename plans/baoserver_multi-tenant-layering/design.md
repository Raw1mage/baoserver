# Design: baoserver_multi-tenant-layering

## Context

In the current `baoserver` codebase, multi-tenant isolation was bolted onto a single-tenant host config (`baoserver/core/config.py:169-243`):
- `CmsgwConfig` (`baoserver/core/config.py:169-180`) defaults `ed25519_key_file = "/etc/baoserver/cmsgw-ed25519.key"` and `pinned_account_id = "gemini-cli-subscription-raw-sob-com-tw--b0b"`.
- `QuotaGuard` (`baoserver/portal/quota.py:73-160`) gates access to those host defaults via `users.host_quota_entitled` (`baoserver/portal/db.py:153,466-467`).
- `provider_credentials` (`baoserver/portal/db.py:515-526`) enforces `UNIQUE(user_id, provider_id)`, allowing only one slot per provider kind and omitting `cmsgw_relay` and `gcp_vertex` as user-owned vault types.
- `EffectiveDevicePolicy` (`baoserver/portal/settings.py:169-198`) has no `"none"` LLM mode, no `sherpa_local` TTS option (`ALLOWED_TTS_PROVIDERS` at `settings.py:82-86` only lists `auto`, `vertex_cmsgw`, `gemini_ai_studio`), and no per-box Zero-AI feature toggles or SQLite alarm/timer tables.
- `dispatch_turn` (`baoserver/edge/nlu.py:406-447`) invokes `PORTAL.resolve_llm_execution(...)` before deterministic zero-LLM rules (`parse_device_command` / `match_taipei_time_fast_path`), causing non-BYOK users to hit `QUOTA_BYOK_REQUIRED` on local speaker commands and `502` silence in `h2tts.py` when `tts_provider` is not `sherpa_local`.
- `baoserver/edge/stubs.py:48-52` stubs `speaker_api` without `BizSpeaker/pushServiceRegister`, and no `:1883` TLSv1.2 MQTT broker exists for `AliyunPushInstaller` (`work/apk/jadx/sources/com/cmcm/xiaobao/speaker/push/aliyunpush/b.java`), `InverseControlManager` (`work/apk/jadx/sources/com/cmcm/xiaobao/speaker/inversecontrol/a.java`), or `PushAlertProcessor` (`work/apk/jadx/sources/orion/kratos/blades/schedule/e.java`).

This design decomposes the full-scope system IDEF0-first (`idef0.json`: `A0` -> `A1..A5`, `grafcet.json`: `G0` + `G5`) into four clean responsibility layers plus the live voice & MQTT downlink pipeline.

## Goals / Non-Goals

### Goals
- Separate Infrastructure (`A1`), Admin Governance (`A2`), User Credential Vault (`A3`), Per-Box Config & Zero-AI/MQTT Remote Controls (`A4`), and Live Turn & MQTT Downlink Pipeline (`A5`).
- Eliminate `host_quota_entitled` and all tenant/box keys from `baoserver.toml`.
- Provide zero-downtime CT 510 migration moving `raw`'s `cmsgw`/`gcp` slot (`project-79748e66-c07c-48d1-b0b`, `raw-sob-com-tw--b0b`) into `raw`'s encrypted `user_credentials` vault (with inline AES-256-GCM encrypted Ed25519 PEM) bound to `000000000000001`.
- Fix Zero-AI command execution order and default newly paired boxes to `tts_provider = "sherpa_local"`.
- Deliver full `:1883` Aliyun MQTT TLSv1.2 downlink broker and Portal real-time remote control UI/APIs in this plan.

### Non-Goals
- Modifying `baoserver/` code, CT 510, or physical speaker devices during this planning pass.
- Implementing `opencode`-side `gemini_cli_pool` inside `baoserver` (tracked as cross-repo dependency `OPENCODE-ext-client-gemini-cli-pool` with `opencode ★main`).

## Decisions

### DD-1: Layer 1 Host Infrastructure Purity (`A1`)
`baoserver/core/config.py` (`BaoConfig`) retains only host-level infrastructure: `listen` (`443/80/8003/8888/8443` + `:1883` TLSv1.2 MQTT), `tls` (including SAN cert for `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com`), `portal.trusted_proxy_ips` (CT 509), `portal.public_origin`, `media`, `stt` (`sensevoice_local`), `tts` local runtime (`sherpa_vits` `vits-icefall-zh-aishell3` `model_dir`/`python_bin`/`rules_file`), `ytlite` (`yt-dlp`/`deno`), `portal.db_path`, `portal.master_key_file`, `health`, and `log`. All tenant-specific `cmsgw` and `gcp` fields are removed from host defaults after CT 510 migration.

### DD-2: Layer 2 Admin Governance Decoupling & Retirement of `host_quota_entitled` (`A2`)
`role=owner` admin endpoints (`baoserver/portal/users_routes.py`, `auth.py`, `sessions.py`, `ytlite_admin.py`) manage only user invites, enable/disable, `ytlite_entitled`, session revocation, `/portal/ytlite` diagnostics, `/healthz`, and read-only host status. `host_quota_entitled` is retired from `users_routes.py:_ALLOWED_PATCH_KEYS` and `QuotaGuard`.

### DD-3: Layer 3 Multi-Slot AES-256-GCM Vault & Inline Ed25519 PEM (`A3`, SQLite `v7`, Q1 LOCKED)
Upgrade `provider_credentials` to `user_credentials` (SQLite `v7` migration in `baoserver/portal/db.py`), keyed by `slot_id` with `UNIQUE(user_id, label)`. Supported `provider_kind` values:
- `cmsgw_relay`: encrypted JSON payload `{base_url, client_id, auth_mode, ed25519_private_key_pem, bearer_token, account_mode: "pinned" | "gemini_cli_pool", pinned_account_id?, gcp_project?, gcp_location?}`. **Q1 LOCKED**: `ed25519_private_key_pem` is stored AES-256-GCM encrypted **inline** inside `user_credentials.ciphertext_b64` (zero host key file dependency). `gemini_cli_pool` is an opt-in cross-repo contract with `opencode` (`OPENCODE-ext-client-gemini-cli-pool`, concurrently dispatched to `opencode ★main`).
- `gcp_vertex`: encrypted SA JSON, `project`, `location`.
- `gemini_ai_studio`, `openai`, `openai_compat`: encrypted `api_key`, `base_url`, `default_model`.
Zero cross-tenant fallback is enforced: `QuotaGuard.resolve_box_execution()` reads ONLY `owner_user_id`'s selected slot.

### DD-4: Zero-Downtime CT 510 Migration for `raw` (`A3`)
1. Run SQLite `v7` migration (idempotent, preserves all `v6` rows).
2. Execute `baoserver-portal migrate-host-slot --username raw --devid 000000000000001` reading `raw`'s existing `cmsgw` (`client_id`, `ed25519_key_file` PEM bytes, `pinned_account_id="gemini-cli-subscription-raw-sob-com-tw--b0b"`) and `gcp` (`project="project-79748e66-c07c-48d1-b0b"`), encrypting the full payload (including inline Ed25519 PEM) with `ByokCrypto` into `raw`'s `user_credentials` slot, and binding `device_settings.llm_slot_id` + `tts_slot_id` for `000000000000001` to that slot.
3. Verify live turn + TTS on `000000000000001`, then remove `[cmsgw]`/`[gcp]` tenant keys from `/etc/baoserver/baoserver.toml` and restart `baoserver`.

### DD-5: Layer 4 Per-Box Frontend Config & Default `sherpa_local` TTS (`A4`, Q3 LOCKED)
Extend `device_settings` (`v7`) and `EffectiveDevicePolicy` (`baoserver/portal/settings.py`) to expose every per-`devid` knob in `/portal/`:
- AI: `llm_slot_id` (`<slot_id>` or `"none"` for Zero-AI mode), `llm_model`, `system_prompt`, `max_history_turns`, `save_history`, `default_county`, `locale`.
- TTS: **Q3 LOCKED** — newly paired boxes default to `tts_provider = "sherpa_local"` (`SherpaVitsTtsProvider` with `vits-icefall-zh-aishell3` + Traditional->Simplified normalization, zero-cloud-cost, available to all boxes with zero API keys). Owners may optionally switch `tts_provider = "slot"` + `tts_slot_id` (`gemini_ai_studio`, `cmsgw_relay`, `gcp_vertex`), `tts_voice`, `tts_speed`.

### DD-6: Layer 4 Zero-AI Local Controls & SQLite Alarms/Timers (`A4`)
Add `zero_ai_controls_json` per `devid` in `device_settings` so owners can individually toggle:
- `volume`: `0..10` / `%` / up / down / max / min / mute / unmute / ask (`rules.py`)
- `clock`: `match_taipei_time_fast_path` + `clock_24h` (24h/12h toggle)
- `bluetooth`: `open` / `close` / `connect` / `switch_command` / `play_bluetooth`
- `playback`: `play` / `pause` / `stop` / `next` / `previous` / `set_play_mode` / `what_are_playing`
- `sleep_timer`: `power_off` / `go_to_sleep`
- `alarms_timers`: `alarm` (`set`/`cancel`/`delete` + `BizSpeaker/alarm_list` sync), `timer` (`set`/`cancel`/`get_timer_time`), `reminder`, persisted in SQLite `box_alarms` and `box_timers` for `/portal/` CRUD + speaker sync.
- `dnd_config`: `doNotDisturbConfig` quiet hours persisted per box and pushed via MQTT downlink.

### DD-7: Layer 4/5 Aliyun MQTT TLSv1.2 Downlink Broker & Portal Remote Control (`A4` + `A5`, Q4 LOCKED)
Grounded in `work/apk/jadx/sources/com/cmcm/xiaobao/speaker/push/aliyunpush/b.java`, `com/aliyun/alink/linksdk/channel/core/persistent/mqtt/e.java`, `PushMsgHandler.java`, `inversecontrol/a.java`, and `schedule/e.java`:
1. **Registration Endpoint (`baoserver/edge/stubs.py`)**: `POST /intent/invoke` (`BizSpeaker/pushServiceRegister`) generates/loads per-device credentials in `mqtt_devices` (`product_key`, `device_name`, `device_secret`, `iot_id`, `sub_topic="/<productKey>/<deviceName>/data"`) and returns `IntentProtocol` (`code: 200`, `data: AliyunPushConfig`, `success: true`).
2. **Pure-Python TLSv1.2 MQTT v3.1.1 Broker (`baoserver/edge/mqtt_broker.py`)**: Listens on `:1883` over TLSv1.2, verifies Aliyun `hmacsha1` CONNECT auth (`clientId = <deviceName>&<productKey>|securemode=2,signmethod=hmacsha1,timestamp=<ts>|`, `username = <deviceName>&<productKey>`, `password = hmacsha1(deviceSecret, ...)`), handles `CONNECT`/`SUBSCRIBE`/`PINGREQ`/`PUBLISH`/`DISCONNECT`, tracks live online sessions per `devid`, and publishes `PushProtocol` JSON envelopes (`expiredDt` in epoch seconds, `messageId`, `domain`, `intent`, `data`) to `/<productKey>/<deviceName>/data`.
3. **Portal Real-Time Remote Control UI & APIs (`baoserver/portal/web_app.py`)**: Exposes per-box MQTT online badge and remote controls:
   - `BizInverseControl` / `pushAction`: Play (`action=1`), Pause (`0`), Volume Set (`2`), Next (`4`), Prev (`5`), Mic Unmute (`6`), Mic Mute (`7`), Proactive TTS Broadcast (`13` / `BizPush/speaker`), Vol Up (`14`), Vol Down (`15`).
   - `PushAlertProcessor`: Push Alarm CRUD (`set_alarm`, `modify_alarm`, `delete_alarm`) synced with `box_alarms`.
   - `BizPush/doNotDisturbConfig`: DND quiet hours configuration.
4. **TLS SAN & DNS Routing Prerequisite**: Host leaf certificate on `:1883` MUST include SAN `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com`, and speaker `/system/etc/hosts` or router DNS MUST resolve `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` to CT 510's IP.

### DD-8: Layer 5 Execution Order Fix & Safe Local TTS Fallback (`A5`)
In `baoserver/edge/nlu.py` (`dispatch_turn`):
1. Pairing utterance (`is_pairing_utterance`) & media queue navigation (`_is_auto_next_intent`, `_match_queue_nav`).
2. Load `EffectiveDevicePolicy` (`PORTAL.before_turn`).
3. Run deterministic zero-LLM router (`parse_device_command`, `match_taipei_time_fast_path`, local alarm/timer handler) gated by `zero_ai_controls_json` — **BEFORE** `resolve_llm_execution()`.
4. Only if not handled locally: check `llm_slot_id == "none"` or `resolve_llm_execution()`. On `QUOTA_BYOK_REQUIRED` / `QUOTA_DEVICE_UNBOUND` / local command confirmation, `h2tts.py` synthesizes the reply using the box's `tts_slot_id` if valid, else falls back safely to zero-cost `sherpa_local` (never `502` silence).

### DD-9: Read-Only Turn History Isolation on `devid` Transfer (`A3` + `A5`, Q2 LOCKED)
**Q2 LOCKED**: When `DeviceRegistry` transfers `devid` ownership from User A to User B (`pairing.py` / `devices.py`), User A's `turn_history` rows are **retained read-only** under `(user_id=A, devid)` with binding-period isolation (`bound_at` / `owner_user_id`). User B's queries filter strictly by `user_id=B` and `created_at >= current_binding.bound_at`, so User B never sees User A's turns while User A retains read-only access to their own historical turns.
- **DD-10**: Locked Q1-Q4 by pkcs12: (Q1) inline AES-256-GCM encrypted Ed25519 PEM in user_credentials; (Q2) read-only prior-owner turn_history isolation on devid transfer; (Q3) newly paired boxes default to sherpa_local; (Q4) full scope includes :1883 Aliyun MQTT TLSv1.2 downlink broker, Portal remote control UI, and OPENCODE-ext-client-gemini-cli-pool cross-repo dependency.
- **DD-11**: Reorganize /portal/settings by causal effectiveness with top-level Box vs User Vault switcher (#portal-main-views) and 4 per-box category tabs (Zero-AI + clock_24h dependency + save_history + alarms/timers; LLM slot causal gate hiding llm_model/system_prompt/max_history_turns/default_county until valid llm_slot_id selected; TTS causal gate hiding tts_slot_id & cloud Gemini voices under sherpa_local and hiding cloud voices until valid tts_slot_id selected; MQTT remote panel hidden when offline while DND schedule remains editable).

## Risks / Trade-offs

- **CT 510 live migration risk**: Removing `[cmsgw]`/`[gcp]` from `baoserver.toml` before migrating `raw`'s slot would break `000000000000001`. Mitigation: enforce ordered 3-step runbook (migrate DB -> verify live turn -> strip TOML).
- **MQTT TLS SAN & speaker DNS**: If `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` still resolves to Aliyun public cloud or lacks matching SAN on CT 510 `:1883`, `AliyunPushInstaller` will fail TLS handshake. Mitigation: explicit preflight check in `handoff.md` and `health.py`.
- **Cross-repo `gemini_cli_pool` timing**: `cmsgw_relay` `account_mode="gemini_cli_pool"` depends on `OPENCODE-ext-client-gemini-cli-pool` in `opencode`. Mitigation: `pinned` mode works immediately without waiting for `opencode`, and `gemini_cli_pool` is opt-in per slot.

## Critical Files

- `baoserver/core/config.py:169-243` — `CmsgwConfig`, `GcpConfig`, `TtsConfig`, `PortalConfig` (`load_config` at `:342`)
- `baoserver/portal/db.py:146-266,464-728` — `PortalDatabase`, `run_migrations`, `_apply_v2_migration`..`_apply_v6_migration` (add `_apply_v7_migration`)
- `baoserver/portal/crypto.py:210-304` — `ByokCrypto`, `CredentialStore` (multi-slot `user_credentials` + inline Ed25519 PEM)
- `baoserver/portal/devices.py` — `DeviceRegistry` (read-only `turn_history` isolation on `devid` transfer)
- `baoserver/portal/quota.py:19-160` — `QuotaGuard`, `LlmExecutionTarget`, `TtsExecutionTarget` (retire `host_quota_entitled`, add `resolve_box_execution`)
- `baoserver/portal/settings.py:82-210` — `ALLOWED_TTS_PROVIDERS`, `normalize_tts_provider`, `EffectiveDevicePolicy`, `SettingsStore`
- `baoserver/portal/users_routes.py:12,69-110` — `_ALLOWED_PATCH_KEYS`, `handle_users_api` (remove `host_quota_entitled`)
- `baoserver/portal/runtime.py:495-562` — `PortalRuntime` route diagnostics, TTS dispatch, & MQTT downlink integration
- `baoserver/portal/web_app.py` — `/portal/` frontend routes & APIs for slots, box settings, Zero-AI toggles, alarms/timers, and MQTT remote control panel
- `baoserver/edge/nlu.py:275-447` — `dispatch_turn` (reorder zero-LLM rules before `resolve_llm_execution`)
- `baoserver/edge/h2tts.py:280-307` — `_synthesize_one` (safe `sherpa_local` fallback)
- `baoserver/edge/stubs.py:48-52` — `speaker_api` (`BizSpeaker/pushServiceRegister`)
- `baoserver/edge/mqtt_broker.py` — New pure-Python TLSv1.2 MQTT v3.1.1 broker on `:1883`
- `baoserver/core/rules.py:215-229` — `parse_volume_command`, `parse_device_command`
- `baoserver/core/mapper.py:16-76` — `COMMAND_INTENTS`, `command_to_carrier`, `ReplyMapper`
- `baoserver/providers/tts/__init__.py:41-94` — `TTS_PROVIDERS`, `canonical_tts_provider_name`, `build_tts_provider`
