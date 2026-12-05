# Observability: baoserver_alarm-modes

## Events
- `alarm.nag.started`: `{kind, devid, alarm_id, hhmm_tpe, nag_interval_s, nag_max_attempts, override_dnd}`
- `alarm.nag.dispatched`: `{kind, devid, alarm_id, attempt_count, open_mic}`
- `alarm.nag.suppressed_dnd`: `{kind, devid, alarm_id, dnd_start, dnd_end}`
- `alarm.nag.skipped_offline`: `{kind, devid, alarm_id, attempt_count}`
- `alarm.nag.acked`: `{kind, devid, alarm_id, ack_reason, attempt_count}` (`ack_reason` in `wake_ptc_200`, `asr_speech`, `asr_ack_phrase`, `portal_manual`, `alarm_disabled`, `alarm_deleted`)
- `alarm.nag.capped`: `{kind, devid, alarm_id, attempt_count}`

## Metrics
- `alarm_nag_active_count`: Current count of `status = 'nagging'` rows in `alarm_nag_state`.
- `alarm_nag_attempts_total`: Cumulative `attempt_count` across dispatched nag reminders.
- `alarm_nag_ack_latency_s`: Elapsed seconds from `started_at` to `acked_at`.
- `GET /api/portal/devices/{devid}/alarms` returns `active_nags` list for Portal UI and diagnostics.
