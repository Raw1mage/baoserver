# Error Catalogue & Outcome Codomain

## Error Catalogue

| Code | HTTP | Module | Condition | Recovery |
| --- | --- | --- | --- | --- |
| `PORTAL_INVALID_INPUT` | `400` | `box_controls.py` | Empty or `> 200` char `ringtone_source` for `ringtone_type="tts"`, or invalid `ringtone_type` | Reject save/preview with 400; preserve existing alarm row |
| `MQTT_DEVICE_OFFLINE` | `409` | `mqtt_routes.py` | Speaker offline/unsubscribed when clicking `預聽` | Show localized offline banner; SQLite alarm save still succeeds |
| `TTS_SYNTHESIS_FAILED` | `502` (preview) / chime fallback (alarm) | `alarm_tts_cache.py` | TTS provider or `ffmpeg` fails | Return 502 on interactive preview; serve fallback WAV chime on `/ainirobot/alarm/{id}.m4a` |

## Outcome Codomain

| Module | Value | Class | Means | Emitted at |
| --- | --- | --- | --- | --- |
| box_controls.py | saved | ok | Alarm created/updated with valid tts text and pre-render queued | BoxControlsStore.create_alarm |
| box_controls.py | unchanged | empty | Patch request contained identical alarm fields | BoxControlsStore.update_alarm |
| box_controls.py | disabled_skip | not-run | Disabled alarm skipped MQTT push | try_push_alarm |
| box_controls.py | validation_error | failed | Empty or >200 char text or unauthorized device | BoxControlsStore.create_alarm |
| box_controls.py | saved_offline | indeterminate | SQLite saved cleanly while speaker MQTT offline | try_push_alarm |
| alarm_tts_cache.py | cache_hit | ok | Pre-rendered faststart M4A served from disk | AlarmTtsCache.get_or_render |
| alarm_tts_cache.py | empty_text | empty | Non-tts alarm skipped TTS cache lookup | AlarmTtsCache.get_or_render |
| alarm_tts_cache.py | disabled | not-run | Cache directory not configured | AlarmTtsCache.prerender_async |
| alarm_tts_cache.py | synth_or_ffmpeg_err | failed | TTS synthesis or ffmpeg failed; caller falls back to chime | AlarmTtsCache.get_or_render |
| alarm_tts_cache.py | rendered_on_demand | indeterminate | Cache miss synthesized synchronously during alarm pull | AlarmTtsCache.get_or_render |
| mqtt_routes.py | preview_pushed | ok | Synthesized TTS audio URL pushed to live speaker | trigger_alarm_ringtone_preview |
| mqtt_routes.py | no_op_sync | empty | Zero enabled alarms to resync on reconnect | resync_device_alarms_on_ready |
| mqtt_routes.py | skipped_offline | not-run | Preview aborted because device is offline | trigger_alarm_ringtone_preview |
| mqtt_routes.py | preview_failed | failed | TTS synthesis failed or invalid input | trigger_alarm_ringtone_preview |
| mqtt_routes.py | partial_push | indeterminate | Alarm saved/synced with transient MQTT publish warning | try_push_alarm |
