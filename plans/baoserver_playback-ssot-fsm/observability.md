# Observability: SSOT Playback State Machine

## Events

| Event Kind | Emitted When | Key Fields |
|---|---|---|
| `playback.fsm.transition` | Any accepted `DevicePlaybackActor` state transition | `devid`, `from_state`, `to_state`, `interrupt_state`, `source`, `state_seq`, `epoch_id`, `intent_id` |
| `playback.fsm.abort_deadline` | `cancel_ev` / 4.5s deadline aborts commit in actor gate | `devid`, `turn_id`, `source`, `elapsed_ms` |
| `playback.telemetry.reconciled` | `BoxStatus` (`reportStatus`/`updateStatus`) applied or debounced/suppressed | `devid`, `action`, `outcome` (`applied|debounced|suppressed`), `reason` |
| `playback.eof.timeout` | Expected track-end or 60s `updateStatus` triggers `playing -> stopped` | `devid`, `epoch_id`, `video_id`, `state_seq` |
| `playback.proxy.error` | `RangeAudioProxy` terminal error transitions `media_channel -> error` | `devid`, `epoch_id`, `status`, `error_code` |
| `playback.mqtt.reconnect_reset` | MQTT `CONNECT` resets stale `playing`/`interrupted` -> `stopped` | `devid`, `prev_state`, `state_seq` |
| `playback.sse.client` | SSE subscriber connect / disconnect / replay | `devid`, `action`, `last_event_id`, `active_clients` |

## Metrics

- `baoserver_playback_transitions_total{source,to_state}` — counter of SSOT FSM transitions.
- `baoserver_playback_deadline_aborts_total` — counter of voice 4.5s abort-before-commit events.
- `baoserver_playback_telemetry_suppressed_total{reason}` — counter of debounced/suppressed `action="0"` `BoxStatus` reports.
- `baoserver_playback_sse_subscribers_active` — gauge of active persistent SSE connections.
- `baoserver_playback_stale_epoch_dropped_total` — counter of stale epoch side-effects/callbacks rejected.
