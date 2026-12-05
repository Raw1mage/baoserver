# Error & Outcome Codomain: baoserver_alarm-modes

## Error Catalogue
- `PORTAL_INVALID_INPUT`: Invalid `alarm_mode`, `nag_interval_s`, or `nag_max_attempts`.
- `PORTAL_NOT_FOUND`: Target `alarm_id` does not exist for `(user_id, devid)`.
- `PORTAL_TENANT_FORBIDDEN`: Caller does not own target `devid`.

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| box_controls | alarm_saved | ok | Dual-mode alarm validated and persisted to box_alarms | baoserver/portal/box_controls.py |
| box_controls | PORTAL_INVALID_INPUT | failed | Invalid alarm_mode, nag_interval_s outside 15..300, or nag_max_attempts outside 1..30 | baoserver/portal/box_controls.py |
| box_controls | PORTAL_NOT_FOUND | failed | Alarm ID does not exist or belongs to another device/user | baoserver/portal/box_controls.py |
| box_controls | n/a (crud_always_writes) | not-run | CRUD write path executes synchronously whenever called | baoserver/portal/box_controls.py |
| box_controls | n/a (crud_returns_row_or_error) | empty | Alarm CRUD never returns an ambiguous empty outcome | baoserver/portal/box_controls.py |
| box_controls | n/a (sync_sqlite_tx_deterministic) | indeterminate | Synchronous SQLite transaction either commits or raises | baoserver/portal/box_controls.py |
| alarm_scheduler | nag_dispatched | ok | Server pushed action=13 open-mic reminder for active nag alarm | baoserver/portal/alarm_scheduler.py |
| alarm_scheduler | nag_acked | ok | Active nag stopped by wake ptc=200, ASR speech, or Portal manual ack | baoserver/portal/alarm_scheduler.py |
| alarm_scheduler | nag_push_failed | failed | Unexpected exception or MQTT publish error while dispatching nag | baoserver/portal/alarm_scheduler.py |
| alarm_scheduler | nag_not_due | not-run | Tick skipped alarm because Taipei HH:MM or next_nag_at not yet reached | baoserver/portal/alarm_scheduler.py |
| alarm_scheduler | nag_suppressed_dnd | empty | Alarm suppressed because device dnd_config is active and override_dnd is false | baoserver/portal/alarm_scheduler.py |
| alarm_scheduler | nag_skipped_offline | indeterminate | Speaker MQTT session offline/unsubscribed at nag tick; remains eligible until cap | baoserver/portal/alarm_scheduler.py |
| box_controls_routes | ack_ok | ok | Manual Portal ack succeeded and returned acked=true | baoserver/portal/box_controls_routes.py |
| box_controls_routes | PORTAL_TENANT_FORBIDDEN | failed | Caller does not own target devid when calling /ack | baoserver/portal/box_controls_routes.py |
| box_controls_routes | n/a (http_handler_always_runs) | not-run | HTTP route handler always executes when dispatched | baoserver/portal/box_controls_routes.py |
| box_controls_routes | ack_already_idle | empty | No active unacked nag existed for alarm_id; idempotent 200 acked=false | baoserver/portal/box_controls_routes.py |
| box_controls_routes | n/a (http_ack_deterministic) | indeterminate | Synchronous HTTP route always returns 200 or typed error | baoserver/portal/box_controls_routes.py |
