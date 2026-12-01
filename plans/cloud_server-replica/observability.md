# Observability: cloud_server-replica

## Events

- `replica.request` — one JSON line per request at A1: `ts`, `host`, `port`, `method`, `path`, `route`, `status`, `outcome`, form/query **key names** only (never values).
- `replica.tls` — handshake result per connection (`sni`, `outcome`).
- `replica.stub` — A2 canned answer (`endpoint`, `outcome`).
- `replica.nlu` — A3 per invoke: `sid`, `text` (business label only; utterances only when the user enables debug), `business_intent`, `reply_kind`, `domain`, `intent`, `outcome`, `hook_ms`.
- `replica.asr` — A4 per session: `sid`, `packets`, `bytes`, `last_idx`, `outcome`.
- `replica.tts` — A4 per request: `sn`, `chars`, `audio_bytes`, `outcome`.
- Log sink: `work/replica/logs/replica-<UTC>.jsonl`; raw bodies (when captured for protocol study) only under `work/recon/secret/replica-raw/` (0700).
- Plan events via `producer.ts event_record` (scope cloud/server-replica): milestone receipts, schema changes driven by live evidence, gate approvals.

## Metrics

- `requests_total{route,outcome}` — counts from `replica.request`.
- `nlu_hook_latency_ms` — p50/p95 from `replica.nlu.hook_ms`.
- `asr_sessions_total{outcome}`, `asr_bytes_per_session`.
- `tts_audio_bytes_total`.
- `m1_receipts{milestone,outcome}` — from A5 receipts.
- `unknown_field_keys_total{endpoint}` — schema drift detector (keys seen that the schema does not list).
