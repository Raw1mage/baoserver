# Errors: baoserver_multi-tenant-layering

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| `config.load_config` | `BaoConfig` | ok | Host infrastructure TOML loaded with zero tenant keys | `baoserver/core/config.py:load_config` |
| `config.load_config` | `ConfigError` / `SecretPermissionError` | failed | Missing/invalid TOML, insecure secret mode, or missing MQTT SAN cert | `baoserver/core/config.py:ConfigError` |
| `config.load_config` | `n/a (required at startup)` | empty | Startup config always returns `BaoConfig` or raises | `n/a (required at startup)` |
| `config.load_config` | `n/a (require_config=False)` | not-run | Test mode bypasses disk config load | `baoserver/core/config.py:load_config` |
| `config.load_config` | `n/a (deterministic parser)` | indeterminate | Schema validation is deterministic | `n/a (deterministic parser)` |
| `quota.resolve_box_execution` | `LlmExecutionTarget` / `TtsExecutionTarget` | ok | Owner's own slot or `sherpa_local` resolved | `baoserver/portal/quota.py:QuotaGuard` |
| `quota.resolve_box_execution` | `PortalQuotaError` | failed | Unbound device (`403`) or missing owner slot (`402`) | `baoserver/portal/quota.py:PortalQuotaError` |
| `quota.resolve_box_execution` | `mode="none"` | empty | Box configured for Zero-AI mode (`llm_slot_id="none"`) | `baoserver/portal/quota.py:QuotaGuard` |
| `quota.resolve_box_execution` | `not-run` | not-run | Skipped when `edge/nlu.py` handles deterministic Zero-AI rule | `baoserver/edge/nlu.py:dispatch_turn` |
| `quota.resolve_box_execution` | `n/a (fail-closed D-13)` | indeterminate | Never ambiguous; fails closed on missing slot | `n/a (fail-closed D-13)` |
| `nlu.dispatch_turn` | `IntentProtocol` (`local_handled` / `cloud`) | ok | Turn produced valid command or reply | `baoserver/edge/nlu.py:dispatch_turn` |
| `nlu.dispatch_turn` | `AgentError` / `PortalQuotaError` | failed | Upstream LLM failure or missing BYOK on non-local turn | `baoserver/edge/nlu.py:dispatch_turn` |
| `nlu.dispatch_turn` | `speak_text=""` | empty | Business heartbeat or silent auto-next with empty queue | `baoserver/edge/nlu.py:dispatch_turn` |
| `nlu.dispatch_turn` | `not-run` | not-run | Disabled Zero-AI control category skipped by `zero_ai_controls_json` | `baoserver/edge/nlu.py:dispatch_turn` |
| `nlu.dispatch_turn` | `n/a (deterministic precedence)` | indeterminate | Deterministic rule order resolves every utterance | `n/a (deterministic precedence)` |
| `mqtt_broker.publish_downlink` | `delivered` | ok | `PushProtocol` envelope written to active TLSv1.2 MQTT session | `baoserver/edge/mqtt_broker.py:MqttDownlinkBroker` |
| `mqtt_broker.publish_downlink` | `MQTT_AUTH_FAILED` / `MQTT_DEVICE_OFFLINE` | failed | Invalid `hmacsha1` CONNECT auth or speaker has no active `:1883` session | `baoserver/edge/mqtt_broker.py:MqttDownlinkBroker` |
| `mqtt_broker.publish_downlink` | `n/a (command always carries payload)` | empty | Every remote action emits a `PushProtocol` envelope | `n/a (command always carries payload)` |
| `mqtt_broker.publish_downlink` | `not-run` | not-run | Skipped when `:1883` MQTT broker is disabled in config | `baoserver/edge/mqtt_broker.py:MqttDownlinkBroker` |
| `mqtt_broker.publish_downlink` | `n/a (TCP/TLS write ack)` | indeterminate | Socket write succeeds or raises connection error | `n/a (TCP/TLS write ack)` |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `HOST_TENANT_KEY_FORBIDDEN` | `baoserver.toml` contains tenant `cmsgw`/`gcp` keys after migration strict mode | Startup `ConfigError` | Migrate slot to `user_credentials` and remove from `baoserver.toml` |
| `PORTAL_RETIRED_FIELD` | `PATCH /api/portal/admin/users/{id}` includes `host_quota_entitled` | HTTP `400 PORTAL_INVALID_INPUT` | Remove `host_quota_entitled`; owner configures own Layer 3 slot |
| `QUOTA_DEVICE_UNBOUND` | `devid` has no `owner_user_id` | HTTP `403` + `sherpa_local` pairing prompt | User says "配對" and claims 6-digit code in `/portal/` |
| `QUOTA_BYOK_REQUIRED` | Non-local turn with `llm_slot_id="none"` or missing owner slot | HTTP `402` + `sherpa_local` spoken prompt | Owner adds slot in Layer 3 vault and binds in Layer 4 box UI |
| `PORTAL_SLOT_OWNERSHIP_MISMATCH` | Box `llm_slot_id`/`tts_slot_id` references slot not owned by `owner_user_id` | HTTP `403 PORTAL_TENANT_FORBIDDEN` | Select one of `owner_user_id`'s own `user_credentials` slots |
| `MQTT_AUTH_FAILED` | Speaker MQTT `CONNECT` `hmacsha1` signature mismatches `mqtt_devices.device_secret` | MQTT `CONNACK 0x05` (Not Authorized) | Re-fetch `BizSpeaker/pushServiceRegister` config |
| `MQTT_DEVICE_OFFLINE` | Portal remote control invoked when `devid` has no live `:1883` MQTT session | HTTP `503 MQTT_DEVICE_OFFLINE` | Verify speaker network, DNS (`*.iot-as-mqtt.cn-shanghai.aliyuncs.com`), & TLS SAN |
