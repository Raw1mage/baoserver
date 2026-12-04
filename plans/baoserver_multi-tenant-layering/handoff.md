# Handoff: baoserver_multi-tenant-layering

## Execution Contract

- Implementing agent delivers **FULL SCOPE** Tasks `T1..T9` in `baoserver/` strictly adhering to the 4-layer boundary (`A1..A4`) + live voice & MQTT downlink pipeline (`A5`), SQLite `v7` schema (`data-schema.json`), and D-13 zero-leak invariants.
- Locked rulings in force:
  1. `cmsgw_relay` Ed25519 private key PEM is stored AES-256-GCM encrypted **inline** inside `user_credentials.ciphertext_b64`.
  2. On `devid` transfer, prior owner's `turn_history` is retained **read-only** under prior `owner_user_id` + binding period isolation (`bound_at`).
  3. Newly paired boxes default to `tts_provider = "sherpa_local"`.
  4. `:1883` Aliyun MQTT TLSv1.2 broker + Portal real-time remote control panel are part of this plan's implementation deliverables.
- Cross-repo dependency: `cmsgw_relay` `account_mode = "gemini_cli_pool"` coordinates with `OPENCODE-ext-client-gemini-cli-pool` (concurrently dispatched to `opencode ★main`). `pinned` mode has zero external dependency.
- Tick each task via `producer.ts spec_tick_task` as each slice completes and passes unit tests.

## Required Reads

- `plans/baoserver_multi-tenant-layering/idef0.json`
- `plans/baoserver_multi-tenant-layering/grafcet.json`
- `plans/baoserver_multi-tenant-layering/design.md`
- `plans/baoserver_multi-tenant-layering/data-schema.json`
- `plans/baoserver_multi-tenant-layering/test-vectors.json`
- `work/apk/jadx/sources/com/cmcm/xiaobao/speaker/push/aliyunpush/b.java`
- `work/apk/jadx/sources/com/aliyun/alink/linksdk/channel/core/persistent/mqtt/e.java`
- `work/apk/jadx/sources/com/cmcm/xiaobao/speaker/inversecontrol/a.java`
- `work/apk/jadx/sources/com/cmcm/xiaobao/speaker/push/PushMsgHandler.java`

## Stop Gates In Force

- **CT 510 Production Cutover Gate**: Must run SQLite `v7` migration + `baoserver-portal migrate-host-slot --username raw --devid 000000000000001` + verify live turn on `000000000000001` BEFORE stripping `[cmsgw]`/`[gcp]` from `/etc/baoserver/baoserver.toml`.
- **MQTT TLS SAN & DNS Routing Prerequisite**: Before live speaker `:1883` MQTT verification, verify leaf cert on `:1883` includes SAN `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` and speaker `/system/etc/hosts` (or router DNS) routes `<productKey>.iot-as-mqtt.cn-shanghai.aliyuncs.com` to CT 510.

## Execution-Ready Checklist

- [x] IDEF0 (`A0` -> `A1..A5`) and GRAFCET (`G0` + `G5`) validated and rendered to SVGs.
- [x] All 4 `DD-9` policy rulings locked by `pkcs12` and incorporated into `design.md`, `spec.md`, `data-schema.json`, `tasks.md`, and `handoff.md`.
- [x] Cross-repo dependency `OPENCODE-ext-client-gemini-cli-pool` documented.
