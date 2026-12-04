# Observability: baoserver_multi-tenant-layering

## Events

| Event Kind | Layer | Fields (Zero-Secret) | Purpose |
| ---------- | ----- | -------------------- | ------- |
| `infra.config.loaded` | A1 | `listeners`, `mqtt_port`, `stt_provider`, `tts_local_ready`, `tenant_keys_present` | Confirm Layer 1 startup without tenant secrets |
| `portal.admin.user_patched` | A2 | `actor_user_id`, `target_user_id`, `fields` | Audit owner governance actions (`disabled`, `ytlite_entitled`) |
| `portal.vault.slot_saved` | A3 | `user_id`, `slot_id`, `provider_kind`, `account_mode`, `key_masked` | Audit encrypted slot creation/update (inline Ed25519 PEM, zero plaintext) |
| `portal.migration.host_slot_extracted` | A3 | `username`, `devid`, `slot_id`, `provider_kind` | Verify CT 510 `raw` slot migration before TOML cleanup |
| `portal.box.policy_updated` | A4 | `user_id`, `devid`, `llm_slot_id`, `tts_provider`, `zero_ai_controls` | Track per-box routing and Zero-AI toggle changes |
| `portal.quota.denied` | A5 | `code`, `devid`, `owner_user_id`, `tts_fallback` | Record D-13 fail-closed denials and `sherpa_local` fallback |
| `edge.turn.zero_ai_handled` | A5 | `devid`, `intent`, `category`, `latency_ms` | Confirm local Zero-AI execution bypassed cloud LLM quota |
| `edge.mqtt.session_state` | A5 | `devid`, `product_key`, `device_name`, `state` | Track speaker `:1883` TLSv1.2 MQTT connect/disconnect |
| `edge.mqtt.downlink_pushed` | A5 | `devid`, `domain`, `intent`, `action`, `message_id` | Audit Portal real-time remote control & push alarm delivery |

## Metrics

- `baoserver_zero_ai_turns_total{category,outcome}`: Counter of deterministic local turns (`volume`, `clock`, `bluetooth`, `playback`, `sleep`, `alarm`, `timer`).
- `baoserver_tts_synthesis_total{provider,fallback}`: Counter tracking `sherpa_local` vs owner cloud TTS slot usage and system-reply fallbacks.
- `baoserver_quota_denied_total{code}`: Counter of `QUOTA_BYOK_REQUIRED` and `QUOTA_DEVICE_UNBOUND` fail-closed events.
- `baoserver_vault_slots_active{provider_kind,account_mode}`: Gauge of encrypted slots in `user_credentials` (`v7`).
- `baoserver_mqtt_sessions_online`: Gauge of connected speakers on `:1883`.
- `baoserver_mqtt_downlink_total{domain,intent,outcome}`: Counter of `PushProtocol` commands published to speakers.
