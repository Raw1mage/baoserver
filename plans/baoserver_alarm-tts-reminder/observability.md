# Observability: Scheduled TTS Voice Broadcast Alarm

## Events

| Event Name | Source Module | Fields | Trigger |
| --- | --- | --- | --- |
| `portal.box.alarm_tts_prerender` | `alarm_tts_cache.py` | `alarm_id`, `status`, `audio_bytes`, `duration_ms` | Background or on-demand TTS faststart M4A synthesis finished |
| `media.alarm.tts_served` | `main.py` | `alarm_id`, `cache_hit`, `status`, `range` | Speaker pulled `/ainirobot/alarm/{alarm_id}.m4a` |
| `media.alarm.tts_chime_fallback` | `main.py` | `alarm_id`, `reason` | TTS cache missing and synthesis failed; fallback WAV chime served |

## Metrics

| Metric Name | Type | Labels | Description |
| --- | --- | --- | --- |
| `baoserver_alarm_tts_requests_total` | counter | `outcome` (`cache_hit` \| `on_demand` \| `chime_fallback`) | Alarm TTS audio pull outcomes |
| `baoserver_alarm_tts_prerender_duration_ms` | histogram | `provider` | Time spent synthesizing and encoding faststart M4A |
